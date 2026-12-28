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

# Owned T1 BPO (quantity = -1) -- NOT yet invented/copied from.
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (8001, 1001, 100, ?, -1, 10, 20, -1)
""", (JITA_STATION,))

# T2 manufacturing recipe: blueprint 200 -> product 300, 1 unit/run
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (200, 1, 300, 1, NULL)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (200, 1, 400, 10)")

# Invention recipe: T1 blueprint 100 invents INTO T2 blueprint 200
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

print("=" * 70)
print("list_owned_bpos_with_invention_potential")
print("=" * 70)
bpos = ic.list_owned_bpos_with_invention_potential()
assert len(bpos) == 1, f"expected 1 owned BPO with invention potential, got {bpos}"
assert bpos[0]["type_id"] == 100
assert bpos[0]["item_id"] == 8001
print("OK:", bpos)

print("=" * 70)
print("scan_potential_inventions -- cache cold returns None")
print("=" * 70)
import station_trading as st
st.peek_full_hub_caches = lambda: None
assert ic.scan_potential_inventions("Jita") is None
print("OK: None when shared cache isn't warm")

print("=" * 70)
print("scan_potential_inventions -- full happy path")
print("=" * 70)
st.peek_full_hub_caches = lambda: {
    "Jita": {
        300: {"liquid": True, "sell": [{"price": 50000.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
        400: {"liquid": True, "sell": [{"price": 1200.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
        500: {"liquid": True, "sell": [{"price": 6000.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
    }
}
rows = ic.scan_potential_inventions("Jita")
assert rows is not None and len(rows) == 1, f"expected exactly 1 potential invention row, got {rows}"
row = rows[0]
print(row)

assert row["source_item_id"] == 8001
assert row["source_blueprint_type_id"] == 100
assert row["t2_blueprint_type_id"] == 200
assert row["product_type_id"] == 300
assert abs(row["chance"] - 0.34) < 1e-9
assert row["final_runs"] == 10
assert row["final_me"] == 2
assert row["final_te"] == 4

expected_material_cost_invention = 1 * 6000.0
expected_eiv_invention = 1 * 0.02 * 10 * 1000.0      # 2% of what the T2 item is made of
expected_install_invention = expected_eiv_invention * (0.02 + 0.0025 + 0.04)
expected_cost_per_success = (expected_material_cost_invention + expected_install_invention) / 0.34
assert abs(row["invention_cost"] - expected_cost_per_success) < 0.01, (row["invention_cost"], expected_cost_per_success)

expected_material_qty = 10  # max(10, ceil(10*10*0.98)) = 98 -- wait recompute below
# ME formula: required = max(runs, ceil(round(runs * base_qty * (1 - ME/100), 2)))
# runs=10, base_qty=10, ME=2 -> 10*10*0.98 = 98 -> ceil(98) = 98, max(10, 98) = 98
expected_material_qty = 98
expected_material_cost_mfg = expected_material_qty * 1200.0
assert abs(row["manufacturing_material_cost"] - expected_material_cost_mfg) < 0.01, (row["manufacturing_material_cost"], expected_material_cost_mfg)

expected_eiv_mfg = 10 * 10 * 1000.0  # runs * base_qty * adjusted_price
expected_install_mfg = expected_eiv_mfg * (0.05 + 0.0025 + 0.04)
assert abs(row["manufacturing_install_cost"] - expected_install_mfg) < 0.01, (row["manufacturing_install_cost"], expected_install_mfg)

expected_total_build_cost = expected_cost_per_success + expected_material_cost_mfg + expected_install_mfg
assert abs(row["total_build_cost"] - expected_total_build_cost) < 0.01, (row["total_build_cost"], expected_total_build_cost)

assert row["total_units_produced"] == 10  # 1 unit/run * 10 runs
expected_revenue = 10 * 50000.0
assert abs(row["revenue"] - expected_revenue) < 0.01

expected_margin = expected_revenue - expected_total_build_cost
assert abs(row["margin"] - expected_margin) < 0.01
assert row["invention_skill_gate"]["meets_requirements"] is True
assert row["manufacturing_skill_gate"]["meets_requirements"] is True
print(f"OK: total_build_cost={row['total_build_cost']:.2f} matches hand-computed {expected_total_build_cost:.2f}")
print(f"OK: margin={row['margin']:.2f} matches hand-computed {expected_margin:.2f}")

print("=" * 70)
print("scan_potential_inventions -- row skipped when invention material unpriced")
print("=" * 70)
st.peek_full_hub_caches = lambda: {
    "Jita": {
        300: {"liquid": True, "sell": [{"price": 50000.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
        400: {"liquid": True, "sell": [{"price": 1200.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
        # 500 (invention material) missing entirely
    }
}
rows2 = ic.scan_potential_inventions("Jita")
assert rows2 == [], f"expected the row to be skipped (invention material unpriceable), got {rows2}"
print("OK: row correctly omitted when the invention material can't be priced")

print("=" * 70)
print("scan_potential_inventions -- an illiquid product is KEPT and flagged (2026-12-11)")
print("=" * 70)
# THIS CASE USED TO ASSERT THE OPPOSITE. Until 2026-12-11 an illiquid
# product meant the candidate was dropped, and this test asserted that
# drop. The drop is gone: market_universe.is_liquid counts standing orders
# and ISK depth, so it measures what people are ASKING for rather than
# what anyone has BOUGHT -- it was screening demand on the wrong signal,
# silently, with no count and no reason anywhere on the page. A thin book
# is now a flag on the row, and sellability (traded history) decides where
# the row sits. See test_potential_inventions_sellability.py for the bands.
st.peek_full_hub_caches = lambda: {
    "Jita": {
        300: {"liquid": False, "sell": [{"price": 50000.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
        400: {"liquid": True, "sell": [{"price": 1200.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
        500: {"liquid": True, "sell": [{"price": 6000.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
    }
}
rows3 = ic.scan_potential_inventions("Jita")
assert len(rows3) == 1, f"expected the illiquid product to be KEPT now, got {rows3}"
assert rows3[0]["thin_order_book"] is True, (
    f"kept, but not flagged as thin: {rows3[0].get('thin_order_book')!r}. The row has to say its "
    "sell value may rest on a single stale order -- that is the honest version of what the old "
    "silent drop was gesturing at")
print("OK: illiquid product kept, flagged thin_order_book")

print("=" * 70)
print("scan_potential_inventions -- row skipped when there's NO order book at all")
print("=" * 70)
# Still a skip, deliberately: without a sell order there is no price to
# compute revenue from, and a margin is not optional the way a volume
# figure is. This asymmetry is what the 2026-12-11 change kept.
st.peek_full_hub_caches = lambda: {
    "Jita": {
        400: {"liquid": True, "sell": [{"price": 1200.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
        500: {"liquid": True, "sell": [{"price": 6000.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
    }
}
rows4 = ic.scan_potential_inventions("Jita")
assert rows4 == [], f"expected the row to be skipped (no order book for the product), got {rows4}"
print("OK: row correctly omitted when the product has no order book at this hub")

print()
print("ALL CASES PASSED")
