import sys, types, tempfile, json, time, threading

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
# 20 owned instances of the SAME blueprint so the opportunities table has plenty of rows.
for i in range(20):
    conn.execute("""
        INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
        VALUES (?, 1001, 100, 60003760, -1, 0, 0, -1)
    """, (9000 + i,))
conn.commit()
conn.close()

import industry_calculator as ic
tmp_prices = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
tmp_prices.close()
with open(tmp_prices.name, "w") as f:
    json.dump({"built_at": now, "adjusted_price_by_type_id": {"400": 90.0}}, f)
ic.MARKET_PRICES_CACHE_PATH = tmp_prices.name

import station_trading as st
st.peek_full_hub_caches = lambda: {
    "Jita": {300: {"liquid": True, "sell": [{"price": 5000.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
             400: {"liquid": True, "sell": [{"price": 100.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []}}
}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

import app as flaskapp

from werkzeug.serving import make_server
PORT = 5850
httpd = make_server("127.0.0.1", PORT, flaskapp.app, threaded=True)
server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
server_thread.start()
time.sleep(0.5)

from playwright.sync_api import sync_playwright
BASE = f"http://127.0.0.1:{PORT}"

with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 900, "height": 700})
    page.goto(f"{BASE}/production?activity=opportunities&hub=Jita")
    page.wait_for_timeout(300)

    column = page.locator(".column").first
    col_box = column.bounding_box()
    print("column bounding box:", col_box)
    col_scrollwidth = column.evaluate("el => el.scrollWidth")
    col_clientwidth = column.evaluate("el => el.clientWidth")
    print(f"column scrollWidth={col_scrollwidth} clientWidth={col_clientwidth} overflowing={col_scrollwidth > col_clientwidth}")

    # Inspect the form's computed display (does the global `form { display: flex }` apply here?)
    form_el = page.locator("#shopping-list-form")
    print("form count:", form_el.count())
    if form_el.count():
        form_display = form_el.first.evaluate("el => getComputedStyle(el).display")
        print("shopping-list-form computed display:", form_display)
        # Is .column a direct child of this form?
        is_child = form_el.first.evaluate("el => el.querySelector(':scope > .column') !== null")
        print(".column is a direct child of #shopping-list-form:", is_child)


    bar = page.locator(".sticky-scrollbar").first
    doc_height = page.evaluate("() => document.documentElement.scrollHeight")
    print("document scrollHeight:", doc_height)

    for scroll_y in [0, 300, 600, 900, 1200, 1350, 1400, 1450, 1600, 1800, 2000, doc_height]:
        page.evaluate(f"() => window.scrollTo(0, {scroll_y})")
        page.wait_for_timeout(50)
        box = bar.bounding_box()
        actual_scroll_y = page.evaluate("() => window.scrollY")
        print(f"requested scrollY={scroll_y:>5} actual={actual_scroll_y:>7.1f} bar_box={box}")

    browser.close()

httpd.shutdown()
print("done")
