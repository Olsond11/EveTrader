import sys, types, tempfile, json, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

conn = db.get_connection()
for type_id, name in [(100, "Photon Microprocessor Blueprint"), (400, "Widget Parts"), (300, "Photon Microprocessor")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 400, 10)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 1, 300, 1, NULL)")
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (60003760, 'Jita IV - Moon 4', 30000142, 0)")
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))
now = time.time()
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (30000142, 'manufacturing', 0.05, ?)", (now,))
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (30000142, 'invention', 0.02, ?)", (now,))
# The bug case: a BPC (quantity=-2) with runs=-1 -- ESI's real "unlimited
# runs" edge case (e.g. some event/tournament-prize copies never expire).
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (9002, 1001, 100, 60003760, -2, 0, 0, -1)
""")
conn.commit()
conn.close()

import industry_calculator as ic

tmp_prices = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
tmp_prices.close()
with open(tmp_prices.name, "w") as f:
    json.dump({"built_at": time.time(), "adjusted_price_by_type_id": {"400": 90.0}}, f)
ic.MARKET_PRICES_CACHE_PATH = tmp_prices.name

print("=" * 70)
print("list_owned_blueprints_for_activity -- runs_unlimited flag")
print("=" * 70)
owned = ic.list_owned_blueprints_for_activity(ic.MANUFACTURING_ACTIVITY_ID)
assert len(owned) == 1
bp = owned[0]
assert bp["is_bpo"] is False, "quantity=-2 must still be classified as a BPC, not a BPO"
assert bp["runs"] == -1
assert bp["runs_unlimited"] is True
print("OK:", bp)

print("=" * 70)
print("scan_manufacturing_opportunities -- runs_available is None, not -1")
print("=" * 70)
def fake_get_item_order_book(type_id, hub_name):
    price = {400: 100.0, 300: 5000.0}.get(type_id)
    sell_orders = [] if price is None else [{"price": price, "location_id": 60003760, "volume_remain": 99999}]
    return {"best_sell": price, "sell_orders": sell_orders, "buy_orders": []}
ic.market_browser.get_item_order_book = fake_get_item_order_book

import station_trading as st
st.peek_full_hub_caches = lambda: {
    "Jita": {300: {"liquid": True, "sell": [{"price": 5000.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
             400: {"liquid": True, "sell": [{"price": 100.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []}}
}
opps = ic.scan_manufacturing_opportunities("Jita")
assert len(opps) == 1
row = opps[0]
assert row["is_bpo"] is False
assert row["runs_available"] is None, f"expected None (unlimited), got {row['runs_available']!r}"
print("OK:", {k: row[k] for k in ("is_bpo", "runs_available")})

print("=" * 70)
print("get_shopping_list -- no false runs_exceed_available flag")
print("=" * 70)
sl = ic.get_shopping_list([9002], "Jita", runs_by_item_id={9002: 500})
assert sl is not None
bp_entry = sl["blueprints"][0]
assert bp_entry["runs_available"] is None
assert bp_entry["runs_exceed_available"] is False, "an unlimited-runs BPC must never be flagged as exceeding available runs"
print("OK:", bp_entry)

print("=" * 70)
print("get_invention_job -- no false attempts_exceed_available_runs flag")
print("=" * 70)
conn = db.get_connection()
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 8, 200, 10, 0.34)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 8, 400, 1)")
conn.execute("INSERT INTO items (type_id, name) VALUES (200, 'Photon Microprocessor Blueprint II')")
conn.commit()
conn.close()
job = ic.get_invention_job(9002, 50, "Jita")
assert job is not None
assert job["bpc_runs_available"] == -1
assert job["attempts_exceed_available_runs"] is False, "an unlimited-runs BPC must never be flagged as exceeding available runs"
print("OK:", {k: job[k] for k in ("bpc_runs_available", "attempts_exceed_available_runs")})

print()
print("ALL CASES PASSED")
