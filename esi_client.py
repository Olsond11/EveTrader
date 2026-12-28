import collections
import contextlib
import threading
import time

import requests
import app_identity
from auth import get_token, get_character_id  # noqa: F401 -- get_character_id re-exported, see auth.py's docstring on it
from db import get_connection

BASE_URL = "https://esi.evetech.net/latest"
# Which wallet-journal ref_types are worth keeping. The journal is fetched
# in full on every sync and most of it is noise for this app, so everything
# not listed here is dropped on ingest rather than stored.
#
# The maintainer, 2026-09-26 ("does this app track purchases made from the loyalty
# point store?"): it didn't, and this is why. An LP store purchase never
# appears in /wallet/transactions/ at all -- that endpoint is market orders
# only -- so there's no buy transaction and therefore no cost basis for
# anything bought with loyalty points. The ISK half of the purchase DOES
# appear here, as ref_type "lp_store", and this filter was throwing it away.
#
# Keeping it doesn't by itself attribute a cost to a specific blueprint (the
# journal entry doesn't carry a type_id, and ESI has no LP transaction log
# at all -- still an open community request as of mid-2026), but it's the
# only record of the ISK side that exists, and it's timestamped, which is
# the hook for correlating against a blueprint showing up in /blueprints/.
# Every consumer of journal_entries filters on ref_type explicitly
# (report.get_total_broker_fees, matching.get_tax_totals_by_date,
# arbitrage_calculator's fee totals), so widening this cannot contaminate
# any existing fee or tax number.
#
# "market_provider_tax" (2026-12-23) is the SCC's 0.5% on an order in a
# player structure. There the brokers_fee entry is the owner's share alone:
# his were exactly 0.300% of the order at a structure called "0.3%", until
# the owner raised it. The SCC's share was thrown away here, so his fees
# came out too low. report.BROKER_FEES_SQL counts both.
RELEVANT_REF_TYPES = {"transaction_tax", "brokers_fee", "lp_store", "market_provider_tax"}

# requests has NO default timeout -- a call with none can block forever if
# ESI accepts the TCP connection but never responds (a slow/hanging
# upstream looks exactly like this from our side), not just error out
# quickly. undercut_check.py already documented and fixed this for its own
# ESI calls (see its ESI_REQUEST_TIMEOUT) after it made My Orders/Overview
# feel like it had stopped loading entirely; several of the character-data
# calls in THIS file (wallet transactions, skills, blueprints, industry
# jobs, assets -- all paged through fetch_all_pages, plus the two UI
# remote-command calls) had the exact same gap. Every requests.get/post
# call below now passes a timeout; this constant is the shared default.
ESI_REQUEST_TIMEOUT = 15


# One request that fails for a reason that has nothing to do with this app
# (an ESI server error, a dropped connection, a slow reply) is asked again
# once. These calls run in long chains -- every page of the wallet
# journal, then six characters' assets -- where one 504 used to lose the
# whole step until the next refresh.
_SERVER_TROUBLE = {500, 502, 503, 504}
RETRY_PAUSE_SECONDS = 1.0

# url -> when ESI said it may be asked again. Until then the answer can
# only be another refusal: on 2026-12-18 the wallet journal was asked for
# and refused eleven times in forty minutes.
_REFUSED_UNTIL = {}
RETRY_AFTER_FALLBACK_SECONDS = 60.0


class EsiRateLimited(requests.exceptions.RequestException):
    """ESI has asked for a pause and it isn't over. Nothing was requested."""


def _send(method, url, **kwargs):
    waiting = _REFUSED_UNTIL.get(url, 0) - time.time()
    if waiting > 0:
        raise EsiRateLimited(
            f"ESI asked for a {waiting:.0f}s pause on {url}; not asked again yet")
    for attempt in (1, 2):
        try:
            # Looked up on `requests` each time, not bound once: the test
            # suite replaces requests.get to keep itself off the network.
            resp = getattr(requests, method)(url, **kwargs)
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
            if attempt == 2:
                raise
        else:
            if resp.status_code == 429:
                try:
                    pause = float(resp.headers.get("Retry-After"))
                except (TypeError, ValueError):
                    pause = RETRY_AFTER_FALLBACK_SECONDS
                _REFUSED_UNTIL[url] = time.time() + pause
            if resp.status_code not in _SERVER_TROUBLE or attempt == 2:
                return resp
        time.sleep(RETRY_PAUSE_SECONDS)


def _get(url, **kwargs):
    return _send("get", url, **kwargs)


def get_headers(token):
    """
    Authorization plus the app's User-Agent (app_identity.request_headers).

    THE USER-AGENT WAS MISSING HERE UNTIL 2026-12-11, and this is the
    function every authenticated call in this file routes through -- 21
    request sites covering the wallet, market orders, blueprints, industry
    jobs, assets, contracts and the loyalty store. All of them went out as
    a plain `python-requests/x.y`, which is exactly what ESI's
    best-practices page asks callers not to do and which it says can get
    an app banned from the resources. market_universe and sde_import had
    each noticed the problem and fixed it for their own traffic with their
    own copy of the string; this file, carrying most of the volume, had
    not. app_identity is now the single answer for all three.
    """
    return app_identity.request_headers(
        {"Authorization": f"Bearer {token['access_token']}"})


def fetch_all_pages(url, token, extra_params=None):
    """
    Walk ESI's page-based pagination (page param + X-Pages header).

    extra_params (2026-10-04) are merged into every page request, for
    endpoints that need a query parameter alongside the paging -- the corp
    industry-jobs endpoint needs include_completed, and dropping it on page
    2+ would silently return a different result set for later pages than
    the first.
    """
    headers = get_headers(token)
    page = 1
    results = []
    while True:
        params = {"page": page}
        if extra_params:
            params.update(extra_params)
        resp = _get(url, headers=headers, params=params, timeout=ESI_REQUEST_TIMEOUT)
        resp.raise_for_status()
        results.extend(resp.json())
        total_pages = int(resp.headers.get("X-Pages", 1))
        if page >= total_pages:
            break
        page += 1
    return results


def fetch_wallet_transactions(character_id, token):
    """
    /wallet/transactions/ does NOT use ESI's usual page-based pagination
    (no `page` param, no X-Pages response header) -- it uses from_id
    pagination instead: an unparameterized call returns the most recent
    batch, and each older batch is fetched by passing from_id set to the
    OLDEST transaction_id seen so far. Per EVE's own docs
    (https://developers.eveonline.com/docs/services/esi/pagination/from-id/),
    that from_id record is always included again in the response you get
    back, so the walk is complete once a batch introduces no transaction_id
    we haven't already seen.

    This app used to call fetch_all_pages() here, which sends `?page=1`
    and reads X-Pages -- both meaningless to this endpoint, so that loop
    silently ran exactly once and returned only the single most recent
    batch every time. Since Current Holdings/cost-basis is built entirely
    from this table (see matching.run_matching), a heavy trader with more
    transactions than fit in one batch would have their whole earlier
    trading history silently missing -- including buys whose matching lot
    would otherwise correctly get consumed by an already-fetched later
    sell, and, more broadly, a large chunk of real transaction history
    just never showing up anywhere in the app at all.
    """
    url = f"{BASE_URL}/characters/{character_id}/wallet/transactions/"
    headers = get_headers(token)

    all_transactions = []
    seen_ids = set()
    from_id = None
    # Generous but finite -- guards against an infinite loop if ESI ever
    # returns something that doesn't make forward progress, without
    # silently truncating any real character's history (even a very
    # active trader's full lifetime transaction count shouldn't come
    # anywhere close to this many batches).
    for _ in range(2000):
        params = {"from_id": from_id} if from_id is not None else {}
        resp = _get(url, headers=headers, params=params, timeout=ESI_REQUEST_TIMEOUT)
        resp.raise_for_status()
        batch = resp.json()
        if not batch:
            break

        new_ids = [t["transaction_id"] for t in batch if t["transaction_id"] not in seen_ids]
        if not new_ids:
            # Nothing but the already-seen from_id record came back --
            # we've reached the oldest transaction available.
            break

        for t in batch:
            if t["transaction_id"] not in seen_ids:
                seen_ids.add(t["transaction_id"])
                all_transactions.append(t)

        oldest_id_this_batch = min(t["transaction_id"] for t in batch)
        if from_id is not None and oldest_id_this_batch >= from_id:
            break  # not making progress -- stop rather than loop forever
        from_id = oldest_id_this_batch

    return all_transactions


def fetch_wallet_journal(character_id, token):
    url = f"{BASE_URL}/characters/{character_id}/wallet/journal/"
    return fetch_all_pages(url, token)


def store_transactions(transactions):
    conn = get_connection()
    try:
        cur = conn.cursor()
        for t in transactions:
            cur.execute("""
                INSERT OR IGNORE INTO transactions
                (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (
                t["transaction_id"], t["date"], t["type_id"],
                t["quantity"], t["unit_price"], int(t["is_buy"]), t["location_id"]
            ))
        conn.commit()
    finally:
        conn.close()


def store_journal_entries(journal):
    conn = get_connection()
    try:
        cur = conn.cursor()
        for j in journal:
            if j["ref_type"] not in RELEVANT_REF_TYPES:
                continue
            cur.execute("""
                INSERT OR IGNORE INTO journal_entries
                (journal_id, date, ref_type, amount, context_id, description)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (
                j["id"], j["date"], j["ref_type"], j["amount"], j.get("context_id"),
                # Stored from 2026-09-26 for lp_store's sake: the journal entry
                # carries no type_id, so its free-text description is the only
                # field that hints at WHAT an LP purchase actually bought. Kept
                # for every ref_type rather than just lp_store, since it costs
                # nothing and the column has to exist either way. Rows written
                # before this stay NULL -- there's no way to backfill a field
                # that was never stored, though a later sync re-fetches the
                # whole journal and INSERT OR IGNORE means those rows keep
                # their NULL rather than being updated.
                j.get("description"),
            ))
        conn.commit()
    finally:
        conn.close()

def open_market_details(type_id, token):
    """
    Asks the ESI UI endpoint to pop open the market details window for
    this type_id inside the actual EVE client -- not a browser link, a
    live remote command. Requires the esi-ui.open_window.v1 scope on the
    token, and only does anything if the authenticated character is
    currently logged in and online in the client; otherwise ESI just
    accepts the request and drops it (no error, no visible effect).
    """
    url = f"{BASE_URL}/ui/openwindow/marketdetails/"
    resp = requests.post(url, params={"type_id": type_id}, headers=get_headers(token), timeout=ESI_REQUEST_TIMEOUT)
    resp.raise_for_status()


def set_autopilot_waypoint(destination_id, token, add_to_beginning=False, clear_other_waypoints=False):
    """
    Asks ESI to add a waypoint (solar system, station, or structure ID all
    work) to the client's autopilot -- same remote-command pattern as
    open_market_details, only does anything if the character is currently
    online. Requires the esi-ui.write_waypoint.v1 scope.

    clear_other_waypoints=True replaces the whole route with just this
    stop; False appends it. Two calls back to back -- first with
    clear_other_waypoints=True for the buy station, then a second with
    clear_other_waypoints=False for the sell station -- builds a full
    buy-then-sell route for a single trade.
    """
    url = f"{BASE_URL}/ui/autopilot/waypoint/"
    params = {
        "destination_id": destination_id,
        "add_to_beginning": add_to_beginning,
        "clear_other_waypoints": clear_other_waypoints,
    }
    resp = requests.post(url, params=params, headers=get_headers(token), timeout=ESI_REQUEST_TIMEOUT)
    resp.raise_for_status()


# Dropped by the bisect in fetch_item_names below: ids ESI will not
# resolve, so the next call in the same process doesn't pay to rediscover
# them. Process-lifetime only and deliberately not persisted -- an id can
# start resolving again after a patch, and a cache on disk would outlive
# the reason it was written.
_UNRESOLVABLE_TYPE_IDS = set()


def fetch_item_names(type_ids):
    """
    Batch-fetch names for a list of type_ids via /universe/names/.

    ONE BAD ID USED TO COST THE WHOLE BATCH. That endpoint 404s the
    entire request if a single id in it is unresolvable, and this posts
    up to 1,000 at a time -- so one dead type_id took 999 good names
    down with it and the caller logged a warning and moved on. The maintainer hit
    it on 2026-10-26 importing the SDE: 3,476 new ids, none of them
    named, every one of which ESI would have happily resolved but for
    the company it was keeping. Several other callers (asset syncs,
    blueprint syncs) post batches straight off ESI's own data and have
    been exposed to the same thing without anyone noticing, because a
    missing name is invisible until you look at the one row that has
    none.

    So a rejected batch is now SPLIT and retried rather than lost.
    Bisecting isolates the bad ids in about log2(n) extra requests per
    id, and the recursion bottoms out at a single id -- which is the
    only size at which "ESI won't resolve this" is a fact about a
    specific id rather than a guess about a group.

    Only 400/404 bisect. A timeout or a 5xx is ESI having a bad day, not
    a bad id, and splitting the batch would turn one outage into
    hundreds of requests against a service already in trouble -- those
    still raise, exactly as before.
    """
    url = f"{BASE_URL}/universe/names/"
    results = []
    unresolved = []
    pending = [i for i in dict.fromkeys(type_ids)
               if i not in _UNRESOLVABLE_TYPE_IDS]

    def fetch(batch):
        resp = _send("post", url, json=batch, timeout=ESI_REQUEST_TIMEOUT, headers=app_identity.request_headers())
        if resp.status_code in (400, 404):
            if len(batch) == 1:
                unresolved.append(batch[0])
                _UNRESOLVABLE_TYPE_IDS.add(batch[0])
                return
            middle = len(batch) // 2
            fetch(batch[:middle])
            fetch(batch[middle:])
            return
        resp.raise_for_status()
        results.extend(resp.json())

    batch_size = 1000
    for i in range(0, len(pending), batch_size):
        fetch(pending[i:i + batch_size])

    if unresolved:
        # Named, not just counted: an id that stops resolving is usually
        # a type the game removed, and knowing WHICH is the difference
        # between a shrug and a lead.
        shown = ", ".join(str(i) for i in unresolved[:10])
        more = f" (+{len(unresolved) - 10} more)" if len(unresolved) > 10 else ""
        print(f"  NOTE: ESI could not resolve {len(unresolved)} type_id(s): "
              f"{shown}{more}. Every other name in the batch was kept.")
    return results


def unnamed_type_ids(type_ids):
    """
    The type_ids this app has no name for yet -- the only ones worth
    passing to fetch_item_names, since store_items keeps the name it has.

    Every sync used to ask ESI for the names of everything it touched:
    every item in every hangar, for six characters and the corporation,
    every five minutes, and then discard all of it. That was also a reason
    to fail. On 2026-12-20 and 21 a /universe/names/ outage stopped
    skills, assets and blueprints from updating, none of which needed it.
    """
    wanted = set(type_ids)
    if not wanted:
        return wanted
    conn = get_connection()
    try:
        ids = list(wanted)
        for i in range(0, len(ids), 900):
            chunk = ids[i:i + 900]
            wanted.difference_update(row[0] for row in conn.execute(
                f"SELECT type_id FROM items WHERE type_id IN "
                f"({','.join('?' * len(chunk))}) AND name NOT LIKE 'type_id %'",
                chunk))
    finally:
        conn.close()
    return wanted


def store_items(names_data):
    conn = get_connection()
    try:
        conn.executemany("""
            INSERT INTO items (type_id, name) VALUES (?, ?)
            ON CONFLICT(type_id) DO UPDATE SET name = excluded.name
            -- Only ever replaces the "type_id 12345" stand-in, never a name.
            WHERE items.name LIKE 'type_id %'
        """, [(entry["id"], entry["name"]) for entry in names_data
              # /universe/names/ can return other categories if IDs overlap
              if entry["category"] == "inventory_type"])
        conn.commit()
    finally:
        conn.close()


def fetch_type_ids_by_exact_name(names):
    """
    Reverse of fetch_item_names: resolves EXACT item names -> type_id via
    /universe/ids/ (public, no auth). Only exact, case-sensitive-ish full
    names resolve -- this is not a search/substring endpoint. Used by
    market_volatility.py to look up known items (e.g. this year's Alliance
    Tournament prize ships) that may not be in the local `items` cache yet
    -- most of this app's other lookups only ever go type_id -> name, this
    is the one place a name is the only thing known up front.

    Returns a list of {"id": type_id, "name": ...} dicts, in the same
    shape store_items() expects (category="inventory_type" filled in here
    since /universe/ids/ nests results under "inventory_types" instead of
    tagging each row like /universe/names/ does). Silently skips any name
    that doesn't resolve to anything (a typo, or an item CCP hasn't
    released yet) rather than raising -- a partial curated list is more
    useful than none of it working over one bad entry.
    """
    names = [n for n in dict.fromkeys(names) if n]  # dedupe, drop blanks, preserve order
    if not names:
        return []
    url = f"{BASE_URL}/universe/ids/"
    resp = requests.post(url, json=names, timeout=ESI_REQUEST_TIMEOUT, headers=app_identity.request_headers())
    resp.raise_for_status()
    data = resp.json()
    return [
        {"id": row["id"], "name": row["name"], "category": "inventory_type"}
        for row in (data.get("inventory_types") or [])
    ]

# ---------------------------------------------------------------------------
# Industry / blueprint / skills -- see INDUSTRY_PLAN.md for the original
# feature plan. The three scopes these need (esi-skills.read_skills.v1,
# esi-characters.read_blueprints.v1, esi-industry.read_character_jobs.v1)
# were added to auth.SCOPES together so a re-login only has to happen once
# -- see auth.py's comment there. character_skills is used by
# arbitrage_calculator.get_skill_based_fee_components, for exact
# sales-tax/broker-fee rates instead of a journal-derived estimate.
# character_blueprints/character_industry_jobs now back the Production
# page (industry_calculator.py) -- industry_jobs is additionally synced
# with include_completed=True (below) so manufactured_lots.py can turn a
# delivered manufacturing job into a real cost-basis lot for its output.
# ---------------------------------------------------------------------------

def fetch_character_skills(character_id, token):
    """Needs esi-skills.read_skills.v1. Returns {skills: [...], total_sp, ...}."""
    url = f"{BASE_URL}/characters/{character_id}/skills/"
    resp = _get(url, headers=get_headers(token), timeout=ESI_REQUEST_TIMEOUT)
    resp.raise_for_status()
    return resp.json()


def store_character_skills(character_id, skills_data):
    """
    skills_data is the raw dict from fetch_character_skills (has a
    "skills" list). Caller must have already resolved/stored item names
    for every skill_id via fetch_item_names/store_items first --
    character_skills.skill_type_id has a FK to items(type_id), and a
    skill's name is never already there the way a traded item's would be.

    character_id (the maintainer, 2026-08-29 -- multi-character support) scopes
    both the stale-prune and the upsert to just THIS character's rows.
    Before this parameter existed, the stale-prune below compared "every
    skill row in the whole table" against "this fetch's skill_ids" with
    no character distinction at all -- harmless with one character (one
    fetch WAS the whole table's truth), but with several, character A's
    sync would have deleted every skill row belonging to characters B
    through F, since none of THEIR skill_ids would be in A's own fetch.
    Same reasoning applies to every other store_* function in this file.
    """
    conn = get_connection()
    try:
        cur = conn.cursor()
        skills = skills_data.get("skills", [])

        current_ids = {s["skill_id"] for s in skills}
        cur.execute("SELECT skill_type_id FROM character_skills WHERE character_id = ?", (character_id,))
        existing_ids = {row[0] for row in cur.fetchall()}
        for stale_id in existing_ids - current_ids:
            # A skill can't actually be untrained in EVE, but handle it anyway
            # for symmetry with every other sync function in this app (and in
            # case a respec or a data correction ever removes one).
            cur.execute(
                "DELETE FROM character_skills WHERE character_id = ? AND skill_type_id = ?",
                (character_id, stale_id),
            )

        for s in skills:
            cur.execute("""
                INSERT INTO character_skills
                (character_id, skill_type_id, trained_skill_level, skillpoints_in_skill, active_skill_level)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(character_id, skill_type_id) DO UPDATE SET
                    trained_skill_level = excluded.trained_skill_level,
                    skillpoints_in_skill = excluded.skillpoints_in_skill,
                    active_skill_level = excluded.active_skill_level
            """, (
                character_id, s["skill_id"], s["trained_skill_level"], s["skillpoints_in_skill"],
                s.get("active_skill_level"),
            ))
        conn.commit()
    finally:
        conn.close()


def fetch_character_blueprints(character_id, token):
    """Needs esi-characters.read_blueprints.v1. Paginated like transactions."""
    url = f"{BASE_URL}/characters/{character_id}/blueprints/"
    return fetch_all_pages(url, token)


def store_character_blueprints(character_id, blueprints_data):
    """
    Caller must have already resolved/stored item names (type_id) AND
    station/structure names (location_id) for everything in
    blueprints_data first -- character_blueprints has FK constraints on
    both, and SQLite enforces them here (db.get_connection turns that on).

    character_id (the maintainer, 2026-08-29) scopes the stale-prune to just this
    character's own blueprints -- see store_character_skills' docstring
    for why that matters once more than one character syncs into this
    same table. item_id itself is still the primary key (globally unique
    across characters, CCP's own item-ID space -- see Schema.sql), so the
    ON CONFLICT target is unchanged; character_id is just backfilled onto
    each row alongside every other field.
    """
    conn = get_connection()
    try:
        cur = conn.cursor()

        current_ids = {b["item_id"] for b in blueprints_data}
        cur.execute("SELECT item_id FROM character_blueprints WHERE character_id = ?", (character_id,))
        existing_ids = {row[0] for row in cur.fetchall()}
        for stale_id in existing_ids - current_ids:
            cur.execute(
                "DELETE FROM character_blueprints WHERE character_id = ? AND item_id = ?",
                (character_id, stale_id),
            )

        for b in blueprints_data:
            cur.execute("""
                INSERT INTO character_blueprints
                (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_id) DO UPDATE SET
                    character_id = excluded.character_id,
                    type_id = excluded.type_id,
                    location_id = excluded.location_id,
                    quantity = excluded.quantity,
                    material_efficiency = excluded.material_efficiency,
                    time_efficiency = excluded.time_efficiency,
                    runs = excluded.runs
            """, (
                b["item_id"], character_id, b["type_id"], b["location_id"], b["quantity"],
                b["material_efficiency"], b["time_efficiency"], b.get("runs"),
            ))
        conn.commit()
    finally:
        conn.close()


def fetch_character_contracts(character_id, token):
    """
    Needs esi-contracts.read_character_contracts.v1. Paginated.

    Returns contracts where this character is the issuer, the acceptor
    OR the assignee -- so the same contract can come back under two of
    the maintainer's characters. contract_id is CCP's own globally-unique id, and
    store_contracts upserts on it, so that is one row seen twice rather
    than a duplicate.

    ONLY THE LAST 30 DAYS, plus anything still in_progress. There is no
    parameter to ask for more and no way to backfill, which is why this
    is synced on the ordinary refresh cycle rather than on demand: a
    contract that completes and ages out between two runs of the app is
    gone from ESI permanently.
    """
    url = f"{BASE_URL}/characters/{character_id}/contracts/"
    return fetch_all_pages(url, token)


def fetch_contract_items(character_id, contract_id, token):
    """
    The items in one contract. Needs the same scope.

    Fetched ONCE per contract and never refreshed -- a contract's
    contents are fixed when it is created, and ESI caches this for an
    hour, so re-reading it is pure waste. See contracts.items_fetched_at.

    A 404 means the contract has no readable item list (some types
    carry none, and an expired one can stop serving them); returned as
    [] rather than raised, the same way fetch_market_history treats a
    404 as "nothing here" instead of a failure.
    """
    url = f"{BASE_URL}/characters/{character_id}/contracts/{contract_id}/items/"
    resp = _get(url, headers=get_headers(token),
                        timeout=ESI_REQUEST_TIMEOUT)
    if resp.status_code == 404:
        return []
    resp.raise_for_status()
    return resp.json()


def store_contracts(character_id, contracts_data):
    """
    Upsert contracts, preserving first_seen_at and items_fetched_at.

    NEVER PRUNES. Every other sync in this app replaces "what is true
    now" wholesale -- character_orders drops closed orders, industry
    jobs drop old ones -- because ESI will always tell you the current
    state again. Contracts are the exception: ESI forgets them after 30
    days, so anything dropped here is unrecoverable. This table only
    ever grows.
    """
    if not contracts_data:
        return 0
    now = time.time()
    conn = get_connection()
    try:
        cur = conn.cursor()
        for c in contracts_data:
            cur.execute("""
                INSERT INTO contracts
                (contract_id, seen_by_character_id, issuer_id,
                 issuer_corporation_id, assignee_id, acceptor_id, type, status,
                 title, for_corporation, availability, date_issued, date_expired,
                 date_accepted, date_completed, price, reward, collateral, buyout,
                 volume, days_to_complete, start_location_id, end_location_id,
                 first_seen_at, last_seen_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(contract_id) DO UPDATE SET
                    status = excluded.status,
                    acceptor_id = excluded.acceptor_id,
                    date_accepted = excluded.date_accepted,
                    date_completed = excluded.date_completed,
                    last_seen_at = excluded.last_seen_at
            """, (
                c["contract_id"], character_id, c.get("issuer_id"),
                c.get("issuer_corporation_id"), c.get("assignee_id"),
                c.get("acceptor_id"), c.get("type"), c.get("status"),
                c.get("title"), 1 if c.get("for_corporation") else 0,
                c.get("availability"), c.get("date_issued"), c.get("date_expired"),
                c.get("date_accepted"), c.get("date_completed"), c.get("price"),
                c.get("reward"), c.get("collateral"), c.get("buyout"),
                c.get("volume"), c.get("days_to_complete"),
                c.get("start_location_id"), c.get("end_location_id"), now, now,
            ))
        conn.commit()
    finally:
        conn.close()
    return len(contracts_data)


def record_contracts_sync(character_id):
    """
    Mark this character's contracts list as successfully synced, now.

    Called ONLY after store_contracts has committed, never before the
    fetch and never on failure: the column answers "when did this last
    definitely work". A stamp written on attempt would make a character
    whose token lost the scope look healthy forever, which is the exact
    failure this column exists to expose.

    Deliberately separate from store_contracts rather than folded into
    it, because store_contracts returns early on an empty list -- and an
    empty list is precisely the case that most needs recording. A
    character with no contracts must still be able to say "checked, and
    there were none".
    """
    conn = get_connection()
    try:
        conn.execute("UPDATE characters SET contracts_synced_at = ? WHERE character_id = ?",
                     (time.time(), character_id))
        conn.commit()
    finally:
        conn.close()


def contracts_missing_items(character_id=None, limit=None):
    """
    [(contract_id, seen_by_character_id)] for contracts whose items have
    never been read. Oldest first, so a backlog drains in the order the
    contracts happened rather than at random.

    character_id SCOPES THE QUERY, and the caller must pass it rather
    than filtering the result. The items endpoint is per-character -- an
    alt's token cannot read a contract another character captured -- so
    a caller has to narrow to its own either way. Doing it after the
    LIMIT is what breaks: with 20 of character A's contracts queued, a
    limit of 20 returns 20 rows of A's, character B filters them all
    out, and B reads none of its own items until A has fully drained.
    Found by test_contract_refresh_wiring.py, which asked for exactly
    that case.

    Left optional because the diagnostic and the backlog-total line want
    the whole picture across characters.
    """
    conn = get_connection()
    try:
        sql = ("SELECT contract_id, seen_by_character_id FROM contracts "
               "WHERE items_fetched_at IS NULL")
        params = []
        if character_id is not None:
            sql += " AND seen_by_character_id = ?"
            params.append(character_id)
        sql += " ORDER BY date_issued"
        if limit:
            sql += f" LIMIT {int(limit)}"
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def store_contract_items(contract_id, items_data):
    """
    Write one contract's items and stamp items_fetched_at, in the same
    transaction as the rows -- a timestamp committed separately could
    outlive a rolled-back write and claim contents that are not there.

    Stamped even when the list is EMPTY: "this contract has no readable
    items" is a real answer, and leaving it NULL would make the app ask
    ESI again on every single sync, forever.
    """
    conn = get_connection()
    try:
        cur = conn.cursor()
        for item in items_data or []:
            cur.execute("""
                INSERT OR REPLACE INTO contract_items
                (record_id, contract_id, type_id, quantity, is_included,
                 is_singleton, raw_quantity)
                VALUES (?,?,?,?,?,?,?)
            """, (
                item["record_id"], contract_id, item["type_id"],
                item.get("quantity"), 1 if item.get("is_included") else 0,
                1 if item.get("is_singleton") else 0, item.get("raw_quantity"),
            ))
        cur.execute("UPDATE contracts SET items_fetched_at = ? WHERE contract_id = ?",
                    (time.time(), contract_id))
        conn.commit()
    finally:
        conn.close()
    return len(items_data or [])


def fetch_character_industry_jobs(character_id, token, include_completed=False):
    """Needs esi-industry.read_character_jobs.v1."""
    url = f"{BASE_URL}/characters/{character_id}/industry/jobs/"
    resp = _get(
        url, headers=get_headers(token),
        params={"include_completed": include_completed},
        timeout=ESI_REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()


def store_character_industry_jobs(character_id, jobs_data):
    """
    No FK constraints on this table (see Schema.sql), so unlike
    blueprints/skills this can be stored directly with no name/station
    resolution pass first.

    character_id (the maintainer, 2026-08-29) scopes the stale-prune to just this
    character's own jobs -- see store_character_skills' docstring for why
    that matters once more than one character syncs into this same
    table. job_id itself is still the primary key (globally unique across
    characters), so the ON CONFLICT target is unchanged.
    """
    conn = get_connection()
    try:
        cur = conn.cursor()

        current_ids = {j["job_id"] for j in jobs_data}
        cur.execute("SELECT job_id FROM character_industry_jobs WHERE character_id = ?", (character_id,))
        existing_ids = {row[0] for row in cur.fetchall()}
        for stale_id in existing_ids - current_ids:
            cur.execute(
                "DELETE FROM character_industry_jobs WHERE character_id = ? AND job_id = ?",
                (character_id, stale_id),
            )

        for j in jobs_data:
            cur.execute("""
                INSERT INTO character_industry_jobs
                (job_id, character_id, activity_id, blueprint_type_id, blueprint_id, product_type_id, runs, status, start_date, end_date, facility_id, cost, completed_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    character_id = excluded.character_id,
                    activity_id = excluded.activity_id,
                    blueprint_type_id = excluded.blueprint_type_id,
                    blueprint_id = excluded.blueprint_id,
                    product_type_id = excluded.product_type_id,
                    runs = excluded.runs,
                    status = excluded.status,
                    start_date = excluded.start_date,
                    end_date = excluded.end_date,
                    facility_id = excluded.facility_id,
                    cost = excluded.cost,
                    completed_date = excluded.completed_date
            """, (
                j["job_id"], character_id, j["activity_id"], j["blueprint_type_id"], j.get("blueprint_id"), j.get("product_type_id"),
                j["runs"], j["status"], j["start_date"], j["end_date"],
                j.get("facility_id"), j.get("cost"), j.get("completed_date"),
            ))
        conn.commit()
    finally:
        conn.close()


def fetch_character_assets(character_id, token):
    """
    Needs esi-assets.read_assets.v1. Unlike wallet transactions, /assets/
    DOES use ESI's normal page-based pagination (page param + X-Pages
    header) -- confirmed against ESI's docs before writing this, precisely
    to avoid repeating the from_id-vs-page mistake fetch_wallet_transactions
    used to make. fetch_all_pages() is the right tool here.
    """
    url = f"{BASE_URL}/characters/{character_id}/assets/"
    return fetch_all_pages(url, token)


def store_character_assets(character_id, assets):
    """
    Full current-state snapshot -- unlike every other store_* function in
    this file, this always fully replaces THIS CHARACTER's rows (DELETE
    scoped to character_id, then re-insert everything current) rather than
    diffing against existing rows one by one. There's no natural
    "unchanged" row to skip here: an asset can silently change
    location_id/location_flag (a ship undocks, a container gets repacked)
    with no change to item_id, so a partial update could leave stale
    fields sitting on a same-looking row. A full replace of this
    character's own rows is simpler and just as cheap at the size of one
    character's asset list.

    character_id (the maintainer, 2026-08-29) scopes that DELETE to just this
    character's own rows -- this was the worst of the stale-prune bugs
    fixed for multi-character support (see store_character_skills'
    docstring for the general shape of the problem): before this
    parameter existed, the DELETE below was a bare `DELETE FROM
    character_assets` with no scoping at all, so ANY character's asset
    sync wiped every OTHER character's assets too, every single time.

    The INSERT itself, though, still has to be an upsert (`ON
    CONFLICT(item_id) DO UPDATE`), same reasoning as
    store_character_blueprints/store_character_industry_jobs -- item_id is
    CCP's own globally-unique item-ID space (see Schema.sql), not scoped
    per character, so an item that changed hands (sold/contracted/traded
    to a different one of the maintainer's own synced characters, or simply reread
    under a different character's assets listing) can still have a row
    sitting under its PREVIOUS owner's character_id -- one this
    character's own DELETE above never touches. The maintainer hit exactly this
    2026-09-05: a plain `INSERT INTO character_assets` blew up with
    `UNIQUE constraint failed: character_assets.item_id` the moment an
    item resynced under a new owner, which took down every page that
    calls get_or_refresh_character_data() (crashing mid-transaction also
    leaked an open connection holding the write lock, which is what then
    turned into a follow-on "database is locked" on the next request --
    see get_connection()'s callers; the real fix is this upsert, not
    retrying around the lock). ON CONFLICT DO UPDATE re-parents the row to
    whichever character's sync currently reports the item, which is
    exactly correct -- the DELETE above still prunes anything this
    character no longer holds.

    Caller must have already resolved/stored item names for every type_id
    in assets first -- character_assets.type_id has a FK to
    items(type_id), same requirement as store_character_blueprints.
    """
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM character_assets WHERE character_id = ?", (character_id,))
        for a in assets:
            cur.execute("""
                INSERT INTO character_assets
                (item_id, character_id, type_id, location_id, location_flag, location_type,
                 quantity, is_blueprint_copy, is_singleton)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_id) DO UPDATE SET
                    character_id = excluded.character_id,
                    type_id = excluded.type_id,
                    location_id = excluded.location_id,
                    location_flag = excluded.location_flag,
                    location_type = excluded.location_type,
                    quantity = excluded.quantity,
                    is_blueprint_copy = excluded.is_blueprint_copy,
                    is_singleton = excluded.is_singleton
            """, (
                a["item_id"], character_id, a["type_id"], a["location_id"], a["location_flag"],
                a["location_type"], a["quantity"],
                int(a.get("is_blueprint_copy", False)), int(a.get("is_singleton", False)),
            ))
        conn.commit()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# CORPORATION-OWNED INVENTORY (the maintainer, 2026-10-02: corp hangars)
#
# Both authenticated corp endpoints below need esi-assets.
# read_corporation_assets.v1 / esi-corporations.read_blueprints.v1 AND the
# calling character holding the **Director** role. Scope without role is a
# permanent 403 -- see auth.SCOPES' comment. Callers are expected to treat
# a RequestException here as "no corp data visible" and carry on, exactly
# like the per-scope best-effort blocks in app_routes/character_data.py.
# ---------------------------------------------------------------------------


def fetch_character_corporation_id(character_id):
    """
    Which corp a character is in, via the PUBLIC GET /characters/{id}/
    endpoint -- no token, no scope, no role. That matters: it means every
    synced character gets a corporation_id even if its token predates the
    corp scopes or its owner isn't a Director, so the per-character corp
    scoping in report/get_buildable_now is always correct even when the
    corp's CONTENTS aren't visible.

    Returns the corporation_id as an int, or None if ESI's response
    somehow lacks one (treated downstream as "no corp stock" rather than
    an error -- a missing corp is a quiet no-op, not a crash).
    """
    url = f"{BASE_URL}/characters/{character_id}/"
    resp = _get(url, timeout=ESI_REQUEST_TIMEOUT, headers=app_identity.request_headers())
    resp.raise_for_status()
    return resp.json().get("corporation_id")


def fetch_corporation_info(corporation_id):
    """
    Public GET /corporations/{id}/ -- name and ticker, for putting a
    readable label on corp-owned rows in the UI. Unauthenticated, same as
    fetch_character_corporation_id above.
    """
    url = f"{BASE_URL}/corporations/{corporation_id}/"
    resp = _get(url, timeout=ESI_REQUEST_TIMEOUT, headers=app_identity.request_headers())
    resp.raise_for_status()
    return resp.json()


def store_character_corporation(character_id, corporation_id):
    """
    Writes characters.corporation_id. Separate from store_corporation
    below because the two come from different endpoints and either can
    fail on its own: knowing WHICH corp a character is in is what scopes
    corp stock correctly, and that stays useful even if the corp's own
    name lookup failed.

    A None corporation_id is written through as NULL rather than skipped
    -- if a character genuinely left their corp, the old value must not
    linger, or they'd keep seeing a corp hangar they no longer have.
    """
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE characters SET corporation_id = ? WHERE character_id = ?",
            (corporation_id, character_id),
        )
        conn.commit()
    finally:
        conn.close()


def store_corporation(corporation_id, info):
    """
    Upserts one row into corporations (see Schema.sql) -- a name cache,
    nothing more. Must run BEFORE store_corporation_assets/
    store_corporation_blueprints for a corp that isn't already known:
    both of those have an FK on corporations(corporation_id) and SQLite
    enforces it here (get_connection turns foreign keys on).

    Falls back to a numeric placeholder name rather than failing, same
    spirit as market_universe's station-name fallback -- a corp whose
    public info call failed should still be able to hold assets.
    """
    name = (info or {}).get("name") or f"Corporation #{corporation_id}"
    conn = get_connection()
    try:
        conn.execute("""
            INSERT INTO corporations (corporation_id, name, ticker, fetched_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(corporation_id) DO UPDATE SET
                name = excluded.name,
                ticker = excluded.ticker,
                fetched_at = excluded.fetched_at
        """, (corporation_id, name, (info or {}).get("ticker"), time.time()))
        conn.commit()
    finally:
        conn.close()


def _mark_corporation_sync_success(cur, corporation_id, timestamp_column):
    """
    Records that one corp endpoint just returned real data: stamps its
    timestamp and clears the consecutive-failure counter.

    Runs inside the caller's transaction, right next to the DELETE that
    replaces the snapshot, so the timestamp can never claim a freshness the
    rows don't have -- if the store rolls back, so does this.

    timestamp_column is interpolated rather than bound because SQLite can't
    parameterise an identifier; it's a module-local literal from the two
    call sites below, never anything user-supplied.
    """
    assert timestamp_column in ("assets_fetched_at", "blueprints_fetched_at",
                               "jobs_fetched_at"), timestamp_column
    cur.execute(
        f"UPDATE corporations SET {timestamp_column} = ?, sync_failures = 0 WHERE corporation_id = ?",
        (time.time(), corporation_id),
    )


def record_corporation_sync_failure(corporation_id):
    """
    Increments one corporation's consecutive-failure count.

    Called by the sync when an AUTHENTICATED corp call fails -- the public
    name lookup is deliberately not counted, since it says nothing about
    whether the caller has the Director role the content endpoints need.

    Once this passes db.CORP_SYNC_FAILURE_LIMIT, report._corp_ids_in_scope
    stops counting that corp's stored stock as material on hand. The rows
    stay on disk: one successful sync clears the counter and they're live
    again, which is the right behaviour for a role that was temporarily
    removed or an ESI outage that eventually ends.

    Its own connection and its own commit, because the caller has just had
    something fail and may not hold a usable transaction.
    """
    conn = get_connection()
    try:
        conn.execute("""
            UPDATE corporations
            SET sync_failures = COALESCE(sync_failures, 0) + 1
            WHERE corporation_id = ?
        """, (corporation_id,))
        conn.commit()
    finally:
        conn.close()


def fetch_corporation_assets(corporation_id, token):
    """
    Needs esi-assets.read_corporation_assets.v1 + Director. Same
    page-based pagination and same response shape as
    fetch_character_assets, so fetch_all_pages is again the right tool.
    """
    url = f"{BASE_URL}/corporations/{corporation_id}/assets/"
    return fetch_all_pages(url, token)


def store_corporation_assets(corporation_id, assets):
    """
    Full current-state snapshot for ONE corporation, same
    DELETE-then-upsert shape and the same reasoning as
    store_character_assets above (an asset's location can change with no
    change to item_id, so a partial update would leave stale fields).

    The DELETE is scoped to corporation_id for the same reason that one is
    scoped to character_id: the maintainer's alts can sit in different corps, and an
    unscoped DELETE would have each corp's sync wipe the others'.

    The upsert matters here too, and for a sharper reason than on the
    character side: item_id is CCP's own globally-unique item-ID space, so
    moving a stack from a personal hangar into the corp hangar carries its
    item_id across. That row can still exist in character_assets under its
    old owner until that character's own sync prunes it -- which is
    precisely the double-count window that
    report._get_untracked_asset_qty_by_type guards against at read time.
    The two tables being separate means neither store function can see,
    let alone fix, the other's stale row; the read-time guard is the only
    honest place to resolve it.

    Caller must have already resolved/stored item names for every type_id
    (FK to items) and the corporation row itself (FK to corporations).
    """
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM corporation_assets WHERE corporation_id = ?", (corporation_id,))
        _mark_corporation_sync_success(cur, corporation_id, "assets_fetched_at")
        for a in assets:
            cur.execute("""
                INSERT INTO corporation_assets
                (item_id, corporation_id, type_id, location_id, location_flag,
                 location_type, quantity, is_blueprint_copy, is_singleton)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_id) DO UPDATE SET
                    corporation_id = excluded.corporation_id,
                    type_id = excluded.type_id,
                    location_id = excluded.location_id,
                    location_flag = excluded.location_flag,
                    location_type = excluded.location_type,
                    quantity = excluded.quantity,
                    is_blueprint_copy = excluded.is_blueprint_copy,
                    is_singleton = excluded.is_singleton
            """, (
                a["item_id"], corporation_id, a["type_id"], a["location_id"],
                a["location_flag"], a["location_type"], a["quantity"],
                int(a.get("is_blueprint_copy", False)), int(a.get("is_singleton", False)),
            ))
        conn.commit()
    finally:
        conn.close()


def fetch_corporation_blueprints(corporation_id, token):
    """
    Needs esi-corporations.read_blueprints.v1 + Director. Paginated and
    shaped exactly like fetch_character_blueprints, plus a location_flag
    the character endpoint's rows don't carry.
    """
    url = f"{BASE_URL}/corporations/{corporation_id}/blueprints/"
    return fetch_all_pages(url, token)


def store_corporation_blueprints(corporation_id, blueprints_data):
    """
    Same DELETE-scoped-then-upsert pattern as store_corporation_assets
    above, and for the same two reasons (per-corp scoping, and item_ids
    that migrate between owners).

    Caller must have already resolved/stored item names for every type_id
    AND station names for every location_id, plus the corporation row --
    three FKs, all enforced.
    """
    conn = get_connection()
    try:
        cur = conn.cursor()
        cur.execute("DELETE FROM corporation_blueprints WHERE corporation_id = ?", (corporation_id,))
        _mark_corporation_sync_success(cur, corporation_id, "blueprints_fetched_at")
        for b in blueprints_data:
            cur.execute("""
                INSERT INTO corporation_blueprints
                (item_id, corporation_id, type_id, location_id, location_flag,
                 quantity, material_efficiency, time_efficiency, runs)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_id) DO UPDATE SET
                    corporation_id = excluded.corporation_id,
                    type_id = excluded.type_id,
                    location_id = excluded.location_id,
                    location_flag = excluded.location_flag,
                    quantity = excluded.quantity,
                    material_efficiency = excluded.material_efficiency,
                    time_efficiency = excluded.time_efficiency,
                    runs = excluded.runs
            """, (
                b["item_id"], corporation_id, b["type_id"], b["location_id"],
                b.get("location_flag"), b["quantity"],
                b.get("material_efficiency", 0), b.get("time_efficiency", 0),
                b.get("runs"),
            ))
        conn.commit()
    finally:
        conn.close()


def fetch_corporation_industry_jobs(corporation_id, token, include_completed=False):
    """
    Needs esi-industry.read_corporation_jobs.v1 AND the **Factory Manager**
    role -- NOT the Director role the corp asset/blueprint endpoints want.
    Paginated like the character equivalent.

    include_completed mirrors fetch_character_industry_jobs: without it ESI
    returns only jobs still in flight, and a delivered job's real outcome
    (and its actual cost) would never be captured -- which is the whole
    point here, since manufactured_lots needs delivered jobs to write a
    cost basis.
    """
    url = f"{BASE_URL}/corporations/{corporation_id}/industry/jobs/"
    params = {"include_completed": "true"} if include_completed else None
    return fetch_all_pages(url, token, extra_params=params)


def store_corporation_industry_jobs(corporation_id, jobs_data):
    """
    Same stale-prune-then-upsert shape as store_character_industry_jobs,
    scoped to one corporation.

    job_id is CCP's globally-unique job-ID space, so it stays the primary
    key and the ON CONFLICT target is unchanged -- which also means a job
    that somehow appeared under both a character and a corporation can
    never produce two rows in the same table, and consumers de-duplicate
    across the two tables on the same key.
    """
    conn = get_connection()
    try:
        cur = conn.cursor()
        current_ids = {j["job_id"] for j in jobs_data}
        cur.execute(
            "SELECT job_id FROM corporation_industry_jobs WHERE corporation_id = ?",
            (corporation_id,),
        )
        for stale_id in {row[0] for row in cur.fetchall()} - current_ids:
            cur.execute(
                "DELETE FROM corporation_industry_jobs WHERE corporation_id = ? AND job_id = ?",
                (corporation_id, stale_id),
            )

        for j in jobs_data:
            cur.execute("""
                INSERT INTO corporation_industry_jobs
                (job_id, corporation_id, installer_id, activity_id, blueprint_type_id, blueprint_id,
                 product_type_id, runs, status, start_date, end_date, facility_id, cost,
                 completed_date)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    corporation_id = excluded.corporation_id,
                    installer_id = excluded.installer_id,
                    activity_id = excluded.activity_id,
                    blueprint_type_id = excluded.blueprint_type_id,
                    blueprint_id = excluded.blueprint_id,
                    product_type_id = excluded.product_type_id,
                    runs = excluded.runs,
                    status = excluded.status,
                    start_date = excluded.start_date,
                    end_date = excluded.end_date,
                    facility_id = excluded.facility_id,
                    cost = excluded.cost,
                    completed_date = excluded.completed_date
            """, (
                j["job_id"], corporation_id, j.get("installer_id"), j["activity_id"],
                j["blueprint_type_id"], j.get("blueprint_id"), j.get("product_type_id"),
                j["runs"], j["status"], j["start_date"], j["end_date"],
                j.get("facility_id"), j.get("cost"), j.get("completed_date"),
            ))
        # Stamp the jobs endpoint's freshness inside the same transaction
        # as the rows it just wrote, exactly as the asset and blueprint
        # stores do -- a timestamp committed separately could outlive a
        # rolled-back write and claim a freshness the data doesn't have.
        _mark_corporation_sync_success(cur, corporation_id, "jobs_fetched_at")
        conn.commit()
    finally:
        conn.close()


def fetch_industry_cost_indices():
    """
    Public, no auth needed -- per-solar-system cost index per activity.
    Used to estimate job install cost; does NOT need any new scope.
    """
    url = f"{BASE_URL}/industry/systems/"
    resp = _get(url, timeout=ESI_REQUEST_TIMEOUT, headers=app_identity.request_headers())
    resp.raise_for_status()
    return resp.json()


def fetch_market_prices():
    """
    Public, no auth needed -- adjusted_price/average_price for every
    tradeable type_id in the game, one bulk call (not paginated). Used by
    industry_calculator.py for EIV (Estimated Item Value): CCP's own job
    install-cost formula sums base material quantity * adjusted_price,
    NOT the live market price -- adjusted_price is deliberately a slower,
    CCP-smoothed number so job cost estimates don't swing with every
    market move. Confirmed against CCP's IndustryFormulas.pdf
    (eve-industry.org) while building that feature.
    """
    url = f"{BASE_URL}/markets/prices/"
    resp = _get(url, timeout=20, headers=app_identity.request_headers())
    resp.raise_for_status()
    return resp.json()


def fetch_loyalty_store_offers(corporation_id):
    """
    One NPC corporation's loyalty-point store offers.

    PUBLIC -- no token, no scope, no re-login. Each offer carries
    offer_id, type_id, quantity, lp_cost, isk_cost and required_items.

    It does NOT carry how many runs a blueprint offer's copy grants, nor
    its ME. That isn't an oversight here: CCP doesn't publish it, and
    the most complete third-party source doesn't have it either. See
    lp_store.evaluate_offers for how an offer without a recorded run
    count is handled -- listed as unrankable, never assumed to be one
    run.

    There is no companion endpoint listing WHICH corporations have a
    store; this one needs an id already in hand. lp_store.sync_corporations
    fills that gap from elsewhere.
    """
    url = f"{BASE_URL}/loyalty/stores/{corporation_id}/offers/"
    resp = _get(url, timeout=ESI_REQUEST_TIMEOUT, headers=app_identity.request_headers())
    resp.raise_for_status()
    return resp.json()


# ESI's error budget: 100 errors per rolling 60-second window per
# source. Exceed it and every endpoint returns HTTP 420 until the window
# resets -- not just the one that misbehaved, which is why this matters
# to the whole app and not only to whatever was looping.
#
# Every response carries the state, including successful ones, so this
# is read rather than guessed. A 404 counts: a bulk job that asks about
# things that have been deleted is spending the budget even though
# nothing is wrong with the code.
_ERROR_BUDGET = {"remain": None, "reset_in": None, "observed_at": None}

ERROR_BUDGET_FLOOR = 25


def note_error_budget(resp):
    """Record X-ESI-Error-Limit-* from any ESI response."""
    try:
        remain = resp.headers.get("X-ESI-Error-Limit-Remain")
        reset_in = resp.headers.get("X-ESI-Error-Limit-Reset")
        if remain is not None:
            _ERROR_BUDGET["remain"] = int(remain)
        if reset_in is not None:
            _ERROR_BUDGET["reset_in"] = int(reset_in)
        _ERROR_BUDGET["observed_at"] = time.time()
    except (TypeError, ValueError):
        # A malformed header is not worth failing a working request over.
        pass


def error_budget():
    """
    {remain, seconds_until_reset, low} -- or remain None if never seen.

    seconds_until_reset decays with real time rather than reporting the
    figure from whenever the header was read, which would stay stale for
    a whole window and make any wait computed from it far too long.
    """
    remain = _ERROR_BUDGET["remain"]
    reset_in = _ERROR_BUDGET["reset_in"]
    observed = _ERROR_BUDGET["observed_at"]
    seconds = None
    if reset_in is not None and observed is not None:
        seconds = max(0.0, reset_in - (time.time() - observed))
    return {"remain": remain, "seconds_until_reset": seconds,
            "low": remain is not None and remain <= ERROR_BUDGET_FLOOR}


def fetch_all_pages_public(url, params=None):
    """
    fetch_all_pages for an endpoint that takes NO token.

    Separate from fetch_all_pages rather than making its token optional,
    because that function builds an Authorization header unconditionally
    and every one of its callers has a token. A public endpoint sent an
    Authorization header it didn't ask for still works, but it would make
    these calls count against the character's error budget for no reason.
    """
    page = 1
    results = []
    while True:
        query = {"page": page}
        if params:
            query.update(params)
        resp = _get(url, params=query, timeout=ESI_REQUEST_TIMEOUT, headers=app_identity.request_headers())
        # BEFORE raise_for_status, so an error response's budget headers
        # are recorded too. Those are the ones that matter: a stream of
        # 404s is exactly how the budget gets spent, and reading the
        # headers only on success would leave the app blind to it.
        note_error_budget(resp)
        resp.raise_for_status()
        results.extend(resp.json())
        total_pages = int(resp.headers.get("X-Pages", 1))
        if page >= total_pages:
            break
        page += 1
    return results


def resolve_universe_ids(names):
    """
    Names -> ids, via ESI's /universe/ids/. PUBLIC, no token.

    Returns the whole response, which buckets matches by kind
    (`systems`, `stations`, `regions`, ...). The buckets matter: a name
    can match more than one kind, and a caller that wants a station id
    must not accept a system that happens to share the name.

    Exists so that adding a trade hub does not mean typing three ids in
    from memory. A wrong STATION id in particular does not fail loudly
    -- industry_calculator.pricing._sell_orders_at_hub_station falls
    open and prices against the whole region instead -- so these are
    numbers worth having the game tell us.
    """
    url = f"{BASE_URL}/universe/ids/"
    resp = requests.post(url, json=list(names), timeout=ESI_REQUEST_TIMEOUT, headers=app_identity.request_headers())
    note_error_budget(resp)
    resp.raise_for_status()
    return resp.json()


def fetch_universe_system(system_id):
    """One solar system: name, constellation, security, its stations. PUBLIC."""
    resp = _get(f"{BASE_URL}/universe/systems/{system_id}/",
                        timeout=ESI_REQUEST_TIMEOUT, headers=app_identity.request_headers())
    note_error_budget(resp)
    resp.raise_for_status()
    return resp.json()


def fetch_universe_constellation(constellation_id):
    """One constellation, which is the only thing that names its REGION. PUBLIC."""
    resp = _get(f"{BASE_URL}/universe/constellations/{constellation_id}/",
                        timeout=ESI_REQUEST_TIMEOUT, headers=app_identity.request_headers())
    note_error_budget(resp)
    resp.raise_for_status()
    return resp.json()


def fetch_universe_station(station_id):
    """One NPC station: name, system, owner. PUBLIC."""
    resp = _get(f"{BASE_URL}/universe/stations/{station_id}/",
                        timeout=ESI_REQUEST_TIMEOUT, headers=app_identity.request_headers())
    note_error_budget(resp)
    resp.raise_for_status()
    return resp.json()


def fetch_public_contracts(region_id):
    """
    Every public contract in one region.

    PUBLIC -- no token, no scope. Each row carries contract_id, type,
    price, volume, date_issued, date_expired, start_location_id and the
    issuer, but NOT its contents: items need a call per contract.

    This is the whole region, tens of thousands of contracts in a trade
    hub, so callers filter this list down BEFORE spending a call per
    contract on items. public_contracts.sync_region does that filtering
    and documents the basis for it.
    """
    url = f"{BASE_URL}/contracts/public/{region_id}/"
    return fetch_all_pages_public(url)


def fetch_public_contract_items(contract_id):
    """
    One public contract's contents.

    PUBLIC, and richer than the character-contract items endpoint: this
    one publishes is_blueprint_copy, runs, material_efficiency and
    time_efficiency, which /characters/{id}/contracts/{id}/items/ does
    not. That is the whole reason this path exists -- a blueprint copy's
    run count is not available anywhere else in ESI.

    Raises requests.HTTPError with a 404 when the contract has finished
    or expired since the region list was read. That is an ordinary race,
    not an error worth retrying, and the caller records it so the
    contract is not asked about again.
    """
    url = f"{BASE_URL}/contracts/public/items/{contract_id}/"
    return fetch_all_pages_public(url)


# MARKET HISTORY HAS ITS OWN, MUCH TIGHTER LIMIT: 100 requests a minute per
# IP address, whatever the region (developers.eveonline.com, ESI rate
# limiting, "Monolith Rate Limits"). Past it ESI answers 429 with none of
# the usual headers.
#
# Until 2026-12-22 nothing here knew that. A Station Trading scan asks about
# 200 items as fast as it can, so on a cold cache the second hundred were
# refused, and a refusal was read as "this item doesn't sell".
HISTORY_REQUESTS_PER_MINUTE = 90
_HISTORY_LOCK = threading.Lock()
_HISTORY_SENT = collections.deque()         # when each recent one went out
_HISTORY_PAUSED_UNTIL = [0.0]

# How long a caller will stand in line for its turn. A page is being waited
# for by a person; a scan has a progress message and says so (see
# willing_to_wait).
HISTORY_PATIENCE_SECONDS = 15
_PATIENCE = threading.local()


@contextlib.contextmanager
def willing_to_wait(seconds=900):
    """For work in the background: queue for market history, however long it takes."""
    before = getattr(_PATIENCE, "seconds", None)
    _PATIENCE.seconds = seconds
    try:
        yield
    finally:
        _PATIENCE.seconds = before


def _wait_for_history_turn():
    patience = getattr(_PATIENCE, "seconds", None)
    give_up_at = time.monotonic() + (HISTORY_PATIENCE_SECONDS if patience is None else patience)
    while True:
        with _HISTORY_LOCK:
            now = time.monotonic()
            while _HISTORY_SENT and now - _HISTORY_SENT[0] >= 60:
                _HISTORY_SENT.popleft()
            wait = _HISTORY_PAUSED_UNTIL[0] - now
            if len(_HISTORY_SENT) >= HISTORY_REQUESTS_PER_MINUTE:
                wait = max(wait, 60 - (now - _HISTORY_SENT[0]))
            if wait <= 0:
                _HISTORY_SENT.append(now)
                return
        if now + wait > give_up_at:
            raise EsiRateLimited(
                f"ESI allows 100 market-history lookups a minute and they are used up; "
                f"the next one is in {wait:.0f}s")
        time.sleep(wait)


def fetch_market_history(region_id, type_id, timeout=15):
    """
    Public, no auth needed. Daily aggregated trade history for one item in
    one region, up to ~13 months, oldest first -- each entry has date,
    average/highest/lowest price, order_count (how many orders changed
    that day -- closer to "how often does this actually trade" than
    volume, which is skewed by unit price/size), and volume (units).

    Returns [] if ESI has no history at all for this type_id in this
    region (a 404) rather than raising -- "never traded here" is real
    liquidity information, not a failure. Used by
    station_trading._get_liquidity_stats for the margin-trade liquidity
    filter.
    """
    url = f"{BASE_URL}/markets/{region_id}/history/"
    _wait_for_history_turn()
    resp = _get(url, params={"type_id": type_id}, timeout=timeout, headers=app_identity.request_headers())
    if resp.status_code == 404:
        return []
    if resp.status_code == 429:
        # Something else on this connection is using it up too. A minute is
        # what the limit is measured over.
        with _HISTORY_LOCK:
            _HISTORY_PAUSED_UNTIL[0] = time.monotonic() + 60
        _REFUSED_UNTIL.pop(url, None)       # every region, so counted above
    resp.raise_for_status()
    return resp.json()


if __name__ == "__main__":
    # Standalone debug entry point -- always does a fresh interactive
    # login rather than trying to reuse/guess a saved character_id, since
    # there could now be several saved characters and this script has no
    # way to know which one you want (the maintainer, 2026-08-29 -- multi-character
    # support). See auth.login_via_browser.
    from auth import login_via_browser
    char_id, token = login_via_browser()
    print(f"Character ID: {char_id}")

    transactions = fetch_wallet_transactions(char_id, token)
    print(f"Got {len(transactions)} transactions")

    unique_type_ids = {t["type_id"] for t in transactions}
    print(f"Fetching names for {len(unique_type_ids)} unique items...")
    names_data = fetch_item_names(unique_type_ids)
    store_items(names_data)

    store_transactions(transactions)

    journal = fetch_wallet_journal(char_id, token)
    print(f"Got {len(journal)} journal entries")
    store_journal_entries(journal)

    print("Done storing data.")