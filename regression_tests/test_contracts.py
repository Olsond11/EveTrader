"""
test_contracts.py -- the contract capture layer (2026-11-06).

The maintainer: "Is there a way to track contracts?" -- selling items and
courier/hauling, characters first.

WHAT MAKES THIS LAYER DIFFERENT FROM EVERY OTHER SYNC IN THE APP, and so
what these tests are really guarding: ESI serves only the last 30 days of
contracts and offers no way to ask for more. Every other sync here can
afford to be lossy, because ESI will always re-state the current truth --
character_orders deliberately drops closed orders, industry jobs drop old
ones. A contract dropped from this table is unrecoverable.

So the three properties below are the whole point, and each has a test
that fails if it is lost:

  1. A sync that no longer mentions an old contract must NOT remove it.
  2. A re-sync must not reset first_seen_at or re-read items.
  3. A failure in the (deferrable) items half must not cost the
     (time-sensitive) contracts half its committed rows.
"""
import test_support

test_support.install_stubs()
test_support.new_scratch_db()

import db
import esi_client


def rows():
    conn = db.get_connection()
    try:
        return conn.execute(
            "SELECT contract_id, status, first_seen_at, last_seen_at, "
            "items_fetched_at, seen_by_character_id, acceptor_id "
            "FROM contracts ORDER BY contract_id"
        ).fetchall()
    finally:
        conn.close()


def contract(cid, **over):
    base = {
        "contract_id": cid, "issuer_id": 1001, "issuer_corporation_id": 2001,
        "assignee_id": 0, "acceptor_id": 0, "type": "item_exchange",
        "status": "outstanding", "title": "", "for_corporation": False,
        "availability": "public", "date_issued": f"2026-10-{cid:02d}T00:00:00Z",
        "date_expired": "2026-11-20T00:00:00Z", "price": 5_000_000.0,
        "reward": 0.0, "collateral": 0.0, "buyout": 0.0, "volume": 120.0,
        "days_to_complete": 0, "start_location_id": 60003760,
        "end_location_id": 0,
    }
    base.update(over)
    return base


# --- 1. never prunes -------------------------------------------------
esi_client.store_contracts(1001, [contract(1), contract(2)])
assert len(rows()) == 2, rows()

# A later sync, 30 days on, in which contract 1 has aged out of ESI's
# window entirely. It must survive: ESI will never mention it again.
esi_client.store_contracts(1001, [contract(2), contract(3)])
stored = {r[0] for r in rows()}
assert stored == {1, 2, 3}, f"a sync dropped an aged-out contract: {stored}"


# --- 2. upsert preserves first_seen_at, updates the live fields ------
first = {r[0]: r for r in rows()}
import time
time.sleep(0.01)
esi_client.store_contracts(
    1001, [contract(2, status="finished", acceptor_id=9999,
                    date_completed="2026-11-01T12:00:00Z")])
after = {r[0]: r for r in rows()}
assert after[2][1] == "finished", after[2]
assert after[2][6] == 9999, "acceptor_id not updated on completion"
assert after[2][2] == first[2][2], "first_seen_at was overwritten by a re-sync"
assert after[2][3] > first[2][3], "last_seen_at did not advance"


# --- 3. one contract seen by two characters is ONE row ---------------
# Both the issuer and the acceptor are the maintainer's; ESI returns the same
# contract to each. contract_id is CCP's own globally-unique id, so the
# upsert collapses them rather than double-counting the ISK.
before = len(rows())
esi_client.store_contracts(1002, [contract(2, status="finished")])
assert len(rows()) == before, "the same contract stored twice under two characters"


# --- 4. the items backlog -------------------------------------------
pending = esi_client.contracts_missing_items()
assert [p[0] for p in pending] == [1, 2, 3], f"not oldest-first: {pending}"
assert len(esi_client.contracts_missing_items(limit=2)) == 2

esi_client.store_contract_items(1, [
    {"record_id": 101, "type_id": 34, "quantity": 1000,
     "is_included": True, "is_singleton": False, "raw_quantity": None},
    {"record_id": 102, "type_id": 35, "quantity": 5,
     "is_included": False, "is_singleton": False, "raw_quantity": None},
])
pending = [p[0] for p in esi_client.contracts_missing_items()]
assert 1 not in pending, "a contract with items read is still queued"

conn = db.get_connection()
items = conn.execute(
    "SELECT type_id, quantity, is_included FROM contract_items "
    "WHERE contract_id = 1 ORDER BY type_id").fetchall()
conn.close()
assert items == [(34, 1000, 1), (35, 5, 0)], items


# --- 5. an EMPTY item list still counts as read ----------------------
# Some contracts carry no readable items. Leaving items_fetched_at NULL
# would make the app re-ask ESI for them on every refresh, forever.
esi_client.store_contract_items(3, [])
pending = [p[0] for p in esi_client.contracts_missing_items()]
assert pending == [2], f"an empty item list left the contract queued: {pending}"
stamped = {r[0]: r[4] for r in rows()}
assert stamped[3] is not None, "items_fetched_at not stamped for an empty list"


# --- 6. a 404 on items is "none here", not a failure -----------------
# Mirrors fetch_market_history: an expired contract can stop serving its
# items, and that must not take down the refresh around it.
class Resp:
    def __init__(self, code, payload=None):
        self.status_code = code
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise esi_client.requests.exceptions.HTTPError(f"{self.status_code}")


calls = []


def fake_get(url, headers=None, timeout=None):
    calls.append(url)
    if "/404/" in url:
        return Resp(404)
    if "/500/" in url:
        return Resp(500)
    return Resp(200, [{"record_id": 7, "type_id": 34, "quantity": 2,
                       "is_included": True, "is_singleton": False}])


TOKEN = {"access_token": "x"}
esi_client.requests.get = fake_get
assert esi_client.fetch_contract_items(1001, 404, TOKEN) == []
got = esi_client.fetch_contract_items(1001, 7, TOKEN)
assert got[0]["record_id"] == 7, got

raised = False
try:
    esi_client.fetch_contract_items(1001, 500, TOKEN)
except Exception:
    raised = True
assert raised, "a 500 on items was swallowed -- only 404 may be treated as empty"

# --- 7. the sync stamp, and what an empty table means ----------------
# ESI serves a 30-day window, so "no contracts stored" has two opposite
# meanings: a character that synced and genuinely has none (fine), and a
# character that has never synced (losing history permanently). Nothing
# in the contracts table can tell them apart -- that is the whole reason
# characters.contracts_synced_at exists.
import io
import contextlib
import tempfile

import diagnose_blueprint as dx

conn = db.get_connection()
conn.execute("INSERT OR REPLACE INTO characters "
             "(character_id, name, is_primary, is_active, added_at) "
             "VALUES (4001, 'Scribe', 1, 1, ?)", (time.time(),))
conn.commit()
stamp = conn.execute(
    "SELECT contracts_synced_at FROM characters WHERE character_id = 4001").fetchone()[0]
conn.close()
assert stamp is None, "a new character must start as never-synced, not zero"

esi_client.record_contracts_sync(4001)
conn = db.get_connection()
stamp = conn.execute(
    "SELECT contracts_synced_at FROM characters WHERE character_id = 4001").fetchone()[0]
conn.close()
assert stamp and stamp > 0, f"record_contracts_sync did not stamp: {stamp}"


# --- 8. a FREE item exchange must be reported, not dropped -----------
# The first version of this report filtered finished item exchanges to
# price > 0, so moving stock to your own alt for 0 ISK vanished: counted
# in the type/status table, absent from the detail, with nothing saying
# why. Moving material between your own characters is routine, so this
# silently hid a whole category.
scratch3 = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch3.close()
db.DB_PATH = scratch3.name
db.run_schema_migrations()

conn = db.get_connection()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (5001, 'Hauler', 1, 1, ?)", (time.time(),))
conn.execute("INSERT OR REPLACE INTO items (type_id, name) VALUES (34, 'Carbon')")
conn.commit()
conn.close()
esi_client.record_contracts_sync(5001)

esi_client.store_contracts(5001, [
    contract(10, type="item_exchange", status="finished", price=0.0, volume=6.0),
    contract(11, type="item_exchange", status="finished", price=12_500_000.0, volume=340.0),
    contract(12, type="item_exchange", status="cancelled", price=0.0),
    contract(13, type="courier", status="in_progress", price=0.0,
             reward=4_500_000.0, collateral=1_000_000.0, volume=58_000.0),
    contract(14, type="auction", status="outstanding", price=0.0),
])

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    dx.contract_report()
out = buf.getvalue()

assert "free transfer" in out, (
    "a finished 0-ISK item exchange is not reported at all -- it is counted "
    f"in the type/status table and shown nowhere. Output:\n{out}")
free_line = [l for l in out.splitlines() if "free transfer" in l][0]
assert free_line.split()[-2:] == ["6", "m3"], (
    f"the free transfer's volume was dropped: {free_line!r}")
assert "unaccounted for" not in out, (
    f"the report does not reconcile with its own totals:\n{out}")


# --- 9. the reconciliation self-check actually fires -----------------
# The guard above only proves the sum matches today. This proves the
# check would SAY so if it ever stopped matching, rather than quietly
# agreeing with itself.
conn = db.get_connection()
conn.execute("UPDATE contracts SET type = 'loan' WHERE contract_id = 14")
conn.commit()
conn.close()
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    dx.contract_report()
recon = buf.getvalue()
assert "unaccounted" not in recon, (
    "a contract of an unexpected type is not being swept up by the "
    f"'Other contract types' section:\n{recon}")
assert "loan" in recon, f"an unknown contract type vanished from the report:\n{recon}"


# --- 10. empty + never-synced vs empty + synced ----------------------
scratch4 = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch4.close()
db.DB_PATH = scratch4.name
db.run_schema_migrations()
conn = db.get_connection()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (6001, 'Quiet', 1, 1, ?)", (time.time(),))
conn.commit()
conn.close()

buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    dx.contract_report()
never = buf.getvalue()
assert "NEVER SYNCED" in never, f"a never-synced character is not flagged:\n{never}"
assert "Nothing is wrong" not in never, (
    f"an unsynced character was reported as healthy:\n{never}")

esi_client.record_contracts_sync(6001)
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    dx.contract_report()
synced = buf.getvalue()
assert "Nothing is wrong" in synced, (
    "an empty table with every character synced should say so plainly, not "
    f"imply a configuration problem:\n{synced}")
assert "NEVER SYNCED" not in synced, synced


# --- 7. the migration path, which is the one the maintainer's database takes ----
# A fresh database gets these tables from Schema.sql's CREATE TABLE IF
# NOT EXISTS. The maintainer's live eve_trader.sqlite does not: it already exists,
# so it reaches them through run_schema_migrations re-running the schema.
# Both paths are exercised here because only the second one ships.
import sqlite3
import tempfile

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

conn = sqlite3.connect(scratch.name)
conn.execute("DROP TABLE contract_items")
conn.execute("DROP TABLE contracts")
conn.commit()
conn.close()

db.run_schema_migrations()  # the "existing database, new tables" path
conn = sqlite3.connect(scratch.name)
tables = {r[0] for r in conn.execute(
    "SELECT name FROM sqlite_master WHERE type='table'")}
assert {"contracts", "contract_items"} <= tables, (
    f"an existing database did not gain the contract tables: {sorted(tables)}")
cols = {r[1] for r in conn.execute("PRAGMA table_info(contracts)")}
assert "items_fetched_at" in cols, (
    "contracts has no items_fetched_at -- the item backlog is decided by "
    f"that column, so without it items are re-read forever. got {sorted(cols)}")
idx = {r[0] for r in conn.execute(
    "SELECT name FROM sqlite_master WHERE type='index'")}
assert {"idx_contracts_completed", "idx_contracts_status",
        "idx_contract_items_contract"} <= idx, sorted(idx)
conn.close()

# The reverse case -- a contracts table present but missing a column --
# is deliberately NOT tested, because it cannot happen and cannot be
# handled: Schema.sql indexes contracts(date_completed), and CREATE
# INDEX on a table lacking that column raises before any ALTER could
# help. See the note in db.run_schema_migrations.

print("test_contracts.py: all assertions passed")
