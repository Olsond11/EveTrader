"""
app_routes.character_data -- Character wallet/skills/blueprints/industry-jobs/assets refresh from ESI, the auto-refresh/abyssal-exclusion/selected-character settings, and the /settings/character, /refresh, and related routes.

Pulled out of the original flat app.py during the 2026-09 package
split (see PACKAGING_PLAN.md) -- purely a physical move, no behavior
changed.
`import app as _app` below is NOT a normal cross-module import -- it is
how this file reaches back into app.py's own namespace for: (1) every
name regression tests monkeypatch directly on `app` (e.g.
`flaskapp.get_token = fake_get_token`, `flaskapp._refresh_industry_data =
fake_refresh_industry`) -- patching `app.X` only rewrites app.py's own
copy, not a bare reference living in a different file, so any such call
made from here has to go through `_app.X(...)`; (2) the two genuinely
REBOUND globals, ALERTS and SCAN_RESULTS (reassigned via `global ALERTS`/
`global SCAN_RESULTS` elsewhere in app.py) -- a plain `from app import
ALERTS` would only capture a stale one-time snapshot; and (3), for
simplicity and to avoid needing to prove case-by-case which references
are "safe" to import directly, every other name this file uses that's
defined in app.py itself or in a *different* app_routes file (shared
state, BackgroundJob instances, locks, and helper functions like
get_default_hub/_selected_character_context). This is the same
"self-import so a patch is always observed" discipline
industry_calculator.py's own split uses for its 9 monkeypatched names,
applied here to app.py's larger and more varied monkeypatch/shared-state
surface. Safe regardless of load order or whether app.py is run directly
(`python app.py`) or imported (`import app as flaskapp` in tests) --
app.py registers itself in `sys.modules["app"]` before importing any of
these files (see the comment there), so `import app as _app` here always
resolves to that one real, shared module object.
"""
import db
from db import get_setting
import esi_client
import industry_calculator
import manufactured_lots
import turned_out
import arbitrage_calculator
import market_universe
import report
from flask import redirect
from flask import request
import requests
from db import set_setting
import threading
import time
import traceback
from flask import url_for
from urllib.parse import urlparse
import app as _app

# What the last refresh, or the one running now, is doing. Pages show it.
# "problems" are the things on the Overview and My Orders that couldn't be
# brought up to date, in words; empty means they all were. "completed"
# counts the refreshes that got as far as asking ESI for anything, which
# is how a page tells that there are newer figures than its own.
_REFRESH = {"running": False, "completed": 0, "problems": []}
_TOP_UP = threading.Lock()

# When the wallet and orders were last fully updated. Kept in the database
# because the pages now open on stored data, and "how old is this" has to
# have an answer in the first minute after the app starts too.
SYNCED_AT_SETTING_KEY = "character_data_synced_at"


def _name_new_items(type_ids):
    """Look up and store names for whichever of these don't have one yet."""
    new = esi_client.unnamed_type_ids(type_ids)
    if new:
        _app.store_items(_app.fetch_item_names(new))


def _refresh_trading_data(char_id, token):
    """
    Orders + wallet transactions/journal sync for ONE character -- called
    ONLY for the primary (trading) character (the maintainer, 2026-08-29 -- multi-
    character support: "I am going to keep the trading aspect to one
    character," see MULTI_CHARACTER_PLAN.md). Split out of what used to
    be the single _refresh_character_data so get_or_refresh_character_data
    can call this once for the primary and _refresh_industry_data below
    once per active character, without pulling wallet/orders data for
    characters that never trade.

    The orders sync (sync_character_orders) is what keeps My Orders' "my
    price" column accurate -- before it existed here, NOTHING in the
    running app ever refreshed character_orders at all (the only other
    caller was undercut_check.run_undercut_check(), which only runs if
    that file is executed standalone), so reprice an order in-game and My
    Orders would keep showing the old price indefinitely, no matter how
    many times the page or "Refresh Now" was hit.

    Deliberately called FIRST, and wrapped in its own try/except -- a
    failure in the wallet/journal fetch below can't stop orders from
    syncing, and every step here logs (via traceback.print_exc(), to
    whatever console/terminal is running the app) instead of failing
    silently, so a recurrence is actually diagnosable.
    """
    try:
        _app.sync_character_orders(char_id, token)
    except requests.exceptions.RequestException as exc:
        _REFRESH["problems"].append("orders")
        print(f"Character data refresh ({char_id}): orders sync skipped ({exc})")
    except Exception:
        _REFRESH["problems"].append("orders")
        print(f"Character data refresh ({char_id}): orders sync failed --")
        traceback.print_exc()

    try:
        market_universe.reread_structure_names(token)
    except requests.exceptions.RequestException as exc:
        print(f"Character data refresh ({char_id}): structure names not read again ({exc})")
    except Exception:
        print(f"Character data refresh ({char_id}): reading structure names again failed --")
        traceback.print_exc()

    # Two blocks, not one (2026-12-22): they are separate requests, and a
    # wallet that couldn't be read used to cost the journal its turn too.
    try:
        transactions = _app.fetch_wallet_transactions(char_id, token)
        _name_new_items({t["type_id"] for t in transactions})
        _app.store_transactions(transactions)
    except requests.exceptions.RequestException as exc:
        _REFRESH["problems"].append("trades")
        print(f"Character data refresh ({char_id}): wallet transactions skipped ({exc})")
    except Exception:
        _REFRESH["problems"].append("trades")
        print(f"Character data refresh ({char_id}): wallet transactions sync failed --")
        traceback.print_exc()

    try:
        _app.store_journal_entries(_app.fetch_wallet_journal(char_id, token))
    except requests.exceptions.RequestException as exc:
        _REFRESH["problems"].append("fees")
        print(f"Character data refresh ({char_id}): wallet journal skipped ({exc})")
    except Exception:
        _REFRESH["problems"].append("fees")
        print(f"Character data refresh ({char_id}): wallet journal sync failed --")
        traceback.print_exc()

    # After both: it reads the orders and the fees together.
    try:
        arbitrage_calculator.note_charged_broker_rates()
    except Exception:
        print(f"Character data refresh ({char_id}): working out the broker rates charged failed --")
        traceback.print_exc()


def _refresh_industry_data(char_id, token):
    """
    Skills/blueprints/industry jobs/assets sync for ONE character -- see
    _refresh_trading_data's docstring for the trading-vs-industry split.
    Called once per ACTIVE character (the maintainer, 2026-08-29 -- multi-character
    support: these four scopes are exactly what other characters "give
    materials for production" needs to see), unlike trading data above
    which only ever runs for the primary.

    Best-effort per-call, same as before this was split out: these scopes
    were only added to auth.SCOPES alongside this sync (see auth.py); a
    token saved before that re-login won't have them yet, and ESI will
    403 on each of these calls until that character logs in again from
    the Characters page. That's an expected, temporary state, not a bug
    -- catching it per-call means a still-old token degrades to "just
    skip the new data" instead of breaking sync for every OTHER character.
    """
    try:
        skills_data = _app.fetch_character_skills(char_id, token)
        skill_ids = {s["skill_id"] for s in skills_data.get("skills", [])}
        if skill_ids:
            _name_new_items(skill_ids)
        _app.store_character_skills(char_id, skills_data)
    except requests.exceptions.RequestException as exc:
        print(f"Character data refresh ({char_id}): skills sync skipped ({exc})")
    except Exception:
        # Each of these blocks also writes to SQLite, so IntegrityError and
        # OperationalError ("database is locked") land here rather than in
        # the RequestException branch above. Caught per-step for the same
        # reason the network errors are: one bad step shouldn't cost this
        # character its other three. Added 2026-10-03.
        print(f"Character data refresh ({char_id}): skills sync failed unexpectedly --")
        traceback.print_exc()

    try:
        blueprints_data = _app.fetch_character_blueprints(char_id, token)
        bp_type_ids = {b["type_id"] for b in blueprints_data}
        bp_location_ids = {b["location_id"] for b in blueprints_data}
        if bp_type_ids:
            # Also resolve names for what these owned blueprints invent
            # INTO, not just the blueprints themselves (the maintainer, 2026-09-10):
            # the Potential Inventions tab was showing "type_id NNNN"
            # instead of a real name for a T2 blueprint nobody's actually
            # invented yet, since this app only ever names things it
            # directly owns/trades -- an invention target was never in
            # that set. Riding this same already-scheduled fetch_item_names
            # batch (rather than a separate call from the scan itself)
            # keeps the Potential Inventions scan free of its own ESI
            # calls, same reasoning as scan_potential_inventions' own
            # docstring on reusing the shared hub-cache snapshot. See
            # industry_calculator.invention_target_type_ids's docstring.
            invention_target_ids = industry_calculator.invention_target_type_ids(bp_type_ids)
            _name_new_items(bp_type_ids | invention_target_ids)
        if bp_location_ids:
            market_universe.ensure_station_names_cached(bp_location_ids)
        _app.store_character_blueprints(char_id, blueprints_data)
    except requests.exceptions.RequestException as exc:
        print(f"Character data refresh ({char_id}): blueprints sync skipped ({exc})")
    except Exception:
        # Each of these blocks also writes to SQLite, so IntegrityError and
        # OperationalError ("database is locked") land here rather than in
        # the RequestException branch above. Caught per-step for the same
        # reason the network errors are: one bad step shouldn't cost this
        # character its other three. Added 2026-10-03.
        print(f"Character data refresh ({char_id}): blueprints sync failed unexpectedly --")
        traceback.print_exc()

    try:
        # include_completed=True (the maintainer, 2026-08-29) -- previously only
        # active jobs were fetched, which was enough for the Production
        # page's job-slot counters but meant a job's real outcome (and
        # ESI's real job.cost) was never captured once it finished. See
        # manufactured_lots.py for what this now feeds.
        jobs_data = _app.fetch_character_industry_jobs(char_id, token, include_completed=True)
        _app.store_character_industry_jobs(char_id, jobs_data)
    except requests.exceptions.RequestException as exc:
        print(f"Character data refresh ({char_id}): industry jobs sync skipped ({exc})")
    except Exception:
        # Each of these blocks also writes to SQLite, so IntegrityError and
        # OperationalError ("database is locked") land here rather than in
        # the RequestException branch above. Caught per-step for the same
        # reason the network errors are: one bad step shouldn't cost this
        # character its other three. Added 2026-10-03.
        print(f"Character data refresh ({char_id}): industry jobs sync failed unexpectedly --")
        traceback.print_exc()

    try:
        assets_data = _app.fetch_character_assets(char_id, token)
        asset_type_ids = {a["type_id"] for a in assets_data}
        if asset_type_ids:
            _name_new_items(asset_type_ids)
        _app.store_character_assets(char_id, assets_data)
    except requests.exceptions.RequestException as exc:
        print(f"Character data refresh ({char_id}): assets sync skipped ({exc})")
    except Exception:
        # Each of these blocks also writes to SQLite, so IntegrityError and
        # OperationalError ("database is locked") land here rather than in
        # the RequestException branch above. Caught per-step for the same
        # reason the network errors are: one bad step shouldn't cost this
        # character its other three. Added 2026-10-03.
        print(f"Character data refresh ({char_id}): assets sync failed unexpectedly --")
        traceback.print_exc()

    _refresh_contracts(char_id, token)


# How many contracts' item lists to read per character per refresh.
#
# The contracts list itself is one paginated call, but ITEMS are one call
# per contract, so a first run against 30 days of history could fire off
# a hundred of them and stall the refresh. This drains the backlog a
# slice at a time instead: items never change once a contract exists
# (see fetch_contract_items), so a contract missed this cycle is simply
# read on the next one, and the backlog is gone within a few refreshes.
#
# Deliberately NOT a reason to skip the contracts LIST -- that is the
# time-sensitive half. ESI forgets a contract 30 days after it ends, so
# the list must be captured every cycle; only the items, which are safe
# to defer forever, are rate-limited here.
CONTRACT_ITEMS_PER_REFRESH = 20


def _refresh_contracts(char_id, token):
    """
    Capture this character's contracts, then read item lists for as many
    not-yet-read contracts as the per-refresh budget allows.

    Needs esi-contracts.read_character_contracts.v1, added to auth.SCOPES
    on 2026-11-06. Tokens saved before that re-login will 403 here until
    the character logs in again from the Characters page -- the same
    expected, temporary state the skills/blueprints blocks above describe,
    and handled the same way: caught per-step so an old token costs this
    character only its contracts.

    The two halves are caught separately on purpose. If the item backlog
    fails (one deleted contract, one 500), the contracts list it just
    captured is already committed and stays captured -- which matters
    more here than anywhere else in this refresh, because that list
    cannot be re-fetched after 30 days.
    """
    try:
        contracts_data = _app.fetch_character_contracts(char_id, token)
        _app.store_contracts(char_id, contracts_data)
        # After the store commits, so the stamp can never claim contracts
        # that aren't there. Inside the same try as the fetch, so a failed
        # fetch leaves the previous stamp (or NULL) untouched rather than
        # advancing it -- see record_contracts_sync.
        _app.record_contracts_sync(char_id)
    except requests.exceptions.RequestException as exc:
        print(f"Character data refresh ({char_id}): contracts sync skipped ({exc})")
        return
    except Exception:
        print(f"Character data refresh ({char_id}): contracts sync failed unexpectedly --")
        traceback.print_exc()
        return

    try:
        # Scoped to this character IN THE QUERY, not filtered after: the
        # items endpoint is per-character (an alt's token cannot read a
        # contract another character captured), and filtering a global
        # limit down to one character means a big backlog on one alt
        # starves every other character of its own items. See
        # contracts_missing_items' own note.
        mine = _app.contracts_missing_items(
            character_id=char_id, limit=CONTRACT_ITEMS_PER_REFRESH)
        item_type_ids = set()
        read = 0
        for contract_id, _seen_by in mine:
            items_data = _app.fetch_contract_items(char_id, contract_id, token)
            item_type_ids.update(i["type_id"] for i in items_data)
            _app.store_contract_items(contract_id, items_data)
            read += 1
        if item_type_ids:
            # Contracts can carry items this app has never traded or
            # built, so their names aren't in the items table yet --
            # without this a contract reads as "type_id 12345".
            _name_new_items(item_type_ids)
        if read:
            remaining = len(_app.contracts_missing_items(character_id=char_id))
            tail = f", {remaining} still queued" if remaining else ""
            print(f"Character data refresh ({char_id}): read items for {read} contract(s){tail}")
    except requests.exceptions.RequestException as exc:
        print(f"Character data refresh ({char_id}): contract items skipped ({exc})")
    except Exception:
        print(f"Character data refresh ({char_id}): contract items failed unexpectedly --")
        traceback.print_exc()


def _refresh_character_corporation(char_id):
    """
    Resolves and stores which corp one character is in.

    Lives OUTSIDE _refresh_industry_data (moved 2026-10-03) because it
    needs no token: GET /characters/{id}/ is public, no scope and no role.
    Inside that function it was only reached after get_token() succeeded,
    so a character with an expired or missing login never got a
    corporation_id at all -- and scoping the Production page to that
    character then hid a corp hangar it could actually reach, understating
    its material on hand and inflating its shopping list. Gating a public
    lookup behind an authentication step it doesn't use was simply wrong.

    Not gated on the corp toggle either: knowing WHICH corp a character is
    in is what keeps corp stock scoped to the right characters, and that
    stays correct and useful even when the corp's contents aren't being
    fetched.
    """
    try:
        corporation_id = _app.fetch_character_corporation_id(char_id)
        _app.store_character_corporation(char_id, corporation_id)
    except requests.exceptions.RequestException as exc:
        print(f"Character data refresh ({char_id}): corporation lookup skipped ({exc})")
    except Exception:
        print(f"Character data refresh ({char_id}): corporation lookup failed unexpectedly --")
        traceback.print_exc()


CORP_ENDPOINTS = ("assets", "blueprints", "jobs")


def corp_verdict_line(corporation_id, outstanding):
    """
    The one line that closes out a corporation's sync, or None when
    nothing was attempted.

    A real function rather than an f-string at the call site so a test
    can assert on the words the maintainer will actually read. The verdict is the
    whole point of this: the per-attempt failures above it are routine
    on a corp whose roles and token scopes are split across alts, and
    without a closing line the loudest thing in the log is a 401 that
    was immediately recovered from. That is exactly how 2026-11-02 went.
    """
    read = sorted(set(CORP_ENDPOINTS) - set(outstanding))
    outstanding = sorted(outstanding)
    if not read and not outstanding:
        return None
    if not outstanding:
        return (f"Corporation data refresh: corporation_id={corporation_id} "
                f"read {read} (any failures above were covered by another "
                f"character)")
    if not read:
        return None  # the caller's own "nothing could be read" line covers it
    return (f"Corporation data refresh: corporation_id={corporation_id} synced "
            f"{read}; no character could read {outstanding} (check the in-game "
            f"role for those)")


def _why_unreadable(exc):
    """
    Which KIND of "no" this was, when ESI said so clearly enough to tell.

    401 and 403 mean opposite things here and the fix for each is the
    opposite of the other's:

      401  the token was rejected. Nothing to do with roles. It is stale,
           or revoked, and it will be refreshed and work again.
      403  the character is missing the in-game role (Director for assets
           and blueprints, Factory Manager for jobs) or the scope. That is
           permanent until something changes in-game or at login, and no
           amount of retrying moves it.

    This matters because the candidate rotation around this function was
    built for 403 -- walk the alts until one holds the role. Against a 401
    that rotation is the wrong answer to the wrong question, and the line
    it printed ("not readable via Pilot Alpha") reads as a roles problem, which
    is where the maintainer would have gone looking. Say which it was.

    Silent when there is no response to read a status off (a timeout, a
    DNS failure, a connection reset): a guess about the cause is worth
    less than the raw exception already in the line. The status comes off
    the response object, never from parsing the message text.
    """
    status = getattr(getattr(exc, "response", None), "status_code", None)
    if status == 401:
        return (" -- that is a rejected token, not a missing role; it will "
                "be refreshed")
    if status == 403:
        return (" -- that is a missing in-game role or scope, which will "
                "not fix itself")
    return ""


def _refresh_corporation_data(corporation_id, token, wanted=None,
                              character_label=None):
    """
    Corp-owned assets and blueprints for ONE corporation (the maintainer,
    2026-10-02: corp hangars). Called once per distinct corporation across
    all active characters -- not once per character -- because the
    endpoints are keyed on the corp, so syncing per character would refetch
    and re-replace the same rows once for every alt in that corp.

    `token` must belong to a character who is BOTH in this corporation and
    holds the **Director** role. Scope alone is not enough; ESI 403s
    forever otherwise (see auth.SCOPES). Each step is caught
    independently, same best-effort pattern as _refresh_industry_data, so:
      - a non-Director token degrades to "no corp data", not a broken
        refresh for everything else;
      - a token predating the corp scopes behaves identically until that
        character logs in again;
      - and a failure on assets doesn't cost us blueprints, or vice versa.

    `wanted` is the set of endpoint names still outstanding this cycle
    (from CORP_ENDPOINTS); None means all of them. RETURNS the set that
    actually succeeded.

    PER-ENDPOINT, not one flag, because the ROLES DIFFER (2026-10-04):
    assets and blueprints need **Director**, industry jobs needs **Factory
    Manager**. Those are separate in-game roles and a character can hold
    either without the other. A single "did anything work" flag made the
    caller stop at the first character that read ANYTHING -- so a Factory
    Manager who could read jobs would end the search, and the Director
    sitting next to them in the same corp would never be asked for the
    assets. Returning the satisfied set lets the caller keep going for
    whatever is still missing and stop as soon as nothing is.

    That mechanism exists at all because the first version of this picked
    exactly one character per corp (the primary, when it was in that corp)
    and stopped there: if that one character wasn't a Director, the corp's
    data never synced, even with a Director in the same corp on the same
    account, and nothing in the UI could have explained it.

    The corp NAME lookup isn't part of the return value. It's public, it
    can't tell us anything about whether this token has the role, and a
    placeholder name is a cosmetic problem rather than a reason to go
    trying other characters.

    Callers gate this on is_corp_assets_enabled() -- it is NOT checked in
    here, so a caller that wants corp data for its own reasons (a test,
    say) can ask for it directly.
    """
    wanted = set(CORP_ENDPOINTS) if wanted is None else set(wanted)
    succeeded = set()

    # The corporations row has to exist first: every store_ below has an FK
    # on it. Name lookup is public and separately caught -- a corp whose
    # name couldn't be read should still be able to hold data, so
    # store_corporation falls back to a numeric placeholder.
    try:
        _app.store_corporation(corporation_id, _app.fetch_corporation_info(corporation_id))
    except requests.exceptions.RequestException as exc:
        print(f"Corporation data refresh ({corporation_id}): name lookup failed, using a placeholder ({exc})")
        _app.store_corporation(corporation_id, None)

    def run_step(name, fn):
        """
        One endpoint, caught independently.

        Two except clauses, not one: a RequestException is the EXPECTED
        state here (the role gate makes a permanent 403 ordinary) and is
        logged as a one-line skip, while anything else is a real surprise
        -- these blocks also write to SQLite, so IntegrityError and
        OperationalError ("database is locked") land in the second. Letting
        either escape would cost the OTHER endpoints their turn and, worse,
        read to the caller exactly like a missing role, so it would retry
        the same corp with every remaining candidate against the same wall.
        """
        if name not in wanted:
            return
        try:
            fn()
            succeeded.add(name)
        except requests.exceptions.RequestException as exc:
            # An ATTEMPT that failed, not a verdict on the corporation.
            # The caller walks every character in the corp and stops at
            # whichever one can read each endpoint, so this line is
            # routine whenever the roles (or the token scopes) are split
            # across alts -- and before 2026-11-02 it was the only thing
            # printed, with success staying silent. The maintainer read a single
            # 401 as "corp jobs are broken" when a later character had
            # already read them fine. Say whose attempt it was, and say
            # that another may follow.
            who = f" via {character_label}" if character_label else ""
            print(f"Corporation data refresh ({corporation_id}): {name} not "
                  f"readable{who} ({exc}){_why_unreadable(exc)} -- trying any "
                  f"other character in this corp")
        except Exception:
            print(f"Corporation data refresh ({corporation_id}): {name} sync failed unexpectedly --")
            traceback.print_exc()

    def sync_assets():
        assets_data = _app.fetch_corporation_assets(corporation_id, token)
        asset_type_ids = {a["type_id"] for a in assets_data}
        if asset_type_ids:
            _name_new_items(asset_type_ids)
        _app.store_corporation_assets(corporation_id, assets_data)

    def sync_blueprints():
        blueprints_data = _app.fetch_corporation_blueprints(corporation_id, token)
        bp_type_ids = {b["type_id"] for b in blueprints_data}
        bp_location_ids = {b["location_id"] for b in blueprints_data}
        if bp_type_ids:
            # Same reasoning as the character-blueprint sync: also name
            # whatever these invent INTO, so Potential Inventions doesn't
            # render a bare type_id for a corp-owned T1 BPC.
            invention_target_ids = industry_calculator.invention_target_type_ids(bp_type_ids)
            _name_new_items(bp_type_ids | invention_target_ids)
        if bp_location_ids:
            market_universe.ensure_station_names_cached(bp_location_ids)
        _app.store_corporation_blueprints(corporation_id, blueprints_data)

    def sync_jobs():
        # include_completed=True for the same reason the character sync uses
        # it: a DELIVERED job is the one that matters here, because that's
        # what manufactured_lots turns into a cost-basis transaction. Without
        # it only in-flight jobs come back and corp-made stock still reaches
        # the market with no recorded acquisition.
        jobs_data = _app.fetch_corporation_industry_jobs(
            corporation_id, token, include_completed=True)
        product_type_ids = {j["product_type_id"] for j in jobs_data if j.get("product_type_id")}
        if product_type_ids:
            # transactions.type_id has an FK to items, and
            # manufactured_lots writes one per delivered job -- so a product
            # this app has never otherwise seen (very likely, for something
            # only ever manufactured and sold) needs naming first or its
            # job is silently skipped as "unknown item" forever.
            _name_new_items(product_type_ids)
        _app.store_corporation_industry_jobs(corporation_id, jobs_data)

    run_step("assets", sync_assets)
    run_step("blueprints", sync_blueprints)
    run_step("jobs", sync_jobs)

    # NOTE: the failure COUNTER is not touched here, deliberately -- the
    # caller records exactly one failure per corporation per cycle, after
    # every candidate has been tried. See get_or_refresh_character_data.
    return succeeded


def is_auto_refresh_enabled():
    return get_setting(_app.AUTO_REFRESH_SETTING_KEY, "1") == "1"


def set_auto_refresh_enabled(enabled):
    set_setting(_app.AUTO_REFRESH_SETTING_KEY, "1" if enabled else "0")


def is_abyssal_excluded():
    return get_setting(_app.ABYSSAL_EXCLUDE_SETTING_KEY, "0") == "1"


def set_abyssal_excluded(excluded):
    set_setting(_app.ABYSSAL_EXCLUDE_SETTING_KEY, "1" if excluded else "0")


# Corp-hangar inclusion -- the only one of these toggles whose accessors
# aren't defined here. They live in db.py because report.py and
# industry_calculator/ have to read the same setting and can't import app;
# these two names are re-exported so the call sites in this package and
# in app.py read exactly like the toggles above. See db.py's comment on
# CORP_ASSETS_SETTING_KEY.
is_corp_assets_enabled = db.is_corp_assets_enabled
set_corp_assets_enabled = db.set_corp_assets_enabled


def get_selected_character_id():
    """
    Falls back to the primary character if nothing's been explicitly
    picked yet, if the previously picked character was since removed, OR
    if it was since deactivated (Characters page's "set inactive" toggle,
    2026-09-03 bugfix -- the maintainer asked for a review of the last two deploys
    and this fell out of it: db.get_character() doesn't filter by
    is_active, but _selected_character_context()'s dropdown does
    [db.list_characters(active_only=True)], so a saved selection that
    got deactivated without being removed used to keep silently driving
    Production/Arbitrage's data while the dropdown showed a DIFFERENT
    character "selected" -- deactivating a character is a normal,
    supported action, not an edge case, so this was reachable in
    practice, not just theoretical). Same "saved value falls back to a
    sane default if it no longer matches a real, currently-selectable
    option" pattern used throughout this page (liquidity preset, cargo
    profile, and now this). Returns None only when there's no primary
    character either (nobody has ever logged in) -- every caller already
    treats character_id=None as "no character-specific data available."
    """
    saved = get_setting(_app.SELECTED_CHARACTER_SETTING_KEY)
    if saved is not None:
        try:
            saved_id = int(saved)
        except ValueError:
            saved_id = None
        if saved_id is not None:
            character = db.get_character(saved_id)
            if character is not None and character["is_active"]:
                return saved_id
    return db.get_primary_character_id()


def set_selected_character_id(character_id):
    set_setting(_app.SELECTED_CHARACTER_SETTING_KEY, str(character_id))


def _selected_character_context():
    """
    (characters, selected_character_id, selected_character_name) for the
    app-wide character selector -- every page's render function that
    shows the selector widget needs this same triple, so it's factored
    out here rather than repeated on each page.
    """
    characters = db.list_characters(active_only=True)
    selected_character_id = get_selected_character_id()
    selected_character_name = next(
        (c["name"] for c in characters if c["character_id"] == selected_character_id), None)
    return characters, selected_character_id, selected_character_name


@_app.app.route("/settings/character", methods=["POST"])
def settings_character():
    """
    Sets the app-wide selected character (see SELECTED_CHARACTER_SETTING_KEY
    above) -- persisted the same way as the other app_settings, so it
    sticks across app restarts and applies no matter which page you picked
    it from.

    Silently ignores a missing/non-integer/unknown/inactive character_id
    rather than erroring -- the dropdown only ever submits a real, active
    character_id from db.list_characters(active_only=True), so this only
    guards against a stale/tampered form post, not a normal user flow.
    Also rejects a deactivated character_id here (2026-09-03 bugfix, see
    get_selected_character_id's docstring) -- belt-and-suspenders with
    that same check, since a stale page loaded before a deactivation
    could otherwise still submit one.

    Redirects back to wherever the form was submitted from via the
    Referer header (same pattern as the other settings routes), falling
    back to Overview if that header is missing OR doesn't point at one of
    this app's own pages -- restored, 2026-09-03, after a review turned
    up that this had briefly redirected to ANY Referer unconditionally
    when this route was unified from two separate per-page routes (each
    of which already validated the Referer's path); trusting an
    arbitrary Referer is an open-redirect footgun even though this is a
    local single-user app with low real exploitability today.
    """
    raw_character_id = request.form.get("character_id")
    if raw_character_id is not None:
        try:
            character_id = int(raw_character_id)
        except ValueError:
            character_id = None
        if character_id is not None:
            character = db.get_character(character_id)
            if character is not None and character["is_active"]:
                set_selected_character_id(character_id)
    return redirect(_page_it_came_from())


def _page_it_came_from():
    """
    The page a form was submitted from, query and all, or the Overview.

    The character picker is in the side menu, so that can be any page. It
    used to be three pages and their three addresses were listed here;
    left like that, changing character on My Orders or the Build Plan
    landed you on the Overview.

    Only the path is taken from the Referer, never the host, and only if
    it is a page of this app that a browser can simply open: /scan or
    /refresh or another site's address all fall back to the Overview.
    """
    came_from = urlparse(request.referrer or "")
    if came_from.netloc == request.host:
        try:
            endpoint, _args = _app.app.create_url_adapter(request).match(
                came_from.path, method="GET")
        except Exception:
            endpoint = None
        if endpoint in PAGES:
            return came_from.path + (f"?{came_from.query}" if came_from.query else "")
    return url_for("report")


# Endpoints of every page in the side menu.
PAGES = {"report", "orders", "station_trading_page", "arbitrage", "trends",
         "production", "build_plan_page", "contracts_page", "characters",
         "settings"}


def _token_at_use(char_id):
    """
    This character's token AT THE MOMENT IT IS USED, rather than whenever
    this cycle happened to start.

    A full cycle is minutes long -- six characters' industry data, then
    every corp's assets, blueprints and jobs. A token fetched once at the
    top and carried through all of that is checked for freshness once,
    against a clock reading that is already wrong by the time the later
    steps run. That is how the maintainer's 2026-12-12 log came to show the
    primary's token 401ing on three corp endpoints at 06:28:32 while the
    NEXT candidate character, whose token was fetched right then, read all
    three fine seconds later.

    So: fetch at the point of use. auth.get_token is a local file read and
    a clock comparison unless a refresh is actually due, so calling it per
    step costs effectively nothing, and auth.TOKEN_REFRESH_MARGIN_SECONDS
    means what it hands back has headroom rather than merely a pulse.

    allow_interactive=False always, deliberately. The caller's own gate
    call stays the ONE place in a cycle that may pop a browser login; a
    sync step is the wrong moment to ask a human for anything, and on the
    automatic path there may be no human there at all.
    """
    return _app.get_token(char_id, allow_interactive=False)


def get_or_refresh_character_data(force_refresh=False):
    # Auto-refresh being OFF only ever suppresses the AUTOMATIC path (this
    # function's own TTL-driven calls from report()/orders()/the
    # background watcher, all with force_refresh=False) -- the manual
    # "Refresh Now" button always passes force_refresh=True and is
    # completely unaffected by this setting, same as it's always worked.
    # A DB read on every single page view is negligible next to the ESI
    # calls this function guards, so no extra caching for this check.
    if not force_refresh and not is_auto_refresh_enabled():
        return

    now = time.time()
    if not force_refresh and _app._CHARACTER_DATA_CACHE["has_run"] and now < _app._CHARACTER_DATA_CACHE["expires_at"]:
        return

    with _app._CHARACTER_DATA_LOCK:
        # Re-check now that we hold the lock -- whoever got here first
        # (a concurrent page view, or the background watcher) may have
        # already refreshed this while we were waiting.
        now = time.time()
        if not force_refresh and _app._CHARACTER_DATA_CACHE["has_run"] and now < _app._CHARACTER_DATA_CACHE["expires_at"]:
            return

        _REFRESH.update(running=True, problems=[])
        try:
            with db.reuse_connections():
                got_through = _refresh_everything(force_refresh)
            if got_through:
                _REFRESH["completed"] += 1
                if not _REFRESH["problems"]:
                    set_setting(SYNCED_AT_SETTING_KEY, str(time.time()))
        finally:
            _REFRESH["running"] = False


def refresh_in_background(force_refresh=False):
    """
    Start a refresh if one is due (or asked for) and return at once.

    WHAT PAGES CALL. They used to call get_or_refresh_character_data
    themselves and wait for it: half a minute of six characters' data
    before the first page could be drawn. Measured from the maintainer's log, the
    Overview took 44 and 52 seconds to appear on 2026-12-22's two starts,
    and any page opened during a later refresh waited for the rest of it.
    A page now draws what is stored, says it is updating, and base.html's
    script brings in the new figures when the refresh is done.

    One already running is enough, whoever started it.
    """
    if _REFRESH["running"]:
        return
    if not force_refresh:
        # expires_at alone, without has_run: before the first refresh has
        # worked it holds the short back-off after a failure, and a page
        # view is not a reason to skip that.
        if (not is_auto_refresh_enabled()
                or time.time() < _app._CHARACTER_DATA_CACHE["expires_at"]):
            return
    # Set here as well as in the thread, so the page being drawn right now
    # already says "updating".
    _REFRESH["running"] = True
    threading.Thread(target=_background_refresh, args=(force_refresh,),
                     name="character-data-refresh", daemon=True).start()


def _background_refresh(force_refresh):
    try:
        _app.get_or_refresh_character_data(force_refresh=force_refresh)
    except Exception:
        print("Character data refresh failed --")
        traceback.print_exc()
    finally:
        _REFRESH["running"] = False
    top_up_sales_figures()
    back_up()


def top_up_sales_figures():
    """
    What sells and for how much, for the things he could build, and at the
    other hubs he could sell them at: a few items after every refresh
    (standing_orders.top_up_buildable_history). Only on
    the two background threads below, once the refresh itself is over, so
    nobody ever waits for it. Not with automatic refreshing off.
    """
    if not is_auto_refresh_enabled() or not _TOP_UP.acquire(blocking=False):
        return
    try:
        import blueprints_to_get
        import market_universe
        import parts_to_make
        import standing_orders
        import what_to_start
        import where_to_sell
        hub = _app.get_default_hub()
        region_id = market_universe.HUBS.get(hub)
        if region_id is not None:
            standing_orders.top_up_buildable_history(
                region_id, also=(where_to_sell.wants_history(hub) + parts_to_make.wants_history(hub)
                                 + what_to_start.wants_history(hub)
                                 + [(region_id, industry_calculator.materials_within_reach(),
                                     parts_to_make.PRICES_MAX_AGE_SECONDS)]
                                 + blueprints_to_get.wants_history(hub)))
            where_to_sell.look_up_for_the_trip(hub)
    except Exception:
        print("Looking up sales figures failed --")
        traceback.print_exc()
    finally:
        _TOP_UP.release()


def back_up():
    """Once a day, after a refresh: backups.py. Never lets anything out."""
    try:
        import backups
        backups.make_if_due()
    except Exception:
        print("Making a backup failed --")
        traceback.print_exc()


def _refresh_everything(force_refresh):
    """
    The refresh itself. Only get_or_refresh_character_data calls this,
    holding _CHARACTER_DATA_LOCK. True if it ran; False if there was
    nobody to refresh for, or they couldn't be logged in.
    """
    # The maintainer, 2026-08-29 -- multi-character support: trading (orders/
    # wallet/journal) stays scoped to the one primary character, while
    # skills/blueprints/industry-jobs/assets sync spans every ACTIVE
    # character -- see MULTI_CHARACTER_PLAN.md and _refresh_trading_
    # data/_refresh_industry_data's docstrings.
    primary_character_id = db.get_primary_character_id()
    if primary_character_id is None:
        # Brand-new install -- nobody's logged in via the Characters
        # page yet. Nothing to refresh; back off the same way a
        # failure below would, rather than re-checking on every page
        # view, and leave has_run False so the page keeps rendering
        # its empty/zeroed state instead of looking falsely "cached".
        # From completion, for the same reason as the success path
        # below: a 30-second backoff measured from the start of a
        # cycle that has already taken minutes has elapsed before it
        # is written.
        _app._CHARACTER_DATA_CACHE["expires_at"] = (
            time.time() + _app._CHARACTER_DATA_FAILURE_BACKOFF_SECONDS)
        return False

    try:
        # allow_interactive=force_refresh: the automatic (not forced)
        # path must never pop a browser login prompt / block on a
        # human completing OAuth -- see auth.get_token's docstring.
        # Only the manual "Refresh Data" button (force_refresh=True)
        # is allowed to trigger that, same as it always has.
        # THE GATE, not the token for the cycle. All this establishes
        # is that the primary character can authenticate at all, which
        # is the one failure worth abandoning the cycle over (see
        # below). What it returns is deliberately discarded: every
        # step below fetches its own through _token_at_use, because by
        # the time the corp block runs this one may be minutes old.
        # This is also the only call in the cycle allowed to be
        # interactive.
        _app.get_token(primary_character_id, allow_interactive=force_refresh)
    except Exception:
        # Network hiccup, expired token, ESI hiccup -- whatever it is,
        # leave the existing (possibly stale, possibly empty on a cold
        # start) data alone and let the page render with that rather
        # than taking the whole Overview page down over a failed
        # background refresh. Back off briefly so a sustained outage
        # doesn't retry on every single page view, without waiting the
        # full TTL either.
        #
        # This is the ONE failure mode that can still silently stop
        # orders/wallet/everything from syncing at all for the primary
        # character -- every individual sync step below (including
        # other characters' industry data) catches and logs its own
        # exceptions internally, so if THIS prints repeatedly every
        # ~30s, the problem is here, in primary-character
        # authentication, not in any individual sync step. Left
        # UNCHANGED from before multi-character support: a dead
        # primary token is still worth aborting the whole cycle over,
        # since trading data going stale is the one thing the maintainer
        # actually watches closely.
        _REFRESH["problems"].append("login")
        print(f"Character data refresh: couldn't get a token for the primary character (character_id={primary_character_id}) --")
        traceback.print_exc()
        # From completion, for the same reason as the success path
        # below: a 30-second backoff measured from the start of a
        # cycle that has already taken minutes has elapsed before it
        # is written.
        _app._CHARACTER_DATA_CACHE["expires_at"] = (
            time.time() + _app._CHARACTER_DATA_FAILURE_BACKOFF_SECONDS)
        return False

    # Both guarded individually (2026-10-03). These two were the only
    # unguarded sync calls in the function -- every other character's
    # went through the try/except in the loop below -- so an exception
    # that isn't a RequestException (a sqlite error out of any of the
    # store_ calls inside them) escaped this whole function. That took
    # the Overview page to a 500, left the cache expiry un-updated so
    # every page view retried immediately with no backoff, and killed
    # the background watcher thread.
    #
    # Kept separate rather than one try around both: trading and
    # industry data are independent, and losing one is no reason to
    # lose the other.
    try:
        _app._refresh_trading_data(primary_character_id,
                                   _token_at_use(primary_character_id))
    except Exception:
        print(f"Character data refresh: trading sync failed for the primary character "
              f"(character_id={primary_character_id}) --")
        traceback.print_exc()
    try:
        _app._refresh_industry_data(primary_character_id,
                                    _token_at_use(primary_character_id))
    except Exception:
        print(f"Character data refresh: industry sync failed for the primary character "
              f"(character_id={primary_character_id}) --")
        traceback.print_exc()

    # Every OTHER active character -- industry data only, never
    # trading (see _refresh_trading_data's docstring). A single
    # character's token failing here is NOT the same critical failure
    # a dead primary token is above: skip it and keep going, so one
    # alt with a stale login doesn't stall industry sync for
    # everyone else.
    for character in db.list_characters(active_only=True):
        char_id = character["character_id"]
        if char_id == primary_character_id:
            continue  # already handled above
        try:
            # Not force_refresh here either: an alt's expired login
            # must never pop a browser prompt mid-cycle. Same call the
            # corp block makes -- see _token_at_use.
            token = _token_at_use(char_id)
        except Exception:
            print(f"Character data refresh: couldn't get a token for character_id={char_id} ({character['name']}) --")
            traceback.print_exc()
            continue
        try:
            _app._refresh_industry_data(char_id, token)
        except Exception:
            # Belt-and-suspenders -- _refresh_industry_data already
            # catches each of its own four steps individually, but a
            # bug here should never be able to take down sync for
            # characters later in this loop, or the manufactured-lots/
            # matching rebuild below.
            print(f"Character data refresh: industry sync failed for character_id={char_id} ({character['name']}) --")
            traceback.print_exc()

    # Every active character's corporation_id first, before the corp
    # block below needs it. No tokens involved (public endpoint), so
    # this reaches characters whose login has expired -- which the
    # previous placement inside _refresh_industry_data did not.
    for character in db.list_characters(active_only=True):
        _app._refresh_character_corporation(character["character_id"])

    # Corp-owned assets/blueprints, ONCE per distinct corporation
    # (the maintainer, 2026-10-02). This runs after the per-character loop
    # above on purpose: that loop is what refreshes each character's
    # corporation_id, so by here the corp list is current rather than
    # one cycle stale -- which matters the first time this ever runs,
    # when every corporation_id starts out NULL.
    #
    # Deduped by corporation_id: several of the maintainer's characters may
    # share one corp, and the endpoints are corp-keyed, so syncing
    # per character would refetch and re-replace identical rows once
    # per alt. Characters in DIFFERENT corps each get their own sync.
    #
    # Gated on the toggle -- with it off we don't even ask, which
    # keeps the log clean for a non-Director who has deliberately
    # switched this off (that 403 is permanent and unfixable; see
    # auth.SCOPES). Already-synced rows stay on disk either way.
    if is_corp_assets_enabled():
        # Candidates per corp, not one chosen character per corp.
        # These endpoints need the **Director** role on top of the
        # scope, and the role is a per-character fact this app can't
        # see -- there's no "am I a Director" endpoint it asks. So the
        # only way to find out is to try, and the only sane response
        # to a 403 is to try the next character in the same corp.
        #
        # The first version of this picked exactly one character per
        # corp and stopped. With the maintainer's six characters mostly sharing
        # a corp, that meant the whole feature silently did nothing
        # unless the single chosen character happened to be the
        # Director -- and the log would say "assets sync skipped
        # (403)" while a Director sat right there in the same corp.
        #
        # Primary first (its token is the one known live this cycle),
        # then the rest in db.list_characters' stable order so the
        # successful character is the same one each refresh rather
        # than wandering.
        corp_candidates = {}
        # Names, so a failed attempt can say WHOSE it was. On a corp
        # with six alts, "jobs not readable (401)" is unactionable;
        # "not readable via Pilot Beta" points straight at the token.
        char_names = {}
        for character in db.list_characters(active_only=True):
            char_names[character["character_id"]] = (
                character.get("name") or character["character_id"])
            corporation_id = character.get("corporation_id")
            if not corporation_id:
                continue
            candidates = corp_candidates.setdefault(corporation_id, [])
            if character["character_id"] == primary_character_id:
                candidates.insert(0, character["character_id"])
            else:
                candidates.append(character["character_id"])

        for corporation_id, candidate_ids in corp_candidates.items():
            # Outstanding endpoints, narrowed as characters satisfy
            # them. Tracked per endpoint rather than as one flag
            # because the ROLES DIFFER (2026-10-04): assets and
            # blueprints need Director, industry jobs needs Factory
            # Manager. Stopping at the first character that read
            # ANYTHING would let a Factory Manager end the search and
            # leave the Director beside them in the same corp never
            # asked for the assets.
            outstanding = set(_app.CORP_ENDPOINTS)
            for char_id in candidate_ids:
                if not outstanding:
                    break  # everything this corp can give us, we have
                try:
                    # Every candidate, primary included. The
                    # primary used to be special-cased to reuse the
                    # token fetched at the top of the cycle, which by
                    # here is minutes old -- the direct cause of the
                    # three 401s "via Pilot Alpha" in the 2026-12-12 log,
                    # recovered from only because the next candidate
                    # got a fresh one. See _token_at_use.
                    token = _token_at_use(char_id)
                except Exception:
                    print(f"Corporation data refresh: couldn't get a token for character_id={char_id} "
                          f"(corporation_id={corporation_id}) --")
                    traceback.print_exc()
                    continue
                try:
                    outstanding -= _app._refresh_corporation_data(
                        corporation_id, token, wanted=outstanding,
                        character_label=char_names.get(char_id, char_id))
                except Exception:
                    # Same belt-and-suspenders as the industry loop:
                    # each step inside already catches its own
                    # RequestException, so reaching here means a real
                    # bug. Try the next candidate, and never let it
                    # stop the other corps or the rebuild below.
                    print(f"Corporation data refresh: failed for corporation_id={corporation_id} "
                          f"via character_id={char_id} --")
                    traceback.print_exc()

            # "Failed" means NOTHING could be read at all. A corp where
            # the roles are split across characters still ends the cycle
            # with some endpoints outstanding and that is not a failure
            # -- holding the health counter to "no character could read
            # anything" keeps it a signal about access, not about which
            # roles happen to be handed out.
            corp_synced = outstanding != set(_app.CORP_ENDPOINTS)
            # ALWAYS a verdict, even when everything worked. The
            # per-attempt lines above are noisy by design on a corp
            # whose roles are split across alts, and without a
            # closing line the loudest thing in the log is a failure
            # that was immediately recovered from.
            verdict = _app.corp_verdict_line(corporation_id, outstanding)
            if verdict:
                print(verdict)

            if not corp_synced:
                # ONE failure per corporation per cycle, however many
                # candidate characters were tried. Once this passes
                # db.CORP_SYNC_FAILURE_LIMIT, report._drop_unhealthy_corps
                # stops counting this corp's stored stock as material on
                # hand -- so a revoked Director role, or a hangar emptied
                # while every sync 403s, stops being credited instead of
                # being believed forever. The rows stay on disk; one
                # success clears the counter and they're live again.
                _app.record_corporation_sync_failure(corporation_id)
                print(f"Corporation data refresh: no character in corporation_id={corporation_id} "
                      f"could read its data this cycle")

    # Corp rows for corporations no character belongs to any more. Runs
    # regardless of the toggle (it's cleanup, not display) and after the
    # corporation_id refresh above, so "belongs to" is current. See
    # report.prune_orphaned_corporation_data for why this one deletes
    # where the failure gate doesn't.
    try:
        removed = report.prune_orphaned_corporation_data()
        if removed:
            print(f"Corporation data refresh: pruned {removed} row(s) for corporations "
                  f"no character is in any more")
    except Exception:
        print("Corporation data refresh: orphan prune failed --")
        traceback.print_exc()

    # manufactured_lots.sync_manufactured_lots and run_matching() both
    # run ONCE here, after every character's industry data (and the
    # primary's trading data) has had a chance to sync this cycle --
    # not per-character. Both operate on the pooled, global lots/
    # transactions ledger (the maintainer, 2026-08-29: trading/cost-basis stays
    # global forever even as characters multiply -- see
    # MULTI_CHARACTER_PLAN.md), and sync_manufactured_lots itself
    # already scans character_industry_jobs across ALL characters with
    # no character_id filter, so running it mid-loop per character
    # would just mean redundant, wasted passes over jobs other
    # characters haven't even synced yet this cycle.
    # What each new batch is expected to earn, while the prices are those of
    # its start (turned_out.py).
    try:
        turned_out.note_batches(_app.get_default_hub())
    except Exception:
        print("Character data refresh: noting what to expect of new jobs failed --")
        traceback.print_exc()

    try:
        summary = manufactured_lots.sync_manufactured_lots(_app.get_default_hub())
        if summary["created"]:
            print(f"Character data refresh: created {summary['created']} manufactured-lot transaction(s)")
        # EVERY SKIP REASON, not just the count created (2026-11-02).
        # A job that gets no cost-basis row is stock the app thinks
        # it has no purchase price for -- when it sells, it lands in
        # unmatched_sales and leaves realized profit altogether. That
        # is a lasting consequence, and it used to be reported only
        # by a per-job line buried in whatever else the refresh
        # printed. Same reasoning as the running-low panel's
        # held-back list: what was NOT done has to be as visible as
        # what was.
        #
        # "Already synced" is not a skip. Those jobs got their row on
        # an earlier refresh, and counting them printed "949 job(s) got
        # NO cost basis (949 already synced)" every five minutes, about
        # nothing at all, until 2026-12-22.
        skipped = {reason.replace("skipped_", "").replace("_", " "): count
                   for reason, count in summary.items()
                   if reason.startswith("skipped_") and count
                   and reason != "skipped_already_synced"}
        if skipped:
            detail = ", ".join(f"{count} {reason}"
                               for reason, count in sorted(skipped.items()))
            print(f"Character data refresh: {sum(skipped.values())} job(s) got "
                  f"NO cost basis ({detail}). Stock from those sells with no "
                  f"purchase price on record.")
    except Exception:
        print("Character data refresh: manufactured-lot sync failed --")
        traceback.print_exc()

    try:
        _app.run_matching()
    except Exception:
        print("Character data refresh: matching failed --")
        traceback.print_exc()

    # Last, because it is about the orders and costs just stored: check them
    # against the market now, so that neither the Overview nor My Orders
    # has to wait for it. Both read the answers this leaves behind.
    try:
        from app_routes.settings_and_orders import _resolve_order_compare_hubs
        _app.get_order_statuses(compare_hubs=_resolve_order_compare_hubs())
    except Exception:
        print("Character data refresh: checking order prices failed --")
        traceback.print_exc()

    _app._CHARACTER_DATA_CACHE["has_run"] = True
    # MEASURED FROM COMPLETION, not from when this cycle started.
    #
    # `now` was captured back at the top of the function, before the
    # lock and before any of the work -- so the next refresh became
    # due 300 seconds after the cycle BEGAN. The effective interval
    # was 300 minus however long a cycle takes, and a cycle here is
    # six characters' wallet, journal, transactions, orders, assets,
    # contracts, blueprints and industry jobs, plus every corp's
    # assets/blueprints/jobs, manufactured lots and a full matching
    # run.
    #
    # Once a cycle takes longer than the TTL, expires_at is ALREADY
    # PAST at the moment it is written, so the next page view or
    # watcher tick starts another full cycle immediately -- and
    # because each thread queued on the lock re-checks against its
    # own clock, several run back to back. From the maintainer's log,
    # 2026-12-18:
    #
    #   00:10:22 Matching complete.
    #   00:10:46 Matching complete.
    #   00:10:48 Matching complete.
    #
    # Three full cycles in 26 seconds, on a five-minute timer. That
    # is a self-sustaining loop: the refreshes drain every ESI rate
    # limit group, the 429s make each cycle slower, and slower cycles
    # make the expiry staler still. It is why the market-order budget
    # never recovered even while the app looked idle, and why a
    # wallet/journal call -- a completely different limit group --
    # was also being refused.
    _app._CHARACTER_DATA_CACHE["expires_at"] = (
        time.time() + _app._CHARACTER_DATA_CACHE_TTL_SECONDS)
    return True


def get_character_data_status():
    has_data = _app._CHARACTER_DATA_CACHE["has_run"]
    seconds_remaining = max(0.0, _app._CHARACTER_DATA_CACHE["expires_at"] - time.time()) if has_data else 0.0
    try:
        synced_at = float(get_setting(SYNCED_AT_SETTING_KEY) or 0) or None
    except ValueError:
        synced_at = None
    return {
        "running": _REFRESH["running"],
        "completed": _REFRESH["completed"],
        "problems": list(_REFRESH["problems"]),
        "synced_at": synced_at,
        "seconds_since_sync": time.time() - synced_at if synced_at else None,
        "has_data": has_data,
        "seconds_remaining": seconds_remaining,
        "ttl_seconds": _app._CHARACTER_DATA_CACHE_TTL_SECONDS,
        "auto_refresh_enabled": is_auto_refresh_enabled(),
    }


def character_data_watcher():
    # IMPORTANT DISTINCTION from what get_or_refresh_character_data() gives
    # you on its own: that function only fires when someone actually loads
    # the Overview page AND the TTL has expired -- it refreshes on the
    # NEXT view after 5 minutes, not proactively every 5 minutes regardless
    # of whether anyone's looking. If nobody visits the Overview page for
    # hours, that path never fires and the data just sits stale -- which is
    # exactly what happened before this watcher existed. This is a true
    # background timer, same pattern as alert_watcher() above, that keeps
    # the data warm on its own on a fixed cadence whether or not the page
    # is ever opened. force_refresh stays False here on purpose: it's a
    # normal TTL-respecting call (a no-op if something else -- a page view,
    # the manual button -- already refreshed it more recently), and
    # allow_interactive stays off (see get_or_refresh_character_data),
    # so this can never pop a login prompt with nobody there to complete it.
    while True:
        time.sleep(_app._CHARACTER_DATA_CACHE_TTL_SECONDS)
        try:
            _app.get_or_refresh_character_data()
        except Exception:
            # 2026-10-03: this loop had no guard, so ANY exception escaping
            # get_or_refresh_character_data killed the thread outright --
            # permanently, until the app was restarted, with nothing in the
            # UI to say that background refresh had stopped. The data just
            # quietly went stale forever.
            #
            # That is reachable: several sync steps catch only
            # requests.exceptions.RequestException while also performing
            # SQLite writes, so a sqlite3.OperationalError ("database is
            # locked" -- a recurring failure in this app) or an
            # IntegrityError walks straight out. The primary character's
            # _refresh_industry_data call is additionally unguarded.
            #
            # A background timer must be the most forgiving thing in the
            # process: log it, keep the loop alive, try again next tick.
            print("Character data watcher: refresh cycle raised -- continuing to the next tick")
            traceback.print_exc()
        top_up_sales_figures()
        back_up()


def start_character_data_watcher():
    watcher_thread = threading.Thread(target=character_data_watcher, daemon=True)
    watcher_thread.start()


@_app.app.route("/refresh/status")
def refresh_status():
    """For base.html's script. Local reads only; it is polled."""
    status = get_character_data_status()
    return {key: status[key] for key in
            ("running", "completed", "problems", "seconds_since_sync")}


@_app.app.route("/refresh", methods=["POST"])
def refresh():
    # Manual override -- forces an immediate pull instead of waiting for
    # the automatic on-view refresh to decide it's due. The page comes
    # straight back and shows it running.
    _app.refresh_in_background(force_refresh=True)
    # Carry the Overview's selected time range back with us (2026-10-04).
    # Without this, acting on the page -- Refresh Now, the auto-refresh
    # checkbox, Mark as personal -- silently dropped you back to All time,
    # which both loses the view and contradicts the feature's own point that
    # the range lives in the URL so a view is bookmarkable. Validated the
    # same way the Overview route validates it, so a junk value in the form
    # can't be bounced back into the redirect.
    #
    # My Orders has a Refresh button of its own as of 2026-12-22, so go
    # back there when that is where it was pressed.
    if urlparse(request.referrer or "").path == url_for("orders"):
        return redirect(url_for("orders", **report.order_filter_from_referrer(request.referrer)))
    return redirect(url_for("report", **report.profit_range_from_referrer(request.referrer)))


@_app.app.route("/settings/auto_refresh", methods=["POST"])
def settings_auto_refresh():
    """
    Toggles the Overview page's "Auto-refresh from ESI" checkbox --
    persisted (see db.set_setting/is_auto_refresh_enabled) so it sticks
    across app restarts, not just this browser session. A checkbox that's
    UNCHECKED simply isn't included in form data at all (HTML forms only
    ever submit checked boxes), so "the field is missing" IS the off
    signal here -- there's no separate hidden fallback input needed the
    way a <select> would need one.
    """
    set_auto_refresh_enabled(request.form.get("auto_refresh_enabled") == "on")
    # Carry the Overview's selected time range back with us (2026-10-04).
    # Without this, acting on the page -- Refresh Now, the auto-refresh
    # checkbox, Mark as personal -- silently dropped you back to All time,
    # which both loses the view and contradicts the feature's own point that
    # the range lives in the URL so a view is bookmarkable. Validated the
    # same way the Overview route validates it, so a junk value in the form
    # can't be bounced back into the redirect.
    return redirect(url_for("report", **report.profit_range_from_referrer(request.referrer)))


@_app.app.route("/settings/include_corp_assets", methods=["POST"])
def settings_include_corp_assets():
    """
    Toggles the Production page's "Include corp hangar" checkbox (the maintainer,
    2026-10-02). Persisted and redirected exactly like
    settings_exclude_abyssal_blueprints below -- back to whatever
    Production view the checkbox was submitted from, via Referer.

    Switching it OFF does not delete anything already synced; switching it
    back ON shows that data again immediately. Switching it on for the
    FIRST time, though, has nothing to show until the next refresh runs
    the corp sync -- see _refresh_corporation_data.
    """
    set_corp_assets_enabled(request.form.get("include_corp_assets") == "on")
    referrer = request.referrer
    if referrer and urlparse(referrer).path == url_for("production"):
        return redirect(referrer)
    return redirect(url_for("production"))


@_app.app.route("/settings/build_location_stock_only", methods=["POST"])
def settings_build_location_stock_only():
    """
    Toggles "Only count material at the build location" (the maintainer,
    2026-10-13: "I have been short on some items when I go to build" ->
    "Is there a way to add an option where it will only look at the build
    location for material?"). Persisted and redirected exactly like
    settings_include_corp_assets above.

    On (the default) is the honest answer for a shopping list, since a
    job can only consume what's loose in its own hangar. Off counts every
    unit owned anywhere, which is what you want if you plan to haul it
    all in first.
    """
    db.set_build_location_stock_only(request.form.get("build_location_stock_only") == "on")
    referrer = request.referrer
    if referrer and urlparse(referrer).path == url_for("production"):
        return redirect(referrer)
    return redirect(url_for("production"))


@_app.app.route("/settings/use_decryptors", methods=["POST"])
def settings_use_decryptors():
    """Whether the lists of what to invent may count on one: industry_calculator.decryptors."""
    industry_calculator.decryptors.set_used(request.form.get("use_decryptors") == "on")
    referrer = request.referrer
    if referrer and urlparse(referrer).path == url_for("production"):
        return redirect(referrer)
    return redirect(url_for("production"))


@_app.app.route("/settings/start_other_hubs", methods=["POST"])
def settings_start_other_hubs():
    """Whether What to start may make something for another hub: what_to_start.at_best_hub."""
    import what_to_start
    what_to_start.set_other_hubs(request.form.get("start_other_hubs") == "on")
    referrer = request.referrer
    if referrer and urlparse(referrer).path == url_for("production"):
        return redirect(referrer)
    return redirect(url_for("production"))


@_app.app.route("/settings/exclude_abyssal_blueprints", methods=["POST"])
def settings_exclude_abyssal_blueprints():
    """
    Toggles the Production page's "Exclude Abyssal blueprint copies"
    checkbox -- persisted the same way as settings_auto_refresh above
    (see db.set_setting/is_abyssal_excluded), so it sticks across app
    restarts and applies no matter which Production activity tab you're
    on. See industry_calculator.is_abyssal_blueprint for exactly what
    "Abyssal" means here and why it has to be a name match.

    Redirects back to wherever the checkbox was actually submitted from
    (same activity/hub/sort/limit -- via the Referer header, which a
    same-origin form POST always sends) rather than reconstructing every
    possible Production query-param combination by hand; falls back to a
    bare /production if that header is missing or doesn't look like our
    own Production page (e.g. blocked by the browser).
    """
    set_abyssal_excluded(request.form.get("exclude_abyssal_blueprints") == "on")
    referrer = request.referrer
    if referrer and urlparse(referrer).path == url_for("production"):
        return redirect(referrer)
    return redirect(url_for("production"))
