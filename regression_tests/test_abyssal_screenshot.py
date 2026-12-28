import sys, types, tempfile, json, time, threading
import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False); scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()
conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (60003760, 'Jita IV - Moon 4', 30000142, 0)")
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))
for type_id, name in [(100, "Widget I Blueprint"), (400, "Widget Parts"), (300, "Widget")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 400, 10)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 1, 300, 1, NULL)")
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) VALUES (9001, 1001, 100, 60003760, -1, 0, 0, -1)")
now = time.time()
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (30000142, 'manufacturing', 0.05, ?)", (now,))
conn.commit(); conn.close()

import industry_calculator as ic
tmp_prices = tempfile.NamedTemporaryFile(suffix=".json", delete=False); tmp_prices.close()
with open(tmp_prices.name, "w") as f:
    json.dump({"built_at": now, "adjusted_price_by_type_id": {"400": 100.0}}, f)
ic.MARKET_PRICES_CACHE_PATH = tmp_prices.name
import station_trading as st
st.peek_full_hub_caches = lambda: {"Jita": {300: {"liquid": True, "sell": [{"price": 5000.0}], "buy": []}, 400: {"liquid": True, "sell": [{"price": 100.0}], "buy": []}}}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

import app as flaskapp
from werkzeug.serving import make_server
PORT = 5851
httpd = make_server("127.0.0.1", PORT, flaskapp.app, threaded=True)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
time.sleep(0.5)

from playwright.sync_api import sync_playwright
with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 1100, "height": 500})
    page.goto(f"http://127.0.0.1:{PORT}/production?activity=opportunities&hub=Jita")
    page.wait_for_timeout(200)
    page.click(".menu.options summary")      # under Options since 2026-12-23
    checkbox = page.locator('input[name="exclude_abyssal_blueprints"]')
    print("checkbox visible:", checkbox.is_visible())
    print("checkbox checked:", checkbox.is_checked())
    page.screenshot(path="/tmp/abyssal_checkbox.png")
    browser.close()
httpd.shutdown()
print("done")
