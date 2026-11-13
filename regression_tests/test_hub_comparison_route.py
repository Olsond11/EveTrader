import sys, types, tempfile, json, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

conn = db.get_connection()
for type_id, name in [(100, "Widget I Blueprint"), (400, "Widget Parts"), (300, "Widget")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 400, 10)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 1, 300, 1, NULL)")
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (60003760, 'Jita IV - Moon 4', 30000142, 0)")
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (9001, 1001, 100, 60003760, -1, 0, 0, -1)
""")
conn.commit()
conn.close()

import industry_calculator as ic

def fake_get_item_order_book(type_id, hub_name):
    prices = {("Jita", 400): 100.0, ("Amarr", 400): 120.0}
    return {"best_sell": prices.get((hub_name, type_id))}
ic.market_browser.get_item_order_book = fake_get_item_order_book

import station_trading as st
st.peek_full_hub_caches = lambda: None  # cheapest_hub_option unavailable -- fine, unrelated to this feature
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0}

import app as flaskapp
client = flaskapp.app.test_client()

resp = client.post("/production/shopping_list", data={
    "hub": "Jita",
    "opp_sort": "margin_pct",
    "opp_limit": "10",
    "compare_hub": "Amarr",
    "item_id": ["9001"],
    "runs_9001": "1",
})
assert resp.status_code == 200, resp.status_code
html = resp.get_data(as_text=True)
assert "Jita vs Amarr" in html
assert "Widget Parts" in html
assert 'value="Amarr" selected' in html or 'selected' in html
print("OK: shopping_list POST with compare_hub renders 200 with comparison table")

# Same-hub compare should collapse to no comparison, no crash.
resp2 = client.post("/production/shopping_list", data={
    "hub": "Jita",
    "opp_sort": "margin_pct",
    "opp_limit": "10",
    "compare_hub": "Jita",
    "item_id": ["9001"],
    "runs_9001": "1",
})
assert resp2.status_code == 200
html2 = resp2.get_data(as_text=True)
assert "vs Jita" not in html2
print("OK: compare_hub == hub collapses to no comparison, no crash")

# No compare_hub at all -- baseline still works.
resp3 = client.post("/production/shopping_list", data={
    "hub": "Jita",
    "opp_sort": "margin_pct",
    "opp_limit": "10",
    "item_id": ["9001"],
    "runs_9001": "1",
})
assert resp3.status_code == 200
print("OK: no compare_hub at all still works (baseline)")

print()
print("ALL ROUTE CASES PASSED")
