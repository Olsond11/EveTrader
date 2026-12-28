import sys, types, tempfile, json, time, os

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
# items
for type_id, name in [
    (100, "Widget I Blueprint"), (200, "Widget II Blueprint"),
    (300, "Widget II"), (400, "Widget Parts"), (500, "Datacore - Widgetry"),
]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))

conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, ?, 0)",
             (JITA_STATION, "Jita IV - Moon 4 - Caldari Navy Assembly Plant", JITA_SYSTEM))

conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))

# owned T2 BPC (invented item), ME=2 (matches invention's base ME), 10 runs remaining
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (9001, 1001, 200, ?, -2, 2, 4, 10)
""", (JITA_STATION,))

# T2 manufacturing recipe: blueprint 200 -> product 300, 1 unit/run
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (200, 1, 300, 1, NULL)")
# T2 manufacturing materials: 10x material 400 per run (base)
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (200, 1, 400, 10)")

# Invention recipe: T1 blueprint 100 invents INTO T2 blueprint 200, base_chance 0.34, yields 10-run BPC
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 8, 200, 10, 0.34)")
# Invention materials: 1x datacore (500) per attempt
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 8, 500, 1)")

now = time.time()
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, 'manufacturing', 0.05, ?)", (JITA_SYSTEM, now))
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, 'invention', 0.02, ?)", (JITA_SYSTEM, now))
conn.commit()
conn.close()

import industry_calculator as ic

# Adjusted-price cache (EIV pricing) -- redirect to a scratch file so we
# never touch the real project's market_prices_cache.json, and so the
# test controls exactly what's "priced" without any network call.
tmp_prices = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
tmp_prices.close()
with open(tmp_prices.name, "w") as f:
    json.dump({"built_at": now, "adjusted_price_by_type_id": {"400": 1000.0, "500": 5000.0}}, f)
ic.MARKET_PRICES_CACHE_PATH = tmp_prices.name

# Live market-fallback pricing (price_materials' non-hub_caches path) --
# stub instead of hitting real ESI.
#
# 2026-08-30: industry_calculator now filters sell_orders down to just
# the hub's own trade-hub station and walks volume_remain to fill the
# needed quantity -- this fake needs that shape, not just best_sell.
def fake_get_item_order_book(type_id, hub_name):
    prices = {400: 1200.0, 500: 6000.0, 300: 50000.0}
    price = prices.get(type_id)
    sell_orders = [] if price is None else [
        {"price": price, "location_id": JITA_STATION, "volume_remain": 99999}
    ]
    return {"best_sell": price, "sell_orders": sell_orders, "buy_orders": []}
ic.market_browser.get_item_order_book = fake_get_item_order_book

print("=" * 70)
print("get_invention_amortization")
print("=" * 70)
amort = ic.get_invention_amortization(200, "Jita", JITA_SYSTEM)
assert amort is not None, "expected an amortization result -- blueprint 200 IS invented"
print(amort)
assert amort["inventor_blueprint_type_id"] == 100
assert abs(amort["chance"] - 0.34) < 1e-9
assert amort["final_runs"] == 10
expected_material_cost = 1 * 6000.0  # 1 datacore @ market 6000
expected_eiv = 1 * 0.02 * 10 * 1000.0 # attempts(1) * 2% of the T2 item's materials (10 x type 400)
expected_install = expected_eiv * (0.02 + 0.0025 + 0.04)
expected_cost_per_success = (expected_material_cost + expected_install) / 0.34
expected_cost_per_run = expected_cost_per_success / 10
assert abs(amort["material_cost_per_attempt"] - expected_material_cost) < 0.01
assert abs(amort["install_cost_per_attempt"] - expected_install) < 0.01
assert abs(amort["cost_per_expected_success"] - expected_cost_per_success) < 0.01
assert abs(amort["cost_per_run"] - expected_cost_per_run) < 0.01
assert amort["invention_cost_is_unknown"] is False
print(f"OK: cost_per_run={amort['cost_per_run']:.4f} matches hand-computed {expected_cost_per_run:.4f}")

print("=" * 70)
print("_find_inventor_blueprint_type_id -- negative case (T1 item, not invented)")
print("=" * 70)
assert ic._find_inventor_blueprint_type_id(100) is None, "T1 blueprint 100 is not ITSELF produced via invention"
assert ic.get_invention_amortization(100, "Jita", JITA_SYSTEM) is None
print("OK: a non-invented blueprint (100) returns None -- nothing to amortize")

print("=" * 70)
print("get_build_vs_buy -- invention cost folded into build_cost")
print("=" * 70)
result = ic.get_build_vs_buy(9001, 1, "Jita")
assert result is not None
print({k: v for k, v in result.items() if k not in ("material_line_items", "install_cost_breakdown", "invention_amortization", "skill_gate")})

expected_material_qty = 10  # max(1, ceil(1*10*0.98)) = 10
expected_t2_material_cost = expected_material_qty * 1200.0
expected_t2_eiv = 1 * 10 * 1000.0
expected_t2_install = expected_t2_eiv * (0.05 + 0.0025 + 0.04)
assert abs(result["material_cost"] - expected_t2_material_cost) < 0.01
assert abs(result["install_cost"] - expected_t2_install) < 0.01
assert result["is_invented"] is True
assert result["invention_cost_is_unknown"] is False
assert abs(result["invention_cost"] - expected_cost_per_run) < 0.01, (
    f"expected invention_cost ~= cost_per_run*runs(1) = {expected_cost_per_run}, got {result['invention_cost']}"
)
expected_build_cost = expected_t2_material_cost + expected_t2_install + expected_cost_per_run
assert abs(result["build_cost"] - expected_build_cost) < 0.01, (
    f"build_cost should be material+install+invention = {expected_build_cost}, got {result['build_cost']}"
)
print(f"OK: build_cost={result['build_cost']:.2f} = material({result['material_cost']:.2f}) "
      f"+ install({result['install_cost']:.2f}) + invention({result['invention_cost']:.2f})")

# Sanity: build_cost WITHOUT the invention-cost fix would have been
# material_cost + install_cost only -- confirm the fix actually changes
# the number (i.e. this isn't accidentally a no-op).
old_style_build_cost = result["material_cost"] + result["install_cost"]
assert result["build_cost"] > old_style_build_cost + 1.0, (
    "invention cost should make build_cost meaningfully HIGHER than the old material+install-only figure"
)
print(f"OK: build_cost ({result['build_cost']:.2f}) is meaningfully higher than the old "
      f"material+install-only figure ({old_style_build_cost:.2f}) -- confirms the fix has real effect")

print("=" * 70)
print("scan_manufacturing_opportunities -- invention cost folded + row not silently mispriced")
print("=" * 70)
import station_trading as st
st.peek_full_hub_caches = lambda: {
    "Jita": {
        300: {"liquid": True, "sell": [{"price": 50000.0, "location_id": JITA_STATION, "volume_remain": 99999}], "buy": []},
        400: {"liquid": True, "sell": [{"price": 1200.0, "location_id": JITA_STATION, "volume_remain": 99999}], "buy": []},
        500: {"liquid": True, "sell": [{"price": 6000.0, "location_id": JITA_STATION, "volume_remain": 99999}], "buy": []},
    }
}
opps = ic.scan_manufacturing_opportunities("Jita")
assert opps is not None and len(opps) == 1, f"expected exactly 1 opportunity row, got {opps}"
row = opps[0]
print(row)
assert row["is_invented"] is True
assert abs(row["invention_cost"] - expected_cost_per_run) < 0.01
assert abs(row["build_cost"] - (row["material_cost"] + row["install_cost"] + row["invention_cost"])) < 0.01
print("OK: opportunities row includes is_invented + invention_cost, folded correctly into build_cost")

print("=" * 70)
print("scan_manufacturing_opportunities -- row is SKIPPED (not silently zeroed) when invention install cost can't be priced")
print("=" * 70)
# Remove the invention cost index -- estimate_install_cost for the
# invention job will now return None (unresolvable), which should drop
# the row entirely rather than showing it with invention cost = 0.
# get_cost_index's staleness check will try to auto-refresh from ESI when
# it finds nothing cached -- stub that refresh to simulate "genuinely no
# cost index on record" (an empty ESI response) rather than letting a
# real network call happen in this test.
ic.esi_client.fetch_industry_cost_indices = lambda: []
conn = db.get_connection()
conn.execute("DELETE FROM industry_cost_indices WHERE activity_name = 'invention'")
conn.commit()
conn.close()
opps2 = ic.scan_manufacturing_opportunities("Jita")
assert opps2 == [], f"expected the row to be skipped entirely (unresolvable invention cost), got {opps2}"
print("OK: row is correctly OMITTED (not shown with a fake $0 invention cost) when the invention job can't be priced")

print()
print("ALL CASES PASSED")
