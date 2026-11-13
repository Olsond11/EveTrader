"""
Corp-hangar SYNC (the maintainer, 2026-10-02). The two corp endpoints are the only
ones in this app that ESI gates on an in-game ROLE as well as a scope:
GET /corporations/{id}/assets/ and /corporations/{id}/blueprints/ both
require **Director** specifically -- not Accountant, not Factory Manager
(there's a long-standing open request to relax the assets one that CCP
hasn't acted on: github.com/esi/esi-issues/issues/796).

That makes a permanent, unfixable 403 a completely ordinary state here,
unlike every other sync step. It's also the state the maintainer himself will be in
until he logs each character back in to grant the new scopes. So the
failure handling isn't defensive padding -- it's the normal path for some
users forever, and it must never take down the rest of the refresh.

Covers:
  - each corp step failing INDEPENDENTLY: a 403 on assets must not cost
    us blueprints, or vice versa;
  - the corporations name row being written even when its own public
    lookup fails, since both corp tables have an FK on it;
  - characters.corporation_id resolved from the PUBLIC character
    endpoint, so it works for a non-Director too;
  - a character LEAVING their corp clearing the old value rather than
    leaving them pointed at a hangar they can no longer reach;
  - the once-per-CORPORATION dedupe: two characters in one corp sync it
    once, not twice, while a third in its own corp still gets its own;
  - falling through a non-Director's 403 to another character in the SAME
    corp, and stopping at the first one that has the role;
  - the toggle suppressing the corp calls entirely (so a non-Director who
    has switched this off doesn't get a 403 logged on every refresh);
  - a whole corp failing without stalling the refresh for other corps.
"""
import sys, types, tempfile, time

import test_support
test_support.install_stubs()

import requests

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA = 60003760
MAIN_CORP = 98000001
ALT_CORP = 98000002

conn = db.get_connection()
for type_id, name in [(400, "Widget Parts"), (100, "Widget Blueprint")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
now = time.time()
# 1001 + 1002 share MAIN_CORP; 1003 sits in its own holding corp.
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at, corporation_id) "
             "VALUES (1001, 'the maintainer Prime', 1, 1, ?, ?)", (now, MAIN_CORP))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at, corporation_id) "
             "VALUES (1002, 'Second In Main', 0, 1, ?, ?)", (now, MAIN_CORP))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at, corporation_id) "
             "VALUES (1003, 'Holding Corp Alt', 0, 1, ?, ?)", (now, ALT_CORP))
conn.commit()
conn.close()

import app as flaskapp

CORP_ASSET = {"item_id": 8001, "type_id": 400, "location_id": JITA,
              "location_flag": "CorpSAG1", "location_type": "station", "quantity": 5000}
CORP_BP = {"item_id": 9101, "type_id": 100, "location_id": JITA, "location_flag": "CorpSAG1",
           "quantity": -1, "material_efficiency": 10, "time_efficiency": 20, "runs": -1}


def forbidden(*a, **k):
    """What a non-Director token gets, forever."""
    resp = requests.Response()
    resp.status_code = 403
    raise requests.exceptions.HTTPError("403 Client Error: Forbidden", response=resp)


flaskapp.fetch_item_names = lambda ids: []
flaskapp.store_items = lambda names: None
flaskapp.fetch_corporation_info = lambda corp_id: {"name": "Main Corp", "ticker": "MC"}
# The THIRD corp endpoint. This test stubs assets and blueprints and left
# jobs alone, so every run made a real call to CCP's API for it (2026-10-30
# audit). Returning nothing is what the blocked call already produced, and
# this test asserts only on the assets/blueprints tables, so the stub
# changes no outcome -- it just stops the suite going to the network.
flaskapp.fetch_corporation_industry_jobs = lambda corp_id, token, **kwargs: []

print("=" * 70)
print("A 403 on corp ASSETS must not cost us corp BLUEPRINTS")
print("=" * 70)

flaskapp.fetch_corporation_assets = forbidden
flaskapp.fetch_corporation_blueprints = lambda corp_id, token: [CORP_BP]
flaskapp._refresh_corporation_data(MAIN_CORP, {"access_token": "fake"})

conn = db.get_connection()
assert conn.execute("SELECT COUNT(*) FROM corporation_assets").fetchone()[0] == 0
assert conn.execute("SELECT COUNT(*) FROM corporation_blueprints").fetchone()[0] == 1, (
    "a 403 on the assets call swallowed the blueprints too -- each corp step has to fail on its own"
)
assert conn.execute("SELECT name FROM corporations WHERE corporation_id = ?",
                    (MAIN_CORP,)).fetchone()[0] == "Main Corp"
conn.close()
print("OK: blueprints landed, assets didn't, nothing raised")

print("=" * 70)
print("...and the reverse")
print("=" * 70)

flaskapp.fetch_corporation_assets = lambda corp_id, token: [CORP_ASSET]
flaskapp.fetch_corporation_blueprints = forbidden
flaskapp._refresh_corporation_data(MAIN_CORP, {"access_token": "fake"})

conn = db.get_connection()
assert conn.execute("SELECT COUNT(*) FROM corporation_assets").fetchone()[0] == 1, (
    "a 403 on blueprints blocked the assets sync"
)
# The blueprint row from the previous step must survive a FAILED blueprint
# fetch -- store_corporation_blueprints' DELETE only runs on success, so a
# transient 403 can't silently empty a table that was fine a minute ago.
assert conn.execute("SELECT COUNT(*) FROM corporation_blueprints").fetchone()[0] == 1, (
    "a failed blueprint fetch wiped the blueprints already on disk. The full-replace DELETE must only run "
    "once the fetch has actually returned data, or one 403 turns into 'all my corp blueprints vanished'."
)
conn.close()
print("OK: assets landed; previously-synced blueprints survived the failure")

print("=" * 70)
print("A corp whose own name lookup fails still gets a usable row")
print("=" * 70)

flaskapp.fetch_corporation_info = forbidden
flaskapp.fetch_corporation_assets = lambda corp_id, token: [
    {**CORP_ASSET, "item_id": 8201, "quantity": 7}]
flaskapp.fetch_corporation_blueprints = lambda corp_id, token: []
flaskapp._refresh_corporation_data(ALT_CORP, {"access_token": "fake"})

conn = db.get_connection()
row = conn.execute("SELECT name FROM corporations WHERE corporation_id = ?", (ALT_CORP,)).fetchone()
assert row is not None, (
    "no corporations row was written, so the FK on corporation_assets/corporation_blueprints would reject "
    "every row for this corp -- a failed NAME lookup must not cost us the data"
)
assert str(ALT_CORP) in row[0], f"expected a numeric placeholder name, got {row[0]!r}"
assert conn.execute("SELECT COUNT(*) FROM corporation_assets WHERE corporation_id = ?",
                    (ALT_CORP,)).fetchone()[0] == 1
conn.close()
print(f"OK: placeholder name {row[0]!r}, assets still stored")
flaskapp.fetch_corporation_info = lambda corp_id: {"name": f"Corp {corp_id}", "ticker": "XX"}

print("=" * 70)
print("characters.corporation_id comes from the PUBLIC endpoint")
print("=" * 70)

flaskapp.fetch_character_corporation_id = lambda char_id: 98009999
flaskapp.store_character_corporation(1001, flaskapp.fetch_character_corporation_id(1001))
assert db.get_character(1001)["corporation_id"] == 98009999
print("OK: corporation_id stored (no token or role involved -- it's a public lookup)")

# Leaving a corp must CLEAR it, not leave the stale value behind.
flaskapp.store_character_corporation(1001, None)
assert db.get_character(1001)["corporation_id"] is None, (
    "a character who left their corp kept the old corporation_id, so they'd go on being credited with a corp "
    "hangar they can no longer reach"
)
print("OK: a None corporation_id clears it rather than being skipped")
flaskapp.store_character_corporation(1001, MAIN_CORP)

print("=" * 70)
print("The refresh syncs each CORPORATION once, not each character")
print("=" * 70)

# From 2026-10-03 the refresh resolves every active character's
# corporation_id at the start of each cycle (a PUBLIC lookup, no token), so
# this stub is now consequential rather than inert -- left returning 98009999
# it would reassign all three characters into one corp and defeat the
# dedupe case below. Echo each character's existing corp instead, which is
# what the real public endpoint would do for an unchanged corp.
def _echo_existing_corp(char_id):
    row = db.get_character(char_id)
    return row["corporation_id"] if row else None
flaskapp.fetch_character_corporation_id = _echo_existing_corp

synced = []
# Returns True = "this character had the role", so the loop stops after one
# per corp. Returning None/False would (correctly) make it try the next
# candidate, which is the case the section after this one covers.
def fake_corp_sync(corp_id, token, **kwargs):
    synced.append(corp_id)
    return set(flaskapp.CORP_ENDPOINTS)   # this character could read everything
flaskapp._refresh_corporation_data = fake_corp_sync
flaskapp.get_token = lambda character_id, allow_interactive=True: {"access_token": "fake"}
flaskapp._refresh_trading_data = lambda char_id, token: None
flaskapp._refresh_industry_data = lambda char_id, token: None
flaskapp.run_matching = lambda: None
import manufactured_lots
flaskapp.manufactured_lots = manufactured_lots
flaskapp.sync_manufactured_lots = lambda hub: {"created": 0}

flaskapp._CHARACTER_DATA_CACHE["expires_at"] = 0
flaskapp.get_or_refresh_character_data(force_refresh=True)

assert sorted(synced) == sorted([MAIN_CORP, ALT_CORP]), (
    f"expected exactly one sync per distinct corporation, got {synced}. Two characters share MAIN_CORP and the "
    "endpoints are corp-keyed, so syncing per character would refetch and re-replace identical rows twice."
)
assert synced.count(MAIN_CORP) == 1, f"MAIN_CORP synced {synced.count(MAIN_CORP)} times"
print(f"OK: 3 characters across 2 corps -> {len(synced)} corp syncs: {synced}")

print("=" * 70)
print("The toggle suppresses the corp calls entirely")
print("=" * 70)

db.set_corp_assets_enabled(False)
synced.clear()
flaskapp._CHARACTER_DATA_CACHE["expires_at"] = 0
flaskapp.get_or_refresh_character_data(force_refresh=True)
assert synced == [], (
    f"corp data was still fetched with the toggle off: {synced}. Gating the sync is what keeps a non-Director "
    "who has deliberately switched this off from logging a permanent, unfixable 403 on every single refresh."
)
print("OK: no corp calls made at all")
db.set_corp_assets_enabled(True)

print("=" * 70)
print("One corp blowing up doesn't stall the others")
print("=" * 70)

attempted = []
def exploding(corp_id, token, **kwargs):
    attempted.append(corp_id)
    if corp_id == MAIN_CORP:
        raise RuntimeError("simulated bug inside the corp sync")
    return set(flaskapp.CORP_ENDPOINTS)
flaskapp._refresh_corporation_data = exploding
flaskapp._CHARACTER_DATA_CACHE["expires_at"] = 0
flaskapp.get_or_refresh_character_data(force_refresh=True)
assert ALT_CORP in attempted, (
    f"a hard exception on one corp stopped the loop before reaching the others: {attempted}"
)
# MAIN_CORP is attempted more than once on purpose: a raising candidate is
# treated exactly like a 403 one, so the loop moves on to the next
# character in that corp rather than writing the whole corp off over what
# might be one character's bad token.
assert attempted.count(MAIN_CORP) == 2, (
    f"expected both of MAIN_CORP's characters to be tried after the first raised, got {attempted}"
)
assert flaskapp._CHARACTER_DATA_CACHE["has_run"] is True, (
    "the refresh didn't complete -- a bug in corp sync must not prevent the manufactured-lot/matching rebuild "
    "that runs after it"
)
print(f"OK: both corps attempted ({attempted}) and the refresh still completed")

print("=" * 70)
print("If the primary isn't a Director, try the others in that corp")
print("=" * 70)

# The role is a per-character fact this app cannot see -- there's no "am I
# a Director" endpoint. So a 403 is the only signal, and the only sane
# response is to ask the next character in the same corp. The maintainer has six
# characters mostly sharing one corp; picking one and stopping meant the
# whole feature silently did nothing unless that one happened to be the
# Director, while the log said "403" with a Director sitting right there.
#
# 1001 is primary and (here) NOT a Director. 1002 shares its corp and IS.
DIRECTOR_CHAR = 1002
asked = []
def role_gated(corp_id, token, **kwargs):
    asked.append((corp_id, token["character_id"]))
    has_role = token["character_id"] == DIRECTOR_CHAR or corp_id == ALT_CORP
    return set(flaskapp.CORP_ENDPOINTS) if has_role else set()

flaskapp._refresh_corporation_data = role_gated
flaskapp.get_token = lambda character_id, allow_interactive=True: {
    "access_token": "fake", "character_id": character_id}
flaskapp._CHARACTER_DATA_CACHE["expires_at"] = 0
flaskapp.get_or_refresh_character_data(force_refresh=True)

main_corp_asked = [c for c, _ in asked].count(MAIN_CORP)
assert main_corp_asked >= 2, (
    f"MAIN_CORP was only asked {main_corp_asked} time(s). The primary 403s here, so the sync has to fall "
    f"through to the other character in that corp -- otherwise a non-Director primary makes the whole "
    f"feature a silent no-op. Calls: {asked}"
)
assert (MAIN_CORP, DIRECTOR_CHAR) in asked, (
    f"the Director (character {DIRECTOR_CHAR}) was never asked at all: {asked}"
)
print(f"OK: fell through the primary's 403 to the Director -- {asked}")

# And it must STOP at the first success rather than asking everyone.
asked.clear()
def always_director(corp_id, token, **kwargs):
    asked.append((corp_id, token["character_id"]))
    return set(flaskapp.CORP_ENDPOINTS)
flaskapp._refresh_corporation_data = always_director
flaskapp._CHARACTER_DATA_CACHE["expires_at"] = 0
flaskapp.get_or_refresh_character_data(force_refresh=True)
assert [c for c, _ in asked].count(MAIN_CORP) == 1, (
    f"the primary succeeded, so no other character in that corp should have been asked: {asked}"
)
print(f"OK: stops at the first character that has the role -- {asked}")

print()
print("ALL CASES PASSED")
