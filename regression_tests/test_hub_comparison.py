import sys, types, tempfile, json, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

conn = db.get_connection()
for type_id, name in [(100, "Widget I Blueprint"), (400, "Widget Parts"), (401, "Widget Bolts")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 400, 10)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 401, 5)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 1, 300, 1, NULL)")
conn.execute("INSERT INTO items (type_id, name) VALUES (300, 'Widget')")
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (60003760, 'Jita IV - Moon 4', 30000142, 0)")
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (9001, 1001, 100, 60003760, -1, 0, 0, -1)
""")
# Give some cost-basis stock of material 401 (5 units @ 10 ISK) so we can prove
# cost-basis-first stays hub-independent.
conn.execute("""
    INSERT INTO transactions (transaction_id, type_id, quantity, unit_price, is_buy, date, location_id)
    VALUES (1, 401, 5, 10.0, 1, '2026-01-01T00:00:00Z', 60003760)
""")
conn.execute("""
    INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date)
    VALUES (401, 1, 5, 10.0, '2026-01-01T00:00:00Z')
""")
conn.execute("""
    INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity)
    VALUES (77001, 1001, 401, 60003760, 'Hangar', 'station', 5)
""")
conn.commit()
conn.close()

import industry_calculator as ic

# Stub market_browser.get_item_order_book so price_materials' live-fetch
# path (hub_caches=None, what get_shopping_list/price_materials_at_hubs use)
# returns different prices per hub without hitting real ESI.
#
# 2026-08-30: industry_calculator now filters sell_orders down to just
# each hub's own trade-hub station (location_id) and walks volume_remain
# to fill the needed quantity, rather than reading best_sell directly --
# this fake needs to return that shape (with plenty of volume_remain, so
# these tests' hand-computed totals still assume a single price tier).
JITA_STATION = 60003760
AMARR_STATION = 60008494
HUB_STATION = {"Jita": JITA_STATION, "Amarr": AMARR_STATION}
def fake_get_item_order_book(type_id, hub_name):
    prices = {
        ("Jita", 400): 100.0,
        ("Amarr", 400): 120.0,
        ("Jita", 401): 50.0,
        ("Amarr", 401): 40.0,
    }
    price = prices.get((hub_name, type_id))
    sell_orders = [] if price is None else [
        {"price": price, "location_id": HUB_STATION[hub_name], "volume_remain": 99999}
    ]
    return {"best_sell": price, "sell_orders": sell_orders, "buy_orders": []}
ic.market_browser.get_item_order_book = fake_get_item_order_book

print("=" * 70)
print("price_materials_at_hubs -- direct")
print("=" * 70)
requirements = [
    {"type_id": 400, "name": "Widget Parts", "quantity": 100, "base_quantity": 100},
    {"type_id": 401, "name": "Widget Bolts", "quantity": 50, "base_quantity": 50},
]
result = ic.price_materials_at_hubs(requirements, "Jita", "Amarr")
print(result)
assert result["hub_a"] == "Jita" and result["hub_b"] == "Amarr"
by_type = {li["type_id"]: li for li in result["line_items"]}

# Material 400: fully from market (no cost basis) -- Jita 100 ISK x100=10000, Amarr 120x100=12000
li400 = by_type[400]
assert li400["qty_from_cost_basis"] == 0
assert abs(li400["line_cost_a"] - 10000.0) < 0.01
assert abs(li400["line_cost_b"] - 12000.0) < 0.01
assert li400["cheaper_hub"] == "a"

# Material 401: 5 units from cost basis @10 = 50, remaining 45 from market.
# Jita 50x45=2250 -> total 2300; Amarr 40x45=1800 -> total 1850. Amarr cheaper.
li401 = by_type[401]
assert li401["qty_from_cost_basis"] == 5
assert abs(li401["cost_basis_unit_cost"] - 10.0) < 0.01
assert abs(li401["line_cost_a"] - (50.0 + 45*50.0)) < 0.01
assert abs(li401["line_cost_b"] - (50.0 + 45*40.0)) < 0.01
assert li401["cheaper_hub"] == "b"

expected_total_a = li400["line_cost_a"] + li401["line_cost_a"]
expected_total_b = li400["line_cost_b"] + li401["line_cost_b"]
assert abs(result["total_cost_a"] - expected_total_a) < 0.01
assert abs(result["total_cost_b"] - expected_total_b) < 0.01
print(f"OK: total_a={result['total_cost_a']:.2f} total_b={result['total_cost_b']:.2f}, per-line cheaper_hub correct")

print("=" * 70)
print("get_shopping_list -- compare_hub wired through")
print("=" * 70)
sl = ic.get_shopping_list([9001], "Jita", compare_hub="Amarr")
assert sl is not None
assert sl["hub_comparison"] is not None
assert sl["hub_comparison"]["hub_a"] == "Jita"
assert sl["hub_comparison"]["hub_b"] == "Amarr"
print("OK: hub_comparison present when compare_hub given")

print("=" * 70)
print("get_shopping_list -- compare_hub omitted / same as hub_name -> no comparison")
print("=" * 70)
sl2 = ic.get_shopping_list([9001], "Jita")
assert sl2["hub_comparison"] is None
sl3 = ic.get_shopping_list([9001], "Jita", compare_hub="Jita")
assert sl3["hub_comparison"] is None
print("OK: hub_comparison is None when compare_hub is omitted or equals hub_name")

print()
print("ALL CASES PASSED")
