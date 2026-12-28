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
# Thirty materials, so the shopping list is longer than the window too.
for n in range(30):
    if n:
        conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (400 + n, f"Widget Parts {n}"))
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, ?, 10)", (400 + n,))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 1, 300, 1, NULL)")
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (60003760, 'Jita IV - Moon 4', 30000142, 0)")
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))
now = time.time()
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (30000142, 'manufacturing', 0.05, ?)", (now,))
# 30 owned blueprints. A different ME each, because copies at the same one are
# a single row: twenty the same, as this had, made a table of one.
for i in range(30):
    conn.execute("""
        INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
        VALUES (?, 1001, 100, 60003760, -1, ?, 0, -1)
    """, (9000 + i, i))
conn.commit()
conn.close()

import industry_calculator as ic
tmp_prices = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
tmp_prices.close()
with open(tmp_prices.name, "w") as f:
    json.dump({"built_at": now, "adjusted_price_by_type_id": {str(400 + n): 90.0 for n in range(30)}}, f)
ic.MARKET_PRICES_CACHE_PATH = tmp_prices.name

import station_trading as st
st.peek_full_hub_caches = lambda: {
    "Jita": {300: {"liquid": True, "sell": [{"price": 5000.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
             **{400 + n: {"liquid": True, "sell": [{"price": 100.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []}
                for n in range(30)}}
}
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

# The other hubs aren't in that snapshot, and would be asked for one by one.
import market_browser
market_browser.fetch_region_order_book = lambda region_id, type_id: []

import app as flaskapp

from werkzeug.serving import make_server
PORT = 5850
httpd = make_server("127.0.0.1", PORT, flaskapp.app, threaded=True)
server_thread = threading.Thread(target=httpd.serve_forever, daemon=True)
server_thread.start()
time.sleep(0.5)

from playwright.sync_api import sync_playwright
BASE = f"http://127.0.0.1:{PORT}"

# This file was written to look at a second, synced scrollbar pinned to the
# window, for a table too long and too wide for it. Nothing in it could fail.
# Since 2026-12-23 the list scrolls in a box of its own, and what has to stay
# put is what says which column is which and what to do with the ticked rows.
with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page(viewport={"width": 1100, "height": 600})
    page.goto(f"{BASE}/production?activity=opportunities&hub=Jita")
    box = page.locator("#view-table .scroller")
    assert box.evaluate("el => el.scrollHeight - el.clientHeight") > 200, "needs enough rows to scroll"

    def seen(selector):
        spot = page.locator(selector).first.bounding_box()
        return spot["y"] >= 0 and spot["y"] + spot["height"] <= 600

    kept = ("#production-tabs a", "#view-table thead th.name", ".actions .primary")
    before = {s: page.locator(s).first.bounding_box()["y"] for s in kept}
    box.evaluate("el => { el.scrollTop = el.scrollHeight; }")
    page.wait_for_timeout(100)
    assert not seen("#view-table tbody tr:nth-child(2)") or box.evaluate("el => el.scrollTop") > 0
    for selector in kept:
        assert seen(selector) and page.locator(selector).first.bounding_box()["y"] == before[selector], (
            f"{selector} moved when the list was scrolled")
    assert page.evaluate("scrollY") == 0 and page.evaluate(
        "document.documentElement.scrollHeight <= innerHeight"), "the page scrolled instead of the list"
    print("OK: the tabs, the column names and the button stay put while the list scrolls")

    # The total under a shopping list stays in view the same way.
    page.locator("#view-table tbody input[type=checkbox]").first.check()
    page.click(".actions .primary")
    page.wait_for_selector("#view-list")
    assert page.locator("#list-materials").evaluate("el => el.scrollHeight - el.clientHeight") > 200
    assert seen("#list-materials tr.totals td"), "the total is off the screen"
    print("OK: and so does the total of a shopping list")
    browser.close()

httpd.shutdown()
print("ALL CASES PASSED")
