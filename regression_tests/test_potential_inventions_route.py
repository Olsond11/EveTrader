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
        300: {"liquid": True, "sell": [{"price": 50000.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
        400: {"liquid": True, "sell": [{"price": 1200.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
        500: {"liquid": True, "sell": [{"price": 6000.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
    }
}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

import app as flaskapp
client = flaskapp.app.test_client()

# Populated state
resp = client.get("/production?activity=potential_inventions&hub=Jita")
assert resp.status_code == 200, resp.status_code
html = resp.get_data(as_text=True)
assert "Widget I Blueprint" in html
assert "Widget II Blueprint" in html
assert "Potential inventions" in html
print("OK: populated potential_inventions route renders 200 with expected content")

# Cold-cache state
st.peek_full_hub_caches = lambda: None
resp2 = client.get("/production?activity=potential_inventions&hub=Jita")
assert resp2.status_code == 200
html2 = resp2.get_data(as_text=True)
assert "Market prices haven't been loaded yet" in html2
print("OK: cold-cache potential_inventions route renders 200 with warm-cache prompt")

# Empty (no candidates) state
st.peek_full_hub_caches = lambda: {"Jita": {}}
resp3 = client.get("/production?activity=potential_inventions&hub=Jita")
assert resp3.status_code == 200
html3 = resp3.get_data(as_text=True)
assert "Nothing you own can be invented from and priced at Jita" in html3
print("OK: empty-candidates potential_inventions route renders 200 with empty message")

print()
print("ALL ROUTE CASES PASSED")
