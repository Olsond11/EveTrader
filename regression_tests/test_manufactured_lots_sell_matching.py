"""
Confirms the side benefit: a self-built item that's later SOLD now matches
against its real manufactured cost basis via matching.py's normal FIFO
(instead of falling into unmatched_sales with no cost basis at all).
"""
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

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, ?, 0)",
             (JITA_STATION, "Jita IV - Moon 4", JITA_SYSTEM))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))
for type_id, name in [(100, "Widget I Blueprint"), (400, "Widget Parts"), (300, "Widget")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 400, 10)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 1, 300, 1, NULL)")
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (9001, 1001, 100, ?, -1, 0, 0, -1)
""", (JITA_STATION,))
now = time.time()
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, 'manufacturing', 0.05, ?)", (JITA_SYSTEM, now))
conn.execute("""
    INSERT INTO character_industry_jobs
    (job_id, character_id, activity_id, blueprint_type_id, blueprint_id, product_type_id, runs, status, start_date, end_date, facility_id, cost)
    VALUES (777001, 1001, 1, 100, 9001, 300, 1, 'delivered', '2026-08-15T00:00:00Z', '2026-08-15T01:00:00Z', ?, 200.0)
""", (JITA_STATION,))
# A real wallet SELL transaction for that same Widget, dated AFTER the job
# delivered -- built it, then sold 1 unit on the market for 900.0.
conn.execute("""
    INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id)
    VALUES (900001, '2026-08-16T00:00:00Z', 300, 1, 900.0, 0, ?)
""", (JITA_STATION,))
conn.commit()
conn.close()

import industry_calculator as ic
tmp_prices = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
tmp_prices.close()
with open(tmp_prices.name, "w") as f:
    json.dump({"built_at": now, "adjusted_price_by_type_id": {"400": 100.0}}, f)
ic.MARKET_PRICES_CACHE_PATH = tmp_prices.name

import station_trading as st
st.peek_full_hub_caches = lambda: {"Jita": {400: {"liquid": True, "sell": [{"price": 100.0, "location_id": JITA_STATION, "volume_remain": 99999}], "buy": []}}}

import manufactured_lots, matching, report

summary = manufactured_lots.sync_manufactured_lots("Jita")
assert summary["created"] == 1, summary
matching.run_matching()

# materials: 10 units of Widget Parts @ 100 = 1000.0, + install 200.0 = 1200.0 for 1 unit built
expected_build_cost = 1000.0 + 200.0

conn = db.get_connection()
cur = conn.cursor()
cur.execute("SELECT type_id, buy_transaction_id, sell_transaction_id, quantity, gross_profit, net_profit FROM flips WHERE type_id = 300")
flip_rows = cur.fetchall()
cur.execute("SELECT COUNT(*) FROM unmatched_sales WHERE type_id = 300")
unmatched_count = cur.fetchone()[0]
conn.close()

print("flips for Widget:", flip_rows)
print("unmatched_sales count for Widget:", unmatched_count)

assert unmatched_count == 0, "the sale should have matched the manufactured lot, not landed in unmatched_sales"
assert len(flip_rows) == 1, flip_rows
_, buy_txn_id, sell_txn_id, qty, gross_profit, net_profit = flip_rows[0]
assert buy_txn_id == -777001, buy_txn_id
assert sell_txn_id == 900001
assert qty == 1
expected_gross_profit = 900.0 - expected_build_cost
assert abs(gross_profit - expected_gross_profit) < 0.001, (gross_profit, expected_gross_profit)
print(f"OK: selling a self-built item now matches its real build cost via FIFO -- "
      f"gross_profit={gross_profit:.2f} (sold 900.0 - built for {expected_build_cost:.2f}), "
      f"NOT dumped into unmatched_sales with zero cost basis")

print()
print("ALL CASES PASSED")
