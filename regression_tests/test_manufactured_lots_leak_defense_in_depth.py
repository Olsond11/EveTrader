"""
Defense-in-depth check: even if the new items-existence guard were
somehow bypassed (e.g. a different, not-yet-anticipated constraint
violation on the INSERT itself), the per-job try/except around the
INSERT plus the outer try/finally must still guarantee the connection
is released and no lock is leaked. Simulates this by monkeypatching the
cursor's execute to raise on the synthetic-transaction INSERT specifically,
while everything upstream (including the new items check) passes.
"""
import sys, types, tempfile, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

conn = db.get_connection()
now = time.time()
conn.execute("INSERT INTO items (type_id, name) VALUES (400, 'Widget Parts')")
conn.execute("INSERT INTO items (type_id, name) VALUES (100, 'Test Blueprint')")
conn.execute("INSERT INTO items (type_id, name) VALUES (300, 'Known Product')")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 400, 10)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 1, 300, 1, NULL)")
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (2001, 'New Character', 0, 1, ?)", (now,))
conn.execute("""
    INSERT INTO character_industry_jobs
    (job_id, character_id, activity_id, blueprint_id, blueprint_type_id, product_type_id, runs, status, start_date, end_date, facility_id, cost)
    VALUES (6001, 2001, 1, NULL, 100, 300, 1, 'delivered', '2026-08-28T23:00:00Z', '2026-08-29T00:00:00Z', 60003760, 500.0)
""")
conn.commit()
conn.close()

import industry_calculator as ic
test_support.block_market_prices()
ic.get_material_requirements = lambda blueprint_type_id, runs, me: [{"type_id": 400, "quantity": 10}]
# **kwargs so this stub survives price_materials gaining arguments -- it did
# on 2026-10-03 (location_id/owned_breakdown/include_corp). A stub pinned to
# an exact signature fails on the SHAPE of a call rather than on anything
# this file is actually testing.
ic.price_materials = lambda requirements, hub_name, **kwargs: ([], 90.0)
import station_trading as st
st.peek_full_hub_caches = lambda: {}

import manufactured_lots as ml
import sqlite3

# sqlite3.Cursor/Connection are immutable C types (can't monkeypatch their
# methods directly), so simulate an unexpected INSERT failure via a
# subclassed cursor factory instead.
class RaisingCursor(sqlite3.Cursor):
    def execute(self, sql, *a, **k):
        if "INSERT OR IGNORE INTO transactions" in sql:
            raise sqlite3.OperationalError("simulated unexpected failure")
        return super().execute(sql, *a, **k)

class RaisingConnection(sqlite3.Connection):
    def cursor(self, factory=RaisingCursor):
        return super().cursor(factory)

real_get_connection = db.get_connection
def patched_get_connection():
    conn = sqlite3.connect(db.DB_PATH, factory=RaisingConnection)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn
db.get_connection = patched_get_connection
ml.get_connection = patched_get_connection

try:
    summary = ml.sync_manufactured_lots("Jita")
finally:
    db.get_connection = real_get_connection
    ml.get_connection = real_get_connection

print("summary with forced INSERT failure:", summary)
assert summary["created"] == 0, summary
print("OK: sync_manufactured_lots() did not raise despite a forced INSERT failure")

probe = sqlite3.connect(db.DB_PATH, timeout=0.1)
try:
    probe.execute("DELETE FROM flips")
    probe.commit()
    print("OK: no lingering lock after a forced mid-loop INSERT failure -- connection was released")
finally:
    probe.close()

print()
print("ALL CASES PASSED")
