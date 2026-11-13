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

for type_id, name in [(200, "Vedmak Blueprint"), (401, "Ship Parts"), (301, "Vedmak")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (200, 1, 401, 10)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (200, 1, 301, 1, NULL)")
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (9002, 1001, 200, ?, -2, 0, 0, 5)
""", (JITA_STATION,))

now = time.time()
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, 'manufacturing', 0.05, ?)", (JITA_SYSTEM, now))
conn.commit()
conn.close()

import industry_calculator as ic
tmp_prices = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
tmp_prices.close()
with open(tmp_prices.name, "w") as f:
    json.dump({"built_at": now, "adjusted_price_by_type_id": {"400": 100.0, "401": 100.0}}, f)
ic.MARKET_PRICES_CACHE_PATH = tmp_prices.name

import station_trading as st
st.peek_full_hub_caches = lambda: {
    "Jita": {
        300: {"liquid": True, "sell": [{"price": 5000.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
        301: {"liquid": True, "sell": [{"price": 500000.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
        400: {"liquid": True, "sell": [{"price": 100.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
        401: {"liquid": True, "sell": [{"price": 100.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
    }
}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

import app as flaskapp
client = flaskapp.app.test_client()

# 1. Default state: unchecked, both blueprints show up everywhere relevant.
resp = client.get("/production?activity=opportunities&hub=Jita")
html = resp.get_data(as_text=True)
assert "Widget I Blueprint" in html and "Vedmak Blueprint" in html
assert 'name="exclude_abyssal_blueprints"' in html
assert 'checked' not in html.split('name="exclude_abyssal_blueprints"')[1].split('>')[0]
print("OK: default state is unchecked, both blueprints visible on Opportunities")

resp_manu = client.get("/production?activity=manufacturing&hub=Jita")
html_manu = resp_manu.get_data(as_text=True)
assert "Widget I Blueprint" in html_manu and "Vedmak Blueprint" in html_manu
print("OK: default state shows both blueprints in the Manufacture dropdown")

# 2. Toggle it on via the settings route -- should persist and redirect
#    back to the Opportunities tab (Referer-based redirect).
resp_toggle = client.post(
    "/settings/exclude_abyssal_blueprints",
    data={"exclude_abyssal_blueprints": "on"},
    headers={"Referer": "http://localhost/production?activity=opportunities&hub=Jita"},
)
assert resp_toggle.status_code == 302, resp_toggle.status_code
assert resp_toggle.headers["Location"] == "http://localhost/production?activity=opportunities&hub=Jita", resp_toggle.headers["Location"]
print("OK: toggling on redirects back to the exact page it was submitted from")

assert db.get_setting("exclude_abyssal_blueprints") == "1"
print("OK: setting persisted to app_settings")

# 3. Now Vedmak should be gone everywhere, Widget still there, and the
#    checkbox should render checked.
resp2 = client.get("/production?activity=opportunities&hub=Jita")
html2 = resp2.get_data(as_text=True)
assert "Widget I Blueprint" in html2
assert "Vedmak Blueprint" not in html2
assert 'checked' in html2.split('name="exclude_abyssal_blueprints"')[1].split('>')[0]
print("OK: Vedmak excluded from Opportunities, checkbox shows checked")

resp2_manu = client.get("/production?activity=manufacturing&hub=Jita")
html2_manu = resp2_manu.get_data(as_text=True)
assert "Widget I Blueprint" in html2_manu
assert "Vedmak Blueprint" not in html2_manu
print("OK: Vedmak excluded from the Manufacture dropdown too")

# 4. Toggle back off -- Vedmak reappears.
resp_toggle_off = client.post(
    "/settings/exclude_abyssal_blueprints",
    data={},  # unchecked checkbox = field absent from form data
    headers={"Referer": "http://localhost/production?activity=manufacturing&hub=Jita"},
)
assert resp_toggle_off.status_code == 302
assert db.get_setting("exclude_abyssal_blueprints") == "0"
resp3 = client.get("/production?activity=opportunities&hub=Jita")
html3 = resp3.get_data(as_text=True)
assert "Vedmak Blueprint" in html3
print("OK: toggling off restores Vedmak everywhere")

# 5. Bogus/unsafe Referer falls back to a bare /production redirect.
resp_bad_referer = client.post(
    "/settings/exclude_abyssal_blueprints",
    data={"exclude_abyssal_blueprints": "on"},
    headers={"Referer": "http://evil.example.com/whatever"},
)
assert resp_bad_referer.status_code == 302
assert resp_bad_referer.headers["Location"] in ("http://localhost/production", "/production"), resp_bad_referer.headers["Location"]
print("OK: an unsafe/foreign Referer falls back to a bare /production redirect")

print()
print("ALL CASES PASSED")
