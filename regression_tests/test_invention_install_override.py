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
for type_id, name in [
    (100, "Widget I Blueprint"), (200, "Widget II Blueprint"),
    (300, "Widget II"), (400, "Widget Parts"), (500, "Datacore - Widgetry"),
]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))

conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, ?, 0)",
             (JITA_STATION, "Jita IV - Moon 4 - Caldari Navy Assembly Plant", JITA_SYSTEM))

conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (8001, 1001, 100, ?, -1, 10, 20, -1)
""", (JITA_STATION,))

conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (200, 1, 300, 1, NULL)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (200, 1, 400, 10)")

conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 8, 200, 10, 0.34)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 8, 500, 1)")

now = time.time()
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, 'manufacturing', 0.05, ?)", (JITA_SYSTEM, now))
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, 'invention', 0.02, ?)", (JITA_SYSTEM, now))
conn.commit()
conn.close()

import industry_calculator as ic

tmp_prices = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
tmp_prices.close()
with open(tmp_prices.name, "w") as f:
    json.dump({"built_at": now, "adjusted_price_by_type_id": {"400": 1000.0, "500": 5000.0}}, f)
ic.MARKET_PRICES_CACHE_PATH = tmp_prices.name

import station_trading as st
st.peek_full_hub_caches = lambda: {
    "Jita": {
        300: {"liquid": True, "sell": [{"price": 50000.0, "location_id": JITA_STATION, "volume_remain": 99999}], "buy": []},
        400: {"liquid": True, "sell": [{"price": 1200.0, "location_id": JITA_STATION, "volume_remain": 99999}], "buy": []},
        500: {"liquid": True, "sell": [{"price": 6000.0, "location_id": JITA_STATION, "volume_remain": 99999}], "buy": []},
    }
}

hub_caches_dict = st.peek_full_hub_caches()

print("=" * 70)
print("get_invention_amortization -- no override (baseline)")
print("=" * 70)
baseline = ic.get_invention_amortization(200, "Jita", JITA_SYSTEM, hub_caches=hub_caches_dict)
assert baseline["invention_install_cost_is_override"] is False
expected_install = 1 * 0.02 * 10 * 1000.0 * (0.02 + 0.0025 + 0.04)   # 2% of what the T2 item is made of
assert abs(baseline["install_cost_per_attempt"] - expected_install) < 0.01, baseline
print("OK:", baseline["install_cost_per_attempt"], "~=", expected_install)

print("=" * 70)
print("get_invention_amortization -- WITH override")
print("=" * 70)
overridden = ic.get_invention_amortization(200, "Jita", JITA_SYSTEM, hub_caches=hub_caches_dict, install_cost_override=999.0)
assert overridden["invention_install_cost_is_override"] is True
assert overridden["install_cost_per_attempt"] == 999.0
assert overridden["invention_cost_is_unknown"] is False
expected_material_cost = 1 * 6000.0
expected_cost_per_success = (expected_material_cost + 999.0) / 0.34
assert abs(overridden["cost_per_expected_success"] - expected_cost_per_success) < 0.01, overridden
print("OK: cost_per_expected_success with override =", overridden["cost_per_expected_success"],
      "~=", expected_cost_per_success)

print("=" * 70)
print("get_invention_amortization -- override bypasses invention_cost_is_unknown even with no cost index")
print("=" * 70)
import esi_client
esi_client.fetch_industry_cost_indices = lambda: []
conn = db.get_connection()
conn.execute("DELETE FROM industry_cost_indices WHERE activity_name = 'invention'")
conn.commit()
conn.close()
no_index_no_override = ic.get_invention_amortization(200, "Jita", JITA_SYSTEM, hub_caches=hub_caches_dict)
assert no_index_no_override["invention_cost_is_unknown"] is True, no_index_no_override
no_index_with_override = ic.get_invention_amortization(200, "Jita", JITA_SYSTEM, hub_caches=hub_caches_dict, install_cost_override=500.0)
assert no_index_with_override["invention_cost_is_unknown"] is False, no_index_with_override
assert no_index_with_override["install_cost_per_attempt"] == 500.0
print("OK: an override rescues a row whose install-cost estimate can't be resolved at all")
# restore BOTH cost index rows for the rest of this test -- sync_industry_cost_indices
# (triggered by get_cost_index's auto-refresh when the invention row above was
# deleted) does a full DELETE FROM industry_cost_indices before re-inserting
# whatever esi_client.fetch_industry_cost_indices returns (mocked to [] above),
# which wipes the manufacturing row too, not just the invention one.
now2 = time.time()
conn = db.get_connection()
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, 'manufacturing', 0.05, ?)", (JITA_SYSTEM, now2))
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, 'invention', 0.02, ?)", (JITA_SYSTEM, now2))
conn.commit()
conn.close()

print("=" * 70)
print("scan_potential_inventions -- no overrides (baseline row)")
print("=" * 70)
rows_baseline = ic.scan_potential_inventions("Jita")
assert len(rows_baseline) == 1
row_b = rows_baseline[0]
assert row_b["invention_install_cost_is_override"] is False
print("OK: baseline invention_cost =", row_b["invention_cost"])

print("=" * 70)
print("scan_potential_inventions -- WITH per-row install_cost_overrides")
print("=" * 70)
rows_override = ic.scan_potential_inventions("Jita", install_cost_overrides={100: 999.0})
assert len(rows_override) == 1
row_o = rows_override[0]
assert row_o["invention_install_cost_is_override"] is True
expected_invention_cost = (6000.0 + 999.0) / 0.34
assert abs(row_o["invention_cost"] - expected_invention_cost) < 0.01, row_o
expected_total = expected_invention_cost + row_b["manufacturing_material_cost"] + row_b["manufacturing_install_cost"]
assert abs(row_o["total_build_cost"] - expected_total) < 0.01, (row_o["total_build_cost"], expected_total)
assert row_o["invention_cost"] != row_b["invention_cost"]
print("OK: override row's invention_cost/total_build_cost differ from baseline as expected")

print("=" * 70)
print("scan_potential_inventions -- override keyed by an UNOWNED type_id is a no-op")
print("=" * 70)
rows_irrelevant = ic.scan_potential_inventions("Jita", install_cost_overrides={99999: 1.0})
assert len(rows_irrelevant) == 1
assert rows_irrelevant[0]["invention_install_cost_is_override"] is False
assert abs(rows_irrelevant[0]["invention_cost"] - row_b["invention_cost"]) < 0.01
print("OK: an override for a type_id not present among owned BPOs doesn't affect anything")

print()
print("ALL CASES PASSED")
