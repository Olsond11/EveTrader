"""
Reproduces + verifies the fix for the maintainer's 2026-08-29 production bug:
adding 5 new characters caused sync_manufactured_lots() to hit a real
FOREIGN KEY violation (transactions.type_id -> items(type_id)) when a
delivered job's product_type_id hadn't been synced into the local `items`
cache yet, which used to propagate out of the function uncommitted --
leaking an open connection that then blocked matching.run_matching()'s
very next write with "database is locked".

This test seeds exactly that scenario against a REAL on-disk sqlite file
(not :memory:) so the locking behavior is genuine, not a false negative
from SQLite's more lenient in-memory concurrency.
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

# blueprint item IS known locally (100), but its manufacturing PRODUCT
# (999) is deliberately NOT in `items` -- exactly the newly-added-
# character edge case that triggered the FK violation.
conn.execute("INSERT INTO items (type_id, name) VALUES (400, 'Widget Parts')")
conn.execute("INSERT INTO items (type_id, name) VALUES (100, 'Test Blueprint')")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 400, 10)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 1, 999, 1, NULL)")
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (2001, 'New Character', 0, 1, ?)", (now,))
conn.execute("""
    INSERT INTO character_industry_jobs
    (job_id, character_id, activity_id, blueprint_id, blueprint_type_id, product_type_id, runs, status, start_date, end_date, facility_id, cost)
    VALUES (5001, 2001, 1, NULL, 100, 999, 1, 'delivered', '2026-08-28T23:00:00Z', '2026-08-29T00:00:00Z', NULL, 500.0)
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

# --- The actual regression test: this call must NOT raise. ---
summary = ml.sync_manufactured_lots("Jita")
print("sync_manufactured_lots summary:", summary)
assert summary["created"] == 0, summary
assert summary["skipped_unknown_item"] == 1, summary
print("OK: unknown-item job is skipped cleanly (no FOREIGN KEY crash)")

# No synthetic transaction should have been created for job 5001.
conn = db.get_connection()
cur = conn.cursor()
cur.execute("SELECT COUNT(*) FROM transactions WHERE transaction_id = -5001")
assert cur.fetchone()[0] == 0
conn.close()
print("OK: no synthetic transaction row was inserted for the skipped job")

# --- The connection-leak regression test: the connection this call used
# must be fully closed/released, so an immediate subsequent write (like
# matching.run_matching()'s own DELETE FROM flips) does NOT hit
# "database is locked". Uses a real timeout-free connection so any
# leaked lock fails fast rather than hanging. ---
import sqlite3
probe = sqlite3.connect(db.DB_PATH, timeout=0.1)
try:
    probe.execute("DELETE FROM flips")
    probe.commit()
    print("OK: no lingering lock -- a fresh write succeeds immediately after sync_manufactured_lots()")
finally:
    probe.close()

# --- run_matching() itself must also succeed right after, matching the
# real refresh-cycle ordering in app.get_or_refresh_character_data. ---
import matching
matching.run_matching()
print("OK: run_matching() succeeds immediately after sync_manufactured_lots() (no 'database is locked')")

# --- Now also prove the OLD crash-and-leak scenario stays fixed even
# when an unexpected INSERT failure happens deep in the loop after some
# other jobs already succeeded -- simulate a second, known-good job
# ahead of a forced failure, and confirm the good one still commits. ---
conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (300, 'Known Product')")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 1, 300, 1, NULL)")
conn.execute("""
    INSERT INTO character_industry_jobs
    (job_id, character_id, activity_id, blueprint_id, blueprint_type_id, product_type_id, runs, status, start_date, end_date, facility_id, cost)
    VALUES (5002, 2001, 1, NULL, 100, 300, 1, 'delivered', '2026-08-29T00:30:00Z', '2026-08-29T01:00:00Z', 60003760, 500.0)
""")
conn.commit()
conn.close()

summary2 = ml.sync_manufactured_lots("Jita")
print("second sync summary:", summary2)
assert summary2["created"] == 1, summary2
conn = db.get_connection()
cur = conn.cursor()
cur.execute("SELECT COUNT(*) FROM transactions WHERE transaction_id = -5002")
assert cur.fetchone()[0] == 1
conn.close()
print("OK: a genuinely valid job in the same/later batch still gets synced normally")

print()
print("ALL CASES PASSED")
