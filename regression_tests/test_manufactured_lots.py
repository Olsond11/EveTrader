import sys, types, tempfile, json, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA_STATION = 60003760
JITA_SYSTEM = 30000142
FACILITY_ID = 60003760  # reuse the station as the job facility

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, ?, 0)",
             (JITA_STATION, "Jita IV - Moon 4", JITA_SYSTEM))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))

# --- Blueprint A: "Widget I Blueprint" (type 100) makes "Widget" (type 300),
# 1 unit per run, needs 10x "Widget Parts" (type 400) per run at ME0.
for type_id, name in [(100, "Widget I Blueprint"), (400, "Widget Parts"), (300, "Widget")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 400, 10)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 1, 300, 1, NULL)")
# The maintainer owns one BPO instance (item_id 9001) at ME 10 -- currently.
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (9001, 1001, 100, ?, -1, 10, 0, -1)
""", (JITA_STATION,))

# --- Blueprint B: "Widget Mk2 Blueprint" (type 110) makes "Widget Mk2"
# (type 310), needs 2x "Widget" (type 300 -- the manufactured item!) per
# run. This is the "downstream blueprint" that should price its Widget
# input from cost basis (the manufactured lot) rather than market.
for type_id, name in [(110, "Widget Mk2 Blueprint"), (310, "Widget Mk2")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (110, 1, 300, 2)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (110, 1, 310, 1, NULL)")

now = time.time()
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, 'manufacturing', 0.05, ?)", (JITA_SYSTEM, now))

# --- A DELIVERED manufacturing job for 5 runs of Widget I Blueprint,
# ESI-reported job.cost = 1000.0 ISK total (ground truth install cost).
# blueprint_id = 9001 -- the exact owned instance, currently at ME10.
conn.execute("""
    INSERT INTO character_industry_jobs
    (job_id, character_id, activity_id, blueprint_type_id, blueprint_id, product_type_id, runs, status, start_date, end_date, facility_id, cost)
    VALUES (555001, 1001, 1, 100, 9001, 300, 5, 'delivered', '2026-08-20T00:00:00Z', '2026-08-20T01:00:00Z', ?, 1000.0)
""", (FACILITY_ID,))

# A second job, ALSO delivered, for a blueprint with a PRODUCT row but NO
# MATERIALS row on file (type_id 999) -- should be skipped
# (skipped_no_recipe), not silently priced at 0 materials cost.
conn.execute("INSERT INTO items (type_id, name) VALUES (999, 'Mystery Blueprint')")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (999, 1, 300, 1, NULL)")
conn.execute("""
    INSERT INTO character_industry_jobs
    (job_id, character_id, activity_id, blueprint_type_id, blueprint_id, product_type_id, runs, status, start_date, end_date, facility_id, cost)
    VALUES (555002, 1001, 1, 999, NULL, 300, 1, 'delivered', '2026-08-21T00:00:00Z', '2026-08-21T01:00:00Z', ?, 50.0)
""", (FACILITY_ID,))

# A third job, still ACTIVE (not delivered) -- should be ignored entirely.
conn.execute("""
    INSERT INTO character_industry_jobs
    (job_id, character_id, activity_id, blueprint_type_id, blueprint_id, product_type_id, runs, status, start_date, end_date, facility_id, cost)
    VALUES (555003, 1001, 1, 100, 9001, 300, 2, 'active', '2026-08-22T00:00:00Z', '2026-08-23T01:00:00Z', ?, 400.0)
""", (FACILITY_ID,))

# A fourth job, delivered, for a blueprint with NO product row at all on
# file (type_id 998) -- should be skipped (skipped_no_product_qty).
conn.execute("INSERT INTO items (type_id, name) VALUES (998, 'Another Mystery Blueprint')")
conn.execute("""
    INSERT INTO character_industry_jobs
    (job_id, character_id, activity_id, blueprint_type_id, blueprint_id, product_type_id, runs, status, start_date, end_date, facility_id, cost)
    VALUES (555004, 1001, 1, 998, NULL, 300, 1, 'delivered', '2026-08-23T00:00:00Z', '2026-08-23T01:00:00Z', ?, 25.0)
""", (FACILITY_ID,))

conn.commit()
conn.close()

import industry_calculator as ic
tmp_prices = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
tmp_prices.close()
with open(tmp_prices.name, "w") as f:
    json.dump({"built_at": now, "adjusted_price_by_type_id": {"400": 100.0, "300": 5000.0}}, f)
ic.MARKET_PRICES_CACHE_PATH = tmp_prices.name

import station_trading as st
# "Widget Parts" (400) sells for 100/unit at Jita -- no cost basis for it
# (never bought), so its 50 units (5 runs * 10/run at the BPO's ME10:
# ceil(round(5*10*0.9,2)) = 45... let's just let the code compute it, we
# verify against the same formula independently below).
st.peek_full_hub_caches = lambda: {
    "Jita": {
        400: {"liquid": True, "sell": [{"price": 100.0, "location_id": JITA_STATION, "volume_remain": 99999}], "buy": []},
        300: {"liquid": True, "sell": [{"price": 5000.0, "location_id": JITA_STATION, "volume_remain": 99999}], "buy": []},
    }
}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

import manufactured_lots
import matching
import report

print("=" * 70)
print("sync_manufactured_lots -- first run")
print("=" * 70)
summary = manufactured_lots.sync_manufactured_lots("Jita")
print(summary)
assert summary["created"] == 1, summary
assert summary["skipped_no_recipe"] == 1, summary
assert summary["skipped_no_product_qty"] == 1, summary
assert summary["skipped_already_synced"] == 0, summary
print("OK: exactly 1 lot created (job 555001), job 555002 skipped for missing recipe, "
      "job 555004 skipped for missing product row, job 555003 (active) never considered")

# Independently verify the math the module should have used:
# ME10 -> modifier 0.9; raw = round(5*10*0.9, 2) = 45.0; needed = max(5, ceil(45.0)) = 45
import math
expected_material_qty = max(5, math.ceil(round(5 * 10 * 0.9, 2)))
assert expected_material_qty == 45, expected_material_qty
expected_materials_cost = 45 * 100.0  # no cost basis for Widget Parts -> pure market fallback
expected_install_cost = 1000.0
expected_total_units = 1 * 5  # 1 unit per run * 5 runs
expected_unit_cost = (expected_materials_cost + expected_install_cost) / expected_total_units
print(f"Expected unit cost: {expected_unit_cost}")

conn = db.get_connection()
cur = conn.cursor()
cur.execute("SELECT transaction_id, date, type_id, quantity, unit_price, is_buy, location_id FROM transactions WHERE transaction_id = ?", (-555001,))
row = cur.fetchone()
conn.close()
assert row is not None, "synthetic transaction was not created"
txn_id, date, type_id, quantity, unit_price, is_buy, location_id = row
assert type_id == 300
assert quantity == 5
assert is_buy == 1
assert location_id == FACILITY_ID
assert abs(unit_price - expected_unit_cost) < 0.001, (unit_price, expected_unit_cost)
print("OK: synthetic transaction row matches expected (ME10 from owned instance 9001, real job.cost=1000.0)")

print("=" * 70)
print("sync_manufactured_lots -- second run (idempotency)")
print("=" * 70)
summary2 = manufactured_lots.sync_manufactured_lots("Jita")
print(summary2)
assert summary2["created"] == 0, summary2
assert summary2["skipped_already_synced"] == 1, summary2
print("OK: second call creates nothing new, correctly reports job 555001 as already synced")

print("=" * 70)
print("run_matching() picks up the synthetic transaction as a real lot")
print("=" * 70)
matching.run_matching()
holdings, has_asset_data = report._get_reconciled_holdings_by_type()
print("holdings for Widget (300):", holdings.get(300))
assert 300 in holdings, "manufactured Widget lot did not make it into holdings"
name, actual_qty, avg_cost, value = holdings[300]
assert actual_qty == 5, actual_qty
assert abs(avg_cost - expected_unit_cost) < 0.001, (avg_cost, expected_unit_cost)
print("OK: Widget shows up in Current Holdings with real manufactured cost basis, no character_assets synced (so lots-only path)")

print("=" * 70)
print("Downstream blueprint (Widget Mk2) prices its Widget input from cost basis, not market")
print("=" * 70)
requirements = ic.get_material_requirements(110, 1, 0)  # 1 run, ME0, needs 2x Widget (300)
assert len(requirements) == 1 and requirements[0]["type_id"] == 300 and requirements[0]["quantity"] == 2
line_items, total_cost = ic.price_materials(requirements, "Jita", hub_caches=st.peek_full_hub_caches())
line = line_items[0]
print("Widget Mk2's Widget material line item:", line)
assert line["qty_from_cost_basis"] == 2, line
assert line["qty_from_market"] == 0, line
assert abs(line["cost_basis_unit_cost"] - expected_unit_cost) < 0.001, line
assert abs(total_cost - (2 * expected_unit_cost)) < 0.001, total_cost
print(f"OK: downstream blueprint priced 2x Widget entirely from real build cost ({expected_unit_cost:.2f}/unit), NOT the {5000.0} market sell price")

print()
print("ALL CASES PASSED")
