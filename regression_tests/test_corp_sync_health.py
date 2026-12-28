"""
Stale corp snapshots (the maintainer, 2026-10-03 -- the last of the audit findings).

THE HOLE. corporation_assets/corporation_blueprints are replaced wholesale
by a SUCCESSFUL sync and otherwise left alone, and ESI gates both corp
endpoints on the in-game Director role -- so a permanent 403 isn't an
exception here, it's an ordinary long-term state. Nothing aged the data out
and nothing pruned it, so a last-good snapshot was credited as current
stock indefinitely. Lose the Director role, or empty the hangar while every
sync fails, and the shopping list keeps saying "buy 0 Tritanium" for
material that isn't there. That's the direction that costs a trip.

WHY A FAILURE COUNTER AND NOT AN AGE CHECK. This app only syncs while it's
running. After a night with it closed, every snapshot is hours old and
perfectly valid -- an age test would drop the corp hangar on the first page
load each morning and restore it seconds later. "The last six attempts all
failed" is only true when something is actually wrong.

Covers:
  - a success stamps the timestamp and clears the counter;
  - failures accumulate and, past the limit, that corp's stock stops being
    counted as material on hand;
  - exactly ONE failure per corporation per cycle, not one per candidate
    character (six characters in one corp would otherwise cross the limit
    inside a single five-minute cycle);
  - a recovery sync restores the data immediately -- nothing was deleted;
  - rows for a corp no character belongs to ARE deleted, so a later
    join/rejoin can't resurrect a months-old snapshot before any sync runs;
  - a corp predating these columns (sync_failures NULL) counts as healthy;
  - the page can explain an exclusion rather than silently dropping it.
"""
import sys
import tempfile
import time

import test_support
test_support.install_stubs()

import requests

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA = 60003760
CORP = 98000001
OTHER_CORP = 98000002
TRIT = 34

conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (?, 'Tritanium')", (TRIT,))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
now = time.time()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at, corporation_id) "
             "VALUES (1001, 'Pilot Alpha', 1, 1, ?, ?)", (now, CORP))
conn.execute("INSERT INTO corporations (corporation_id, name, ticker, fetched_at) VALUES (?, 'Test Corp', 'CID', ?)", (CORP, now))
# A corp nobody is in -- the orphan case.
conn.execute("INSERT INTO corporations (corporation_id, name, ticker, fetched_at) VALUES (?, 'Old Corp', 'OLD', ?)", (OTHER_CORP, now))
conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, location_flag, "
             "location_type, quantity) VALUES (8101, ?, ?, ?, 'CorpSAG1', 'station', 777)", (OTHER_CORP, TRIT, JITA))
conn.commit()
conn.close()

import esi_client as ec
import report

CORP_ASSET = {"item_id": 8001, "type_id": TRIT, "location_id": JITA,
              "location_flag": "CorpSAG1", "location_type": "station", "quantity": 1000000}


def counted_trit():
    return report._get_untracked_asset_qty_by_type(character_id=1001).get(TRIT, 0)


def failures():
    conn = db.get_connection()
    try:
        return conn.execute("SELECT COALESCE(sync_failures, 0) FROM corporations WHERE corporation_id = ?",
                            (CORP,)).fetchone()[0]
    finally:
        conn.close()


print("=" * 72)
print("A corp with no failure history counts normally")
print("=" * 72)

conn = db.get_connection()
assert conn.execute("SELECT sync_failures FROM corporations WHERE corporation_id = ?", (CORP,)).fetchone()[0] in (0, None)
conn.close()
ec.store_corporation_assets(CORP, [CORP_ASSET])
assert counted_trit() == 1000000, counted_trit()
assert failures() == 0
conn = db.get_connection()
stamped = conn.execute("SELECT assets_fetched_at FROM corporations WHERE corporation_id = ?", (CORP,)).fetchone()[0]
conn.close()
assert stamped is not None and stamped > 0, "a successful store must stamp assets_fetched_at"
print(f"OK: 1,000,000 counted, 0 failures, timestamp stamped")

print("=" * 72)
print("Failures accumulate; past the limit the stock stops being counted")
print("=" * 72)

for i in range(1, db.CORP_SYNC_FAILURE_LIMIT):
    ec.record_corporation_sync_failure(CORP)
    assert counted_trit() == 1000000, (
        f"corp stock stopped being counted after only {i} failure(s). The limit is "
        f"{db.CORP_SYNC_FAILURE_LIMIT} on purpose -- one ESI hiccup or a brief network drop must not withdraw a "
        f"perfectly good corp hangar."
    )
print(f"OK: still counted through {db.CORP_SYNC_FAILURE_LIMIT - 1} failures (transient trouble tolerated)")

ec.record_corporation_sync_failure(CORP)
assert failures() == db.CORP_SYNC_FAILURE_LIMIT, failures()
assert counted_trit() == 0, (
    f"after {db.CORP_SYNC_FAILURE_LIMIT} consecutive failed syncs the snapshot is too unreliable to credit, but "
    f"{counted_trit():,} is still being counted as material on hand. This is the hole: with the Director role "
    f"revoked every sync 403s forever, and the shopping list would keep saying 'buy 0' for material that's gone."
)
conn = db.get_connection(); cur = conn.cursor()
assert report._corp_ids_in_scope(cur, 1001) == []
conn.close()
print(f"OK: at {db.CORP_SYNC_FAILURE_LIMIT} failures the corp drops out of scope entirely")

# The rows must NOT have been deleted -- recovery has to be instant.
conn = db.get_connection()
assert conn.execute("SELECT COUNT(*) FROM corporation_assets WHERE corporation_id = ?", (CORP,)).fetchone()[0] == 1, (
    "the rows were deleted. A revoked role may be restored and an outage ends -- one successful sync should "
    "bring the data straight back, which it can't if the rows are gone."
)
conn.close()
print("OK: rows kept on disk, not deleted")

print("=" * 72)
print("One successful sync restores it immediately")
print("=" * 72)

ec.store_corporation_assets(CORP, [CORP_ASSET])
assert failures() == 0, f"a successful store must clear the counter, got {failures()}"
assert counted_trit() == 1000000, counted_trit()
print("OK: counter cleared, 1,000,000 counted again")

print("=" * 72)
print("ONE failure per corporation per cycle, not one per candidate character")
print("=" * 72)

# Five more characters in the same corp, none a Director.
conn = db.get_connection()
for cid, name in [(1002, 'Alt A'), (1003, 'Alt B'), (1004, 'Alt C'), (1005, 'Alt D'), (1006, 'Alt E')]:
    conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at, corporation_id) "
                 "VALUES (?, ?, 0, 1, ?, ?)", (cid, name, time.time(), CORP))
conn.commit(); conn.close()

import app as flaskapp
flaskapp.get_token = lambda character_id, allow_interactive=True: {"access_token": "fake"}
flaskapp._refresh_trading_data = lambda c, t: None
flaskapp._refresh_industry_data = lambda c, t: None
flaskapp._refresh_character_corporation = lambda c: None
flaskapp.run_matching = lambda: None
flaskapp.sync_manufactured_lots = lambda hub: {"created": 0}
attempts = []
def all_candidates_fail(corp_id, token, **kwargs):
    attempts.append(corp_id)
    return set()   # nobody in this corp holds any of the roles
flaskapp._refresh_corporation_data = all_candidates_fail

before = failures()
flaskapp._CHARACTER_DATA_CACHE["expires_at"] = 0
flaskapp.get_or_refresh_character_data(force_refresh=True)
after = failures()
assert attempts.count(CORP) == 6, (
    f"expected all 6 candidate characters to be tried, got {attempts.count(CORP)}"
)
# _refresh_corporation_data is stubbed here, so this pins the CALLER's
# contract specifically: exactly one failure per corporation per cycle,
# recorded by the loop after every candidate has been tried. Recording it
# inside _refresh_corporation_data instead -- where it originally sat --
# makes it once per candidate, and six characters in one corp then cross
# the limit of 6 inside a single five-minute cycle, far too eager for what
# is meant to be sustained failure. Either mistake shows up here: recording
# in the wrong place gives 0 (the stub bypasses it), recording per
# candidate in the loop gives 6.
assert after - before == 1, (
    f"expected the counter to rise by exactly 1 for this corporation this cycle, got {after - before}. "
    f"It must be recorded once per CORPORATION by the candidate loop, not once per candidate character."
)
print(f"OK: 6 candidates tried, counter +1 (not +6)")

print("=" * 72)
print("Rows for a corp nobody is in are DELETED, not just ignored")
print("=" * 72)

# Re-seed the orphan: the refresh cycle in the section above already pruned
# it, which is itself the proof that the prune is wired into the refresh
# rather than only callable by hand.
conn = db.get_connection()
conn.execute("INSERT OR REPLACE INTO corporation_assets (item_id, corporation_id, type_id, location_id, "
             "location_flag, location_type, quantity) VALUES (8101, ?, ?, ?, 'CorpSAG1', 'station', 777)",
             (OTHER_CORP, TRIT, JITA))
conn.commit()
assert conn.execute("SELECT COUNT(*) FROM corporation_assets WHERE corporation_id = ?", (OTHER_CORP,)).fetchone()[0] == 1
conn.close()
removed = report.prune_orphaned_corporation_data()
conn = db.get_connection()
assert conn.execute("SELECT COUNT(*) FROM corporation_assets WHERE corporation_id = ?", (OTHER_CORP,)).fetchone()[0] == 0, (
    "rows for a corporation no character belongs to survived. Nothing can reach that hangar and no sync will "
    "ever correct them, so if a character later joined that corp they'd come straight back into scope months "
    "out of date, before any sync had run."
)
assert conn.execute("SELECT COUNT(*) FROM corporation_assets WHERE corporation_id = ?", (CORP,)).fetchone()[0] == 1, (
    "the prune deleted rows for a corp that IS in use"
)
conn.close()
print(f"OK: {removed} orphan row(s) removed; the live corp untouched")

print("=" * 72)
print("A corp predating these columns (sync_failures NULL) counts as healthy")
print("=" * 72)

# This case only exists on a MIGRATED database. A fresh schema declares
# sync_failures NOT NULL DEFAULT 0, so NULL is unreachable there -- but
# ALTER TABLE ADD COLUMN can't retro-apply a DEFAULT, so every corp row on
# an upgraded database starts NULL. Simulated on its own scratch DB with the
# pre-health schema, then migrated, which is exactly what happens to the maintainer's.
import sqlite3 as _sqlite3
legacy = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
legacy.close()
_c = _sqlite3.connect(legacy.name)
_c.executescript("""
    CREATE TABLE items (type_id INTEGER PRIMARY KEY, name TEXT NOT NULL);
    CREATE TABLE characters (character_id INTEGER PRIMARY KEY, name TEXT NOT NULL,
        is_primary INTEGER NOT NULL DEFAULT 0, is_active INTEGER NOT NULL DEFAULT 1,
        added_at REAL NOT NULL, corporation_id INTEGER);
    CREATE TABLE corporations (corporation_id INTEGER PRIMARY KEY, name TEXT NOT NULL,
        ticker TEXT, fetched_at REAL NOT NULL);
    CREATE TABLE corporation_assets (item_id INTEGER PRIMARY KEY, corporation_id INTEGER NOT NULL,
        type_id INTEGER NOT NULL, location_id INTEGER NOT NULL, location_flag TEXT NOT NULL,
        location_type TEXT NOT NULL, quantity INTEGER NOT NULL,
        is_blueprint_copy INTEGER NOT NULL DEFAULT 0, is_singleton INTEGER NOT NULL DEFAULT 0);
""")
_c.execute("INSERT INTO items (type_id,name) VALUES (?, 'Tritanium')", (TRIT,))
_c.execute("INSERT INTO characters (character_id,name,is_primary,is_active,added_at,corporation_id) "
           "VALUES (1001,'Pilot Alpha',1,1,?,?)", (time.time(), CORP))
_c.execute("INSERT INTO corporations (corporation_id,name,ticker,fetched_at) VALUES (?, 'Test Corp','CID',?)",
           (CORP, time.time()))
_c.execute("INSERT INTO corporation_assets (item_id,corporation_id,type_id,location_id,location_flag,"
           "location_type,quantity) VALUES (8001,?,?,?, 'CorpSAG1','station',1000000)", (CORP, TRIT, JITA))
_c.commit(); _c.close()

_saved_path = db.DB_PATH
db.DB_PATH = legacy.name
db.run_schema_migrations()
_conn = db.get_connection()
_raw = _conn.execute("SELECT sync_failures FROM corporations WHERE corporation_id = ?", (CORP,)).fetchone()[0]
_conn.close()
assert _raw is None, f"expected the migrated column to be NULL on an existing row, got {_raw!r}"
assert report._get_untracked_asset_qty_by_type(character_id=1001).get(TRIT) == 1000000, (
    "a corp carried over from before these columns existed has sync_failures NULL and must be treated as "
    "healthy -- nothing is known against it. Failing to coalesce would silently stop counting every existing "
    "corp hangar the moment the upgrade landed."
)
db.DB_PATH = _saved_path
print("OK: migrated NULL coalesces to healthy (verified on a real pre-upgrade schema)")

print("=" * 72)
print("The page can explain an exclusion")
print("=" * 72)

conn = db.get_connection()
conn.execute("UPDATE corporations SET sync_failures = ? WHERE corporation_id = ?",
             (db.CORP_SYNC_FAILURE_LIMIT, CORP))
conn.commit(); conn.close()
health = report.describe_corp_sync_health(character_id=1001)
entry = next(h for h in health if h["corporation_id"] == CORP)
assert entry["counted"] is False and entry["failures"] == db.CORP_SYNC_FAILURE_LIMIT, entry
assert entry["name"] == "Test Corp" and entry["last_success_age_hours"] is not None, entry
print(f"OK: reports {entry['name']!r} not counted, {entry['failures']} failures, "
      f"last good sync {entry['last_success_age_hours']:.2f}h ago")

import app_routes.production_routes as pr
ctx = pr._corp_sync_health_context(1001)
assert any(h["corporation_id"] == CORP and not h["counted"] for h in ctx), ctx
# A healthy corp must produce NO banner -- one that's always on is one nobody reads.
conn = db.get_connection()
conn.execute("UPDATE corporations SET sync_failures = 0 WHERE corporation_id = ?", (CORP,))
conn.commit(); conn.close()
assert pr._corp_sync_health_context(1001) == [], pr._corp_sync_health_context(1001)
print("OK: healthy corps produce no banner at all")

db.set_corp_assets_enabled(False)
assert pr._corp_sync_health_context(1001) == [], "nothing to explain when corp inclusion is switched off"
db.set_corp_assets_enabled(True)
print("OK: silent when the feature is switched off")

print()
print("ALL CASES PASSED")
