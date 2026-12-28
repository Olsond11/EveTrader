import os
os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"

import base64
import hashlib
import json
import secrets
import shutil
import sys
import threading
import time
import webbrowser
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler
from dotenv import load_dotenv
from requests_oauthlib import OAuth2Session
import requests

import app_identity
import db

load_dotenv()

# --- ESI application (client) ID --------------------------------------------
# The maintainer, 2026-09-16 -- PACKAGING_PLAN.md item 9. This used to be a bare
# os.getenv("ESI_CLIENT_ID"), which is fine in a dev checkout with a .env
# sitting next to the code and completely broken in a packaged build: .env
# is gitignored, isn't something PyInstaller would carry, and load_dotenv()
# searches the CURRENT WORKING DIRECTORY -- which, for an app launched from
# a Start Menu shortcut, is wherever Windows felt like starting it, not the
# install directory. The result was CLIENT_ID = None with no error anywhere
# until the user clicked "add character" and got a malformed SSO URL.
#
# Item 1's PKCE migration is what makes the fix simple. With no client
# secret anywhere in the flow, the client ID is just a public identifier for
# the registered application -- exactly what EVE's native/PKCE flow expects
# a distributed desktop app to ship (docs.esi.evetech.net/docs/sso/
# native_sso_flow.html) -- so it can safely be baked in.
#
# Resolution order, first non-empty wins:
#   0. The ID stored in app_settings by the Settings page (2026-12-11) --
#      see CLIENT_ID_SETTING_KEY below for why it outranks the rest. This
#      one is read PER CALL rather than at import, because the database may
#      not exist yet when this module is imported on a first launch, and
#      because a value cached at import could never reflect a later edit.
#      Everything from 1 down is resolved once, into CLIENT_ID.
#   1. ESI_CLIENT_ID in the environment, including whatever load_dotenv()
#      just lifted out of a .env. Keeps the maintainer's own checkout behaving exactly
#      as it did before this change, and lets anyone point an installed
#      build at their own registered application without touching code.
#   2. esi_client_id.txt next to this file -- so a build can ship, or a user
#      can drop in, a different application ID without a rebuild. Same
#      category of read-only bundled resource as db.SCHEMA_PATH, and safe to
#      read out of PyInstaller's per-launch extraction dir for the same
#      reason: nothing ever writes to it.
#   3. DEFAULT_CLIENT_ID below -- what an ordinary packaged build uses.
#
# Deliberately NOT resolved under db.DATA_DIR like the caches and database:
# this is configuration that ships WITH the app, not per-user state the app
# writes. Nothing here is ever written by the app at all.

# The application ID a packaged build falls back to. FILLED IN 2026-12-11,
# deliberately -- the maintainer: "I don't want users to have to do all of that. They
# should just be able to install and log into their characters and allow
# the app permissions."
#
# WHY THIS IS SAFE TO PUBLISH. EVE's SSO documentation states the Client ID
# "is public and can be shared, but the secret must be kept private", and
# this app uses the PKCE flow, which has no secret at all -- that migration
# (item 1 above) is what makes shipping an ID a normal thing to do rather
# than a leak. It is an identifier, not a credential: it says which
# registered application is asking, and every user still authorises their
# own characters through EVE's own login.
#
# WHAT IT COMMITS US TO, which is the part worth remembering:
#
#  * Every install's ESI traffic is attributed to THIS registration. The
#    licence lets CCP "immediately and without notice disable the
#    Application's access", and if that ever happens it happens to every
#    install at once. The Settings override (CLIENT_ID_SETTING_KEY above)
#    is the escape hatch: a user can paste their own ID without a rebuild.
#  * The registration's callback URL must stay exactly REDIRECT_URI, and
#    every scope in SCOPES must stay enabled on it. Removing a scope there
#    breaks login for everyone with "invalid_scope", which fails silently
#    -- EVE never redirects back, so the app just waits.
#  * The contact in app_identity is how CCP would reach whoever is running
#    that traffic. Under a shared ID it is the only way.
#
# Not a secret, but not meaningless either: changing it changes who is
# answerable for every user's API calls.
DEFAULT_CLIENT_ID = "c12d8ee6e8d9472e9ac99389ba85149e"

CLIENT_ID_FILENAME = "esi_client_id.txt"

# Kept as a module constant because the error messages below print its
# name, and because a dev checkout only ever has this one location. The
# packaged case needs more than one -- see _client_id_file_candidates.
CLIENT_ID_FILE = Path(__file__).parent / CLIENT_ID_FILENAME


def _client_id_file_candidates():
    """
    Every place esi_client_id.txt may legitimately live, best first.

    WHY THIS IS A LIST (2026-12-11). In a PyInstaller onefile build,
    `Path(__file__).parent` is NOT the folder holding the .exe -- it is
    sys._MEIPASS, the per-launch temporary directory the archive unpacks
    into and deletes on exit. So the single obvious path reads a location
    the user cannot see, cannot write to, and that ceases to exist when
    the app closes, while a file they dropped beside the installed .exe
    is never looked at.

    That made this source quietly dead in exactly the situation it was
    added for. Worse than dead: require_client_id's error message tells
    people to create that file, so a packaged user could follow the
    instruction exactly, see nothing happen, and have no way to find out
    why. A fix that only works in a dev checkout is not a fix, and an
    instruction that only works in a dev checkout is a trap.

    Next to the executable comes FIRST where the two differ: that is the
    copy a human can edit, and the bundled one (if a build ever ships
    one) is a read-only default it should be able to override.
    """
    candidates = []
    if getattr(sys, "frozen", False):
        # sys.executable is the .exe itself in a frozen build, rather
        # than the Python interpreter, so its parent is the install
        # directory. Guarded by sys.frozen because in a dev checkout
        # sys.executable is python.exe, whose folder has nothing to do
        # with this app.
        try:
            candidates.append(Path(sys.executable).resolve().parent / CLIENT_ID_FILENAME)
        except OSError:
            pass
    candidates.append(CLIENT_ID_FILE)
    return candidates


def _read_client_id_file():
    """
    The contents of esi_client_id.txt, stripped, or "" if no candidate
    location has a readable one.

    Deliberately swallows OSError rather than raising: a missing file is
    the normal case (it's optional), and an unreadable one should fall
    through to DEFAULT_CLIENT_ID instead of taking down module import --
    importing auth.py must never fail, since most of this app's routes
    don't touch SSO at all and the whole test suite imports it.
    """
    for path in _client_id_file_candidates():
        try:
            value = path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if value:
            return value
    return ""


# Settings key for an application ID typed into the app's own Settings
# page (the maintainer, 2026-12-11). This is the FOURTH source, and it sits above
# the three documented above.
#
# WHY IT EXISTS. The three sources above all require either a file beside
# the executable or a rebuild, which is fine for a dev checkout and no use
# at all to someone who has just installed a packaged build. EVE's SSO
# docs say the Client ID "is public and can be shared", and the PKCE flow
# this app uses has no secret, so shipping a default is legitimate -- but
# the registration behind that default belongs to whoever built the
# binary, and CCP can disable an application's access without notice. A
# user who needs their own registration, or who is working around a
# disabled default, must be able to say so without a rebuild.
#
# WHY IT RANKS ABOVE THE ENVIRONMENT. Somebody typing an ID into this
# app's own settings screen is the most recent and most explicit
# statement of intent available, and it is the only one of the four a
# non-technical user can make. The cost is that it silently shadows a
# .env in a dev checkout, which is why effective_client_id_source() below
# exists and why the Settings page prints which source actually won --
# "I changed it and nothing happened" is a puzzle worth designing out.
CLIENT_ID_SETTING_KEY = "esi_client_id"


def _stored_client_id():
    """
    The application ID from app settings, or "" if unset or unreadable.

    Catches every exception rather than just OSError, for the same reason
    _read_client_id_file catches OSError: importing auth.py, and resolving
    an ID during a login, must not be the thing that fails because the
    database is locked, missing or mid-migration. A database problem
    should fall through to the env/file/default chain and, at worst,
    produce require_client_id's explicit message -- not a stack trace on
    the login button.
    """
    try:
        import db
        return (db.get_setting(CLIENT_ID_SETTING_KEY) or "").strip()
    except Exception:
        return ""


def _resolve_client_id():
    """First non-empty of the three code/environment sources documented above.

    Deliberately does NOT consult the stored setting: this runs at import
    time, when the database may not exist yet (a first launch creates it),
    and a value cached at import could not reflect a later edit anyway.
    The stored setting is read per call, in effective_client_id() below.
    """
    return (
        (os.getenv("ESI_CLIENT_ID") or "").strip()
        or _read_client_id_file()
        or DEFAULT_CLIENT_ID.strip()
    )


CLIENT_ID = _resolve_client_id()


def effective_client_id_source():
    """
    (client_id, source) -- the ID that would actually be used, and which
    of the four places it came from, as a short human-readable phrase.

    Exists so the Settings page can state the answer rather than leaving
    the user to infer it. The source matters whenever more than one is
    populated, which is the normal case on a dev machine (a .env AND
    whatever is typed in) and exactly when a wrong ID is most confusing.

    source is "nothing" when every source is empty -- the state a packaged
    build ships in until someone fills one of them in.
    """
    stored = _stored_client_id()
    if stored:
        return stored, "this settings page"
    env = (os.getenv("ESI_CLIENT_ID") or "").strip()
    if env:
        return env, "the ESI_CLIENT_ID environment variable (or a .env file)"
    from_file = _read_client_id_file()
    if from_file:
        return from_file, f"{CLIENT_ID_FILE.name} next to the app"
    baked = DEFAULT_CLIENT_ID.strip()
    if baked:
        return baked, "the built-in default"
    return "", "nothing"


def effective_client_id():
    """
    The application ID to use, stored setting first.

    Falls back to the module-level CLIENT_ID rather than re-deriving the
    env/file/default chain, so monkeypatching auth.CLIENT_ID still works
    the way test_auth_pkce_migration.py relies on.
    """
    return _stored_client_id() or CLIENT_ID


def set_client_id(client_id):
    """
    Store an application ID typed on the Settings page, or clear it.

    An empty or whitespace-only value DELETES the setting rather than
    storing "", so clearing the box genuinely falls back to the
    env/file/default chain instead of pinning an empty override that would
    then read as "no ID configured" however the environment is set up.
    """
    value = (client_id or "").strip()
    import db
    if value:
        db.set_setting(CLIENT_ID_SETTING_KEY, value)
    else:
        db.delete_setting(CLIENT_ID_SETTING_KEY)


def require_client_id():
    """
    CLIENT_ID, or a RuntimeError naming every way to fix it.

    Called at the point of USE (the browser login and both token POSTs)
    rather than at import, for two reasons: importing auth.py must stay
    side-effect-free enough that routes which never touch SSO -- and the
    entire regression suite -- can import it on a machine with no
    application ID configured at all; and failing here means the message
    lands somewhere a person actually sees it. /characters/add catches
    Exception and renders "Login failed: {exc}" straight onto the
    characters page, so this text IS the user-facing error, not just
    something buried in a console.

    Resolves at call time rather than capturing anything, so tests (and
    anything else) can still monkeypatch auth.CLIENT_ID directly the way
    test_auth_pkce_migration.py does -- effective_client_id falls back to
    that module global -- and so an ID typed on the Settings page works on
    the very next login attempt rather than after a restart.
    """
    client_id = effective_client_id()
    if not client_id:
        raise RuntimeError(
            "No EVE SSO application ID is configured, so this app can't start a login. "
            "The easiest fix: open Settings and paste an application ID into "
            "\"EVE application (ESI) ID\". You can also set ESI_CLIENT_ID in a .env file "
            f"next to the app, put the ID by itself in {CLIENT_ID_FILE.name} next to the "
            "app, or set DEFAULT_CLIENT_ID in auth.py. Register a free application at "
            "https://developers.eveonline.com/ -- this app uses PKCE, so there's no client "
            f"secret to configure, only the ID; its callback URL must be exactly "
            f"{REDIRECT_URI}, and every scope this app requests has to be enabled on the "
            "registration or EVE refuses the login with \"invalid_scope\" and never "
            "redirects back."
        )
    return client_id
# The maintainer, 2026-08-29 -- PKCE migration (see PACKAGING_PLAN.md item 1): no
# longer used anywhere in this file's actual OAuth calls. EVE's SSO native/
# PKCE flow (docs.esi.evetech.net/docs/sso/native_sso_flow.html) doesn't
# send a client secret at all -- the whole point is that a desktop app can
# never keep a secret truly secret once it's sitting on someone's disk
# (or, eventually, bundled into a distributed .exe -- see PACKAGING_PLAN.md).
# Left loaded (rather than deleted outright) purely so nothing breaks if
# .env still has it set -- there's nothing to clean up on your end unless
# you want to; ESI_CLIENT_SECRET can stay in .env indefinitely and simply
# won't be read by anything.
CLIENT_SECRET = os.getenv("ESI_CLIENT_SECRET")
REDIRECT_URI = "http://localhost:8080/callback"
CALLBACK_PATH = "/callback"

# How long login_via_browser() waits for EVE's SSO to redirect back here
# before giving up (the maintainer, 2026-10-07). It used to wait forever: when SSO
# refuses the request outright -- the `invalid_scope` error the maintainer hit when
# the corporation-jobs scope wasn't enabled on the application yet -- the
# browser lands on EVE's own error page and NOTHING is ever redirected to
# this port. The old code sat in handle_request() with no timeout, so the
# app hung with no message, and because the socket was never closed, the
# next attempt failed too ("another login attempt is still running") until
# the whole app was restarted. Five minutes is generous for typing a
# password and a 2FA code, and short enough that a dead attempt clears
# itself.
LOGIN_CALLBACK_TIMEOUT = 300
AUTH_URL = "https://login.eveonline.com/v2/oauth/authorize"
TOKEN_URL = "https://login.eveonline.com/v2/oauth/token"
# Public (no scope, no auth header) -- used only to get a human-readable
# name for a character right after login, see fetch_character_name below.
CHARACTER_INFO_URL_TEMPLATE = "https://esi.evetech.net/latest/characters/{character_id}/"

# requests (and requests_oauthlib's fetch_token/refresh_token, which are
# built on it) has NO default timeout -- same reasoning as
# undercut_check.ESI_REQUEST_TIMEOUT: if EVE's SSO token endpoint accepts
# the TCP connection but is slow to respond, a call with no timeout can
# hang indefinitely instead of failing cleanly. That's a bigger deal here
# than it looks: get_token() (and therefore this timeout) is on the
# critical path of the background character-data watcher, which calls it
# every 5 minutes for as long as the app runs -- a single hung SSO call
# with no timeout would freeze that watcher thread forever, not just fail
# one refresh attempt.
OAUTH_REQUEST_TIMEOUT = 10
SCOPES = [
    "esi-wallet.read_character_wallet.v1",
    "esi-markets.read_character_orders.v1",
    # Lets the app tell the EVE client to pop open a specific window (e.g.
    # the market details window for an item) for whichever character is
    # currently logged in and online -- it can't read or change anything,
    # purely a remote "open this window" action. Needed for the "open in
    # EVE" buttons on the scanner/orders pages.
    "esi-ui.open_window.v1",
    # Same idea, but for setting an autopilot waypoint instead of opening a
    # window -- needed for the "Set Route" / "Set Waypoint" buttons.
    "esi-ui.write_waypoint.v1",
    # Skills/blueprints/industry jobs -- added together so this only needs
    # ONE re-login instead of one per feature. Read-only, same as every
    # other scope above. IMPORTANT: before this takes effect, these three
    # scopes must also be enabled on the app's own registration at
    # developers.eveonline.com (CCP's app dashboard, not this codebase) --
    # if that step hasn't been done yet, login will fail with
    # "invalid_scope" instead of granting these. After enabling them
    # there: log the affected character back in from the Characters page
    # to actually grant the new scopes to a fresh token.
    #
    # esi-skills.read_skills.v1: trained skill levels, used to compute
    # your exact current sales-tax/broker-fee rates (Accounting, Broker
    # Relations) instead of estimating them from trade history -- see
    # arbitrage_calculator.get_skill_based_fee_components.
    "esi-skills.read_skills.v1",
    # esi-characters.read_blueprints.v1 / esi-industry.read_character_jobs.v1:
    # power the Production page (industry_calculator.py) -- owned
    # blueprints and manufacturing/research/invention jobs.
    "esi-characters.read_blueprints.v1",
    "esi-industry.read_character_jobs.v1",
    # esi-assets.read_assets.v1: the character's real current inventory
    # (GET /characters/{id}/assets/) -- used to reconcile "Current
    # Holdings" against what's actually still owned, instead of just what
    # wallet transactions haven't recorded as sold (transaction-based
    # tracking can't see an item leaving inventory via an industry job,
    # ship fitting, contract, or loss). Same re-login caveat as the block
    # above.
    "esi-assets.read_assets.v1",
    # esi-universe.read_structures.v1: resolves a player-owned structure's
    # (citadel's) real name via GET /universe/structures/{id}/ -- unlike
    # NPC stations, that endpoint requires BOTH this scope AND the
    # character actually having docking access to that specific structure
    # (CCP's own authorization check on the endpoint, not something this
    # app validates itself). Without it, market_universe.
    # ensure_station_names_cached falls back to a numeric placeholder for
    # every player structure, which is what this scope fixes. Same
    # re-login caveat as the blocks above.
    "esi-universe.read_structures.v1",
    # Corp-hangar support (the maintainer, 2026-10-02: "I do want the ability to see
    # corp hangars... I will mostly pull the items all from the corp
    # hangar"). Added as a pair so this needs ONE re-login, not two, same
    # reasoning as the skills/blueprints/jobs block above.
    #
    # READ THIS BEFORE DEBUGGING A 403 ON THESE TWO. Unlike every other
    # scope in this list, having the scope is NOT sufficient. ESI gates
    # both of these endpoints on the character also holding the
    # **Director** role in the corporation -- specifically Director, not
    # Accountant and not Factory Manager (there's a long-standing open
    # request to relax the assets one to Accountant that CCP has not acted
    # on: github.com/esi/esi-issues/issues/796). A character with the
    # scope granted but without the role gets a 403 on every call,
    # forever, and no amount of re-logging-in will change that. The sync
    # treats that as "this corp has no visible stock" and moves on -- see
    # app_routes/character_data.py's _refresh_corporation_data.
    #
    # esi-assets.read_corporation_assets.v1: GET
    # /corporations/{id}/assets/ -- the corp hangar's actual contents,
    # folded into production shopping lists as stock that doesn't need
    # buying (report._get_untracked_asset_qty_by_type). Deliberately NOT
    # folded into personal Holdings/cost basis; see that docstring.
    # esi-contracts.read_character_contracts.v1: GET
    # /characters/{id}/contracts/ (the maintainer, 2026-11-06 -- he sells items and
    # hauls by contract, and neither reaches this app any other way. A
    # contract sale takes stock out of inventory with no wallet
    # transaction at all, so the revenue is invisible and the lot it came
    # from is never consumed; a courier contract's reward is a real cost
    # that nothing currently counts).
    #
    # ESI ONLY RETURNS THE LAST 30 DAYS (plus anything still
    # in_progress). There is no backfill -- a contract not captured
    # inside that window is gone for good, the same way order_change_log
    # is only useful now because it started accumulating months ago.
    # That is why the sync landed before anything was built on top of it.
    "esi-contracts.read_character_contracts.v1",
    "esi-assets.read_corporation_assets.v1",
    # esi-corporations.read_blueprints.v1: GET
    # /corporations/{id}/blueprints/ -- corp-owned BPOs/BPCs, so a
    # blueprint sitting in the corp hangar shows up on the Production page
    # alongside personally-owned ones instead of being invisible.
    "esi-corporations.read_blueprints.v1",
    # esi-industry.read_corporation_jobs.v1: GET
    # /corporations/{id}/industry/jobs/ (the maintainer, 2026-10-04).
    #
    # NOTE THE ROLE IS DIFFERENT from the two above. These need Director;
    # this one needs **Factory Manager**. A character can hold one without
    # the other, which is why the corp sync tracks each endpoint's success
    # separately instead of assuming one working call proves the rest will
    # -- see app_routes/character_data.py's _refresh_corporation_data.
    #
    # Without this, manufacturing run from a corp blueprint is invisible:
    # the character endpoint reports personal jobs only, so corp-made stock
    # reaches the market with no recorded acquisition, every sale of it
    # lands in unmatched_sales, and it is excluded from profit entirely.
    # On the maintainer's data that was 44% of a day's sell revenue.
    "esi-industry.read_corporation_jobs.v1",
]

# One token file per character (the maintainer, 2026-08-29 -- multi-character
# support, see MULTI_CHARACTER_PLAN.md), named by character_id --
# replaces the old single TOKEN_PATH below, which only ever held one
# character's token because there was only ever one character.
#
# Lives under db.DATA_DIR (2026-08-31, PACKAGING_PLAN.md item 2) rather
# than next to this code file, for the same reason db.DB_PATH moved: a
# packaged install either can't write next to its own code (Program
# Files, non-admin account) or won't still be there after the run
# (PyInstaller onefile's temp extraction dir) -- and losing every saved
# character login on every launch would be just as bad as losing the
# database.
TOKENS_DIR = db.DATA_DIR / "tokens"

# Legacy pre-multi-character path -- a single token.json at the project
# root, for whichever one character was logged in. Superseded by
# TOKENS_DIR (one file per character); ensure_legacy_character_migrated
# (called once at app startup, see app.py) moves a still-existing legacy
# file into the new per-character layout and backfills character_id onto
# every row already synced under it, then removes this file. Kept as a
# module-level constant (not deleted outright) so that migration function
# -- and, honestly, anyone reading this file later wondering where the
# old token went -- has one obvious place to look.
#
# Deliberately NOT moved to %APPDATA% alongside TOKENS_DIR above: this
# file predates TOKENS_DIR entirely, so it was only ever written by old
# code that only knew about Path(__file__).parent -- if one still exists
# anywhere on disk, that's where it is. Pointing this at the new
# %APPDATA% location instead would make ensure_legacy_character_migrated
# permanently unable to find it.
LEGACY_TOKEN_PATH = Path(__file__).parent / "token.json"

# Old, pre-2026-08-31 location -- TOKENS_DIR used to point here too. Kept
# as its own constant so migrate_legacy_tokens_directory() (below) can
# find and move forward a whole directory of real saved character tokens
# created before this change.
_LEGACY_TOKENS_DIR = Path(__file__).parent / "tokens"


def migrate_legacy_tokens_directory():
    """
    One-time move of the whole per-character tokens/ directory from its
    pre-2026-08-31 location (next to auth.py, in the project checkout) to
    TOKENS_DIR's new home under %APPDATA%\\EveTrader\\ -- the same move
    db.migrate_legacy_data_directory() does for the database, and for the
    same reason. Called once at app startup, before anything reads or
    writes a saved token.

    No-ops if TOKENS_DIR already exists (already migrated) or if there's
    no legacy directory to move (fresh install, or one old enough that it
    predates multi-character support altogether -- see LEGACY_TOKEN_PATH
    above for that case instead).
    """
    if TOKENS_DIR.exists() or not _LEGACY_TOKENS_DIR.exists():
        return
    shutil.move(str(_LEGACY_TOKENS_DIR), str(TOKENS_DIR))
    print(f"Migrated saved character tokens from {_LEGACY_TOKENS_DIR} to {TOKENS_DIR}.")

auth_code_holder = {}


class CallbackHandler(BaseHTTPRequestHandler):
    # Browsers open spare connections they may never use. This server does
    # one connection at a time and without this it would read from a silent
    # one for ever, with the real redirect waiting in line behind it.
    timeout = 5

    def do_GET(self):
        from urllib.parse import urlparse, parse_qs
        parsed = urlparse(self.path)
        # Only /callback is the login redirect. Browsers fire unrelated
        # GETs at a localhost origin the moment they open it -- /favicon.ico
        # most reliably -- and this handler used to treat any of them as
        # THE callback, writing code=None over a code that had already
        # arrived (or consuming the single request the server was waiting
        # for, so the real redirect found the port closed). Anything that
        # isn't the callback path now gets a 404 and changes nothing.
        if parsed.path != CALLBACK_PATH:
            self.send_response(404)
            self.end_headers()
            return
        query = parse_qs(parsed.query)
        auth_code_holder["code"] = query.get("code", [None])[0]
        # Captured alongside the code (the maintainer, 2026-08-29 -- PKCE migration)
        # so login_via_browser() can verify it against the state it sent
        # in the authorization request -- see that function for why.
        auth_code_holder["state"] = query.get("state", [None])[0]
        # EVE sends the person back here when they press Cancel, too.
        auth_code_holder["error"] = (query.get("error_description")
                                     or query.get("error") or [None])[0]
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(
            b"Login successful. You can close this tab and go back to EVE Trader."
            if auth_code_holder["code"] else
            b"The login was not completed. Close this tab and try again from EVE Trader.")

    def log_message(self, format, *args):
        pass


def get_character_id(token):
    """
    Extract character ID from the JWT access_token's 'sub' claim.

    Moved here from esi_client.py (the maintainer, 2026-08-29) -- this file's own
    login/migration flow needs to decode a fresh token's character_id
    immediately after fetching it (to know which per-character file to
    save it under), before any of esi_client's ESI-calling functions are
    even relevant. esi_client.py now imports this from here instead of
    keeping its own copy (`from auth import get_token, get_character_id`),
    so every existing caller (`from esi_client import get_character_id`)
    keeps working unchanged.
    """
    import jwt  # pyjwt
    decoded = jwt.decode(token["access_token"], options={"verify_signature": False})
    return int(decoded["sub"].split(":")[-1])


def _token_path(character_id):
    return TOKENS_DIR / f"{character_id}.json"


# How long save_token goes on trying to put the finished file in place.
# Windows refuses while anything else has the old one open: a virus
# scanner, a backup, the search index. They let go within a moment.
TOKEN_SAVE_ATTEMPTS = 10
TOKEN_SAVE_PAUSE_SECONDS = 0.2


def save_token(character_id, token):
    """
    Writes tokens/{character_id}.json ATOMICALLY: json.dump() to a temp
    file in the same directory, flush + fsync it to disk, then
    os.replace() it over the real path -- same reasoning as before this
    was per-character (a crash/kill mid-write should never leave a
    truncated/invalid token file, since this runs on every token refresh,
    not just login, for as long as the app runs).
    """
    TOKENS_DIR.mkdir(exist_ok=True)
    token_path = _token_path(character_id)
    # Named for this process and thread. With one shared name, two saves at
    # once wrote into the same temp file, and Windows refused whichever got
    # there second (2026-12-17 15:55:01 and 19:27:53 in the maintainer's log).
    tmp_path = token_path.with_suffix(
        f"{token_path.suffix}.{os.getpid()}-{threading.get_ident()}.tmp")
    try:
        with open(tmp_path, "w") as f:
            json.dump(token, f)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(1, TOKEN_SAVE_ATTEMPTS + 1):
            try:
                os.replace(tmp_path, token_path)
                break
            except PermissionError:
                if attempt == TOKEN_SAVE_ATTEMPTS:
                    raise
                time.sleep(TOKEN_SAVE_PAUSE_SECONDS)
    finally:
        # It holds a working login, so it is never left behind.
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


def load_token(character_id):
    token_path = _token_path(character_id)
    if not token_path.exists():
        return None
    with open(token_path, "r") as f:
        return json.load(f)


def delete_token(character_id):
    """
    Removes this character's saved token file, if any -- idempotent, a
    no-op if it's already gone. Called when a character is removed
    entirely (the maintainer, 2026-08-30, see db.remove_character/app.py's
    /characters/<id>/remove route) so a deleted character doesn't leave
    a still-valid refresh token sitting on disk indefinitely with
    nothing left in the `characters` table pointing at it -- exactly the
    kind of stray plaintext credential the 2026-08-29 security review
    flagged as worth cleaning up rather than accumulating.
    """
    _token_path(character_id).unlink(missing_ok=True)


def list_saved_character_ids():
    """
    character_ids with a saved token file on disk, regardless of what's
    in the app's own `characters` DB table -- reads TOKENS_DIR directly,
    so it stays accurate even if the DB and the token files on disk
    somehow drift apart (e.g. a token file manually deleted). Used by the
    Characters admin page as a cross-check, not the primary source of
    truth for "who's a known character" (that's the `characters` table).
    """
    if not TOKENS_DIR.exists():
        return []
    return sorted(int(p.stem) for p in TOKENS_DIR.glob("*.json") if p.stem.isdigit())


def fetch_character_name(character_id):
    """
    Character display name via ESI's public /characters/{id}/ endpoint --
    no scope or auth header needed. Used right after a fresh login (or
    the legacy-token migration) to show a human name instead of a bare
    character_id on the Characters admin page. Falls back to a
    placeholder string rather than raising if ESI is briefly unreachable
    -- a login/migration shouldn't hard-fail just because this one
    cosmetic lookup hiccuped.
    """
    try:
        resp = requests.get(
            CHARACTER_INFO_URL_TEMPLATE.format(character_id=character_id),
            timeout=OAUTH_REQUEST_TIMEOUT,
            headers=app_identity.request_headers(),
        )
        resp.raise_for_status()
        return resp.json().get("name") or f"Character {character_id}"
    except requests.exceptions.RequestException:
        return f"Character {character_id}"


def _generate_pkce_pair():
    """
    RFC 7636 PKCE pair, generated fresh for every individual login attempt
    (the maintainer, 2026-08-29 -- PKCE migration, PACKAGING_PLAN.md item 1).

    code_verifier: "32 random bytes, base64url encoded" per EVE SSO's own
    native-app docs (docs.esi.evetech.net/docs/sso/native_sso_flow.html).
    secrets.token_urlsafe(32) is exactly that in one call -- it base64url-
    encodes 32 random bytes and already strips padding, landing at 43
    characters, safely inside RFC 7636's required 43-128 range, using only
    charset it allows.

    code_challenge: the SHA-256 hash of that verifier's ASCII bytes,
    base64url-encoded with padding stripped -- sent up front in the
    authorization request. EVE's token endpoint later requires the
    ORIGINAL code_verifier (never sent anywhere until the token exchange)
    to prove that whoever is completing the token exchange is the same
    party that started the authorization request. This is what a client
    secret would otherwise be used to prove -- PKCE's whole purpose is
    providing that proof without a secret an installed app could ever
    truly keep safe on someone's disk.
    """
    code_verifier = secrets.token_urlsafe(32)
    digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
    code_challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return code_verifier, code_challenge


class LoginRefused(RuntimeError):
    """
    EVE looked at this login and said no: it has been revoked, or it is too
    old. Logging in again fixes it. Any other failure (their login server
    is down, the connection dropped) is a plain error, and logging in again
    would only fail the same way.
    """


def _post_token_request(data):
    """
    POSTs directly to EVE SSO's token endpoint with a raw
    application/x-www-form-urlencoded body -- the maintainer, 2026-08-29, PKCE
    migration. Deliberately NOT using OAuth2Session's own fetch_token()/
    refresh_token() helpers for this: those DO support PKCE (passing
    code_verifier as an extra kwarg), but exactly how varies across
    requests_oauthlib versions in a way this app has no way to verify
    against whatever happens to be installed on a given machine --
    especially relevant given the eventual goal (PACKAGING_PLAN.md) of
    this running on other people's machines, not just the maintainer's own dev
    environment. Building the POST body directly, byte-for-byte against
    EVE SSO's own documented native-app flow, makes exactly what's being
    sent (and, just as importantly, what's NOT being sent -- no client
    secret, ever) fully visible right here instead of depending on a
    library's internal handling.
    """
    resp = requests.post(
        TOKEN_URL,
        data=data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=OAUTH_REQUEST_TIMEOUT,
    )
    if not resp.ok:
        # requests' own raise_for_status() only surfaces the HTTP status
        # line (e.g. "400 Client Error: Bad Request for url: ...") and
        # discards EVE's actual JSON error body -- 2026-08-30 double-check
        # found this was a real debuggability regression versus the old
        # oauthlib-based exceptions, which typically surfaced the
        # server's own error/error_description. Pull that detail out
        # explicitly so console output stays useful for troubleshooting
        # a failed login or refresh.
        try:
            error_body = resp.json()
            error_detail = error_body.get("error_description") or error_body.get("error") or resp.text
        except ValueError:
            error_detail = resp.text
        # A gateway error comes back as a whole web page. One line of it is
        # enough for the log.
        error_detail = " ".join(str(error_detail).split())[:200]
        kind = LoginRefused if resp.status_code in (400, 401, 403) else RuntimeError
        raise kind(f"EVE SSO token endpoint returned {resp.status_code}: {error_detail}")
    token = resp.json()
    # A standard OAuth2 token response (EVE's included) gives expires_in
    # -- seconds from now -- not expires_at, an absolute timestamp. Every
    # OTHER piece of this app (get_token's own expiry check, save_token/
    # load_token round-tripping through disk) has always worked in terms
    # of expires_at -- previously computed for free by OAuth2Session
    # internally, now computed here, once, right where the response is
    # first received, so nothing downstream needs to know this changed.
    if "expires_in" in token and "expires_at" not in token:
        token["expires_at"] = time.time() + token["expires_in"]
    return token


def _exchange_code_for_token(code, code_verifier):
    return _post_token_request({
        "grant_type": "authorization_code",
        "code": code,
        "client_id": require_client_id(),
        "code_verifier": code_verifier,
    })


def _refresh_access_token(refresh_token):
    # require_client_id() rather than CLIENT_ID directly (see its docstring)
    # -- this one is on the background character-data watcher's path, where
    # posting client_id=None would come back as an opaque SSO error every 5
    # minutes forever instead of saying what's actually wrong.
    return _post_token_request({
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": require_client_id(),
    })


def login_via_browser():
    """
    Runs one full OAuth round-trip and returns (character_id, token) for
    WHICHEVER character the person logs in as -- there's no way to
    pre-select a character; EVE's own login page is where that choice is
    made, this app only finds out afterward by decoding the token. Saves
    the token to its per-character path before returning.

    Registering the character into the app's `characters` table is
    deliberately NOT this function's job -- see app.py's /characters/add
    route, which calls this and then does the registration itself. This
    keeps login_via_browser() a pure "talk to EVE's SSO" primitive that
    get_token() below can also call, without either of them needing to
    know about the `characters` table or the DB at all.

    PKCE (the maintainer, 2026-08-29, PACKAGING_PLAN.md item 1): generates a fresh
    code_verifier/code_challenge pair per attempt (see
    _generate_pkce_pair), sends the challenge in the authorization
    request, and later proves ownership of it at the token exchange --
    all with no client secret involved anywhere in this function. Also
    now validates the `state` EVE's SSO hands back against the one this
    function generated, before trusting the returned `code` at all -- the
    CSRF protection requests_oauthlib would otherwise handle internally
    via fetch_token(authorization_response=...), replicated manually here
    since this function parses the callback itself via CallbackHandler
    rather than handing EVE's raw redirect URL to the library.
    """
    # Checked before anything else happens, so a missing application ID
    # fails with a message that says what to do (see require_client_id)
    # instead of popping a browser window at a malformed SSO URL and
    # letting EVE's own error page be the first sign of trouble.
    client_id = require_client_id()

    code_verifier, code_challenge = _generate_pkce_pair()

    oauth = OAuth2Session(client_id, redirect_uri=REDIRECT_URI, scope=SCOPES)
    auth_url, expected_state = oauth.authorization_url(
        AUTH_URL,
        code_challenge=code_challenge,
        code_challenge_method="S256",
    )

    try:
        server = HTTPServer(("localhost", 8080), CallbackHandler)
    except OSError as e:
        # Most likely cause: a previous login attempt is still stuck waiting
        # on this same port (e.g. a prior attempt that failed on EVE's side
        # before it ever redirected back here, so the old server never got
        # its one request and is still bound). Fully stopping and restarting
        # the app clears that. Raising a clear message here instead of a
        # raw traceback so that's obvious without digging into this file.
        raise RuntimeError(
            f"Couldn't start the local login server on localhost:8080 ({e}). "
            "This usually means another login attempt from this app is still "
            "running and still waiting on that port -- finish or cancel it, "
            "or wait for it to time out, then retry. If it keeps happening, "
            "close EVE Trader and start it again."
        ) from e

    print("Opening browser for login...")
    # webbrowser.open() can silently fail to actually pop a visible window
    # (wrong/missing default browser association, no desktop session, etc.)
    # -- it returns a bool rather than raising, so there's no exception to
    # catch here. Always print the URL too, so a failed auto-open doesn't
    # leave you stuck: copy/paste it into a browser yourself if nothing
    # opened automatically. The server below will wait as long as it takes.
    opened = webbrowser.open(auth_url)
    if not opened:
        print("Could not auto-open a browser.")
    print(f"If a browser tab didn't open automatically, copy/paste this URL into one:\n{auth_url}")
    print(f"Waiting for login to complete (up to {LOGIN_CALLBACK_TIMEOUT // 60} minutes) -- finish logging in in the browser...")

    # Wait for the callback, but never forever, and always give the port
    # back. handle_request() returns after `timeout` seconds whether or not
    # anything arrived, and returns early for any request that did -- so
    # this loops until the real callback shows up or the deadline passes,
    # rather than letting one stray browser request end the wait.
    auth_code_holder.clear()
    server.timeout = 1
    deadline = time.monotonic() + LOGIN_CALLBACK_TIMEOUT
    try:
        while (auth_code_holder.get("code") is None
               and auth_code_holder.get("error") is None
               and time.monotonic() < deadline):
            server.handle_request()
    finally:
        # Without this the socket stayed bound after every login -- success,
        # failure or timeout alike -- and the NEXT attempt died on "address
        # already in use" until the app was fully restarted.
        server.server_close()

    code = auth_code_holder.get("code")
    returned_state = auth_code_holder.get("state")
    if not code and auth_code_holder.get("error"):
        raise RuntimeError(f"EVE didn't complete the login: {auth_code_holder['error']}")
    if not code:
        raise RuntimeError(
            f"No login came back within {LOGIN_CALLBACK_TIMEOUT // 60} minutes. "
            "If the browser showed an error from EVE rather than a login page, "
            "that error is the real problem -- an `invalid_scope` message means "
            "this app is asking for a scope your application at "
            "developers.eveonline.com doesn't have enabled yet. Fix it there, "
            "then try again (no need to restart the app)."
        )
    if returned_state != expected_state:
        # Whoever hit localhost:8080/callback didn't present the state
        # this exact login attempt generated -- could be a stale callback
        # from an earlier attempt, or (the reason this check exists at
        # all) an unrelated request that found its way to this local port
        # while it was open and waiting. Refuse to exchange the code
        # rather than risk completing a login this attempt didn't
        # actually initiate.
        raise RuntimeError(
            "OAuth state mismatch on the login callback -- not completing "
            "this login as a safety precaution. This is usually harmless "
            "(a stale callback from an earlier attempt) -- just try "
            "logging in again."
        )

    token = _exchange_code_for_token(code, code_verifier)
    character_id = get_character_id(token)
    save_token(character_id, token)
    return character_id, token


# Refresh a token this many seconds BEFORE it actually expires.
#
# A token is handed to a caller that then makes several requests with it,
# so "is it valid right now" is the wrong question -- "will it last as
# long as this sync" is the real one. With no margin at all, a token with
# five seconds left passes the check and then dies in flight.
#
# Not hypothetical. From the maintainer's log, 2026-12-12 -- the first run after the
# console was replaced by a log file, which is how this was seen at all:
#
#   06:28:11  assets sync skipped (401 ... /assets/?page=3)
#   06:28:12  contracts sync skipped (401 ... /contracts/?page=1)
#   06:33:40  Token for character_id=2112000001 expired, refreshing...
#
# `page=3` is the tell: pages 1 and 2 went out on that same token and were
# fine. The app only noticed at 06:33, five minutes after ESI did, because
# the stored expiry had not passed yet at the moment the check ran.
#
# 60s against EVE's ~20-minute access token is a 5% haircut: it costs at
# most one extra refresh per character per twenty minutes and buys a whole
# sync's worth of headroom. Paying for it in 401s instead is worse than it
# looks -- every 401 is charged against ESI's error budget, which is 100
# per 60 SECONDS shared across every endpoint, so avoidable 401s spend the
# one thing whose exhaustion stops the entire app.
TOKEN_REFRESH_MARGIN_SECONDS = 60


# One refresh at a time per character. A page, the five-minute timer and a
# scan can all find the same token due at the same moment, and did: two
# refreshes in the same second, each then trying to save over the other.
# The second one in now finds a fresh token and uses it.
_TOKEN_LOCKS = {}
_TOKEN_LOCKS_LOCK = threading.Lock()


def _token_lock(character_id):
    with _TOKEN_LOCKS_LOCK:
        return _TOKEN_LOCKS.setdefault(character_id, threading.Lock())


def _saved_or_refreshed_token(character_id):
    """
    The character's token, refreshed first if it is due. None if there
    isn't one. Raises LoginRefused if EVE will not renew it, and anything
    else if it couldn't be asked.
    """
    with _token_lock(character_id):
        token = load_token(character_id)
        if token is None:
            return None
        # The margin is what makes this answer "will it last the sync"
        # rather than "is it alive this instant" -- see
        # TOKEN_REFRESH_MARGIN_SECONDS for the 401s that paid for it.
        remaining = token.get("expires_at", 0) - time.time()
        if remaining >= TOKEN_REFRESH_MARGIN_SECONDS:
            return token
        # SAYS WHICH SIDE OF THE EXPIRY THIS IS, because the margin
        # made the old wording ("expired, refreshing") wrong up to 60
        # seconds of the time -- and wrong in the one direction that
        # matters, since a refresh happening EARLY is the entire
        # point of the margin and the old line reported it as late.
        #
        # It also makes the margin self-evidencing in the log. A
        # positive number here is proof the token was replaced before
        # ESI would have rejected it; a negative one is proof it was
        # not, which is the 2026-12-12 failure and the thing to watch
        # for if 401s ever come back. Neither needs the token file
        # cross-referenced to be read.
        if remaining > 0:
            print(f"Token for character_id={character_id} expires in "
                  f"{remaining:.0f}s, refreshing early...")
        else:
            print(f"Token for character_id={character_id} expired "
                  f"{abs(remaining):.0f}s ago, refreshing...")
        new_token = _refresh_access_token(token["refresh_token"])
        try:
            save_token(character_id, new_token)
        except OSError as exc:
            # It is a good token whether or not it could be written down.
            # Raising here threw it away and failed the whole refresh.
            print(f"Couldn't save the renewed token for character_id="
                  f"{character_id} ({exc}). Using it anyway; it will be "
                  f"renewed again next time.")
        return new_token


def get_token(character_id, allow_interactive=True):
    """
    Main entry point: returns a valid token for ONE SPECIFIC character,
    refreshing as needed. (the maintainer, 2026-08-29 -- previously this app only
    ever had one character/one token, so this took no character_id
    argument at all; every caller now names which character's token it
    wants.)

    allow_interactive=False is for callers that must NEVER pop a browser
    window or block waiting on a human to finish an OAuth login -- e.g.
    the automatic background refresh (see app.get_or_refresh_character_data),
    which can run with no user necessarily there to notice or complete a
    login prompt at that exact moment. Raises instead so the caller can
    treat it like any other failed refresh and just keep showing whatever
    data it already has.

    allow_interactive=True (explicit user actions: "Refresh Data", the
    Characters page) DOES fall through to an interactive login if this
    character's saved token is missing or its refresh fails -- but with a
    real safety check multiple characters didn't need before: EVE's login
    page has no way to pre-select which character to log in as, so the
    person completing that browser prompt could end up logging in as a
    DIFFERENT character than the one this call was trying to refresh.
    login_via_browser() always saves whatever it gets back under that
    token's own real character_id (never under the one this function was
    asked for), so a mismatch never corrupts or misfiles anything -- it
    just means THIS specific request still fails, with a clear message
    naming which character actually got logged in instead, so the person
    knows to try again and pick the right one.
    """
    # The maintainer, 2026-08-29 -- PKCE migration (PACKAGING_PLAN.md item 1): this
    # used to go through an OAuth2Session carrying client_secret. The
    # refresh is now a direct POST via _refresh_access_token, same
    # reasoning as _exchange_code_for_token above.
    try:
        token = _saved_or_refreshed_token(character_id)
    except LoginRefused as e:
        if not allow_interactive:
            raise
        # ONLY a refusal opens a login page. Until 2026-12-22 every failure
        # did, so pressing Refresh while EVE's login server was down (it
        # answered 502 on the 20th) opened a login that could not work
        # either, and held the page for five minutes waiting for it.
        print(f"Refresh failed for character_id={character_id} ({e}), falling back to full login...")
        return _login_and_require_match(character_id)
    if token is not None:
        return token
    if not allow_interactive:
        raise RuntimeError(
            f"No saved token for character_id={character_id}, and "
            "interactive login isn't allowed from this caller."
        )
    print(f"No saved token for character_id={character_id}, logging in...")
    return _login_and_require_match(character_id)


def ensure_legacy_character_migrated():
    """
    One-time upgrade path for a database/token layout that predates
    multi-character support (the maintainer, 2026-08-29) -- called once at app
    startup (see app.py), right after db.run_schema_migrations(). No-ops
    immediately if there's no legacy token.json to migrate: a fresh
    install never had one, and an install that's already been through
    this once before already had it removed at the end of a prior run --
    the file's absence IS the "already migrated" signal, so there's no
    separate flag to track or get out of sync.

    Loads the legacy token, decodes its character_id, resolves a display
    name via fetch_character_name (best-effort, one network call -- falls
    back to a placeholder rather than blocking startup on it), saves the
    token under the new per-character path, then delegates the DB-side
    backfill (registering the character as primary, backfilling
    character_id onto every pre-existing character_blueprints/
    character_industry_jobs/character_assets/character_skills row) to
    db.migrate_legacy_single_character -- see that function's docstring
    for why it's one atomic transaction.

    The legacy file is only removed AFTER the DB migration commits
    successfully, so an interruption between "token saved under the new
    path" and "DB backfill committed" just means this whole function
    re-runs -- safely and idempotently, since save_token() is a plain
    overwrite and migrate_legacy_single_character is itself idempotent --
    the next time the app starts, rather than silently losing the
    migration partway through.
    """
    if not LEGACY_TOKEN_PATH.exists():
        return

    with open(LEGACY_TOKEN_PATH, "r") as f:
        token = json.load(f)

    character_id = get_character_id(token)
    name = fetch_character_name(character_id)

    save_token(character_id, token)
    db.migrate_legacy_single_character(character_id, name)

    LEGACY_TOKEN_PATH.unlink()
    print(f"Migrated legacy token.json to the multi-character layout for '{name}' (character_id={character_id}).")


def _login_and_require_match(expected_character_id):
    """
    Runs login_via_browser() and enforces that whoever actually logged in
    is the character this call was for -- see get_token's docstring.
    """
    logged_in_character_id, token = login_via_browser()
    if logged_in_character_id != expected_character_id:
        raise RuntimeError(
            f"Expected to log in as character_id={expected_character_id}, but the "
            f"browser login was completed as a different character (character_id="
            f"{logged_in_character_id}, now saved and usable on its own). Try again "
            "and make sure to pick the right character on EVE's login page."
        )
    return token
