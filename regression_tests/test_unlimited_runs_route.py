import sys, types, tempfile, json, time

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
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (9002, 1001, 100, 60003760, -2, 0, 0, -1)
""")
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

# NO LIVE ESI FROM THE TEST SUITE (2026-10-30). The shared hub snapshot
# above covers the pooled path, but the SINGLE-ITEM path
# (market_browser.get_item_order_book) is a separate, live per-item
# fetch, and nothing here was stubbing it -- so running the suite hit
# CCP's API for real. Here that is refused and the test flakes on the
# timing of the refusal; on the maintainer's machine it succeeds, which makes the
# suite slow, non-deterministic and a source of load he gets nothing
# for. An empty book is the same answer the failed fetch produced.
def _no_live_order_book(type_id, hub_name):
    return {"sell_orders": [], "buy_orders": [], "best_sell": None,
            "best_buy": None, "spread": None, "spread_pct": None}


import market_browser as _market_browser
_market_browser.get_item_order_book = _no_live_order_book
ic.market_browser.get_item_order_book = _no_live_order_book

import app as flaskapp
client = flaskapp.app.test_client()

# 1. Opportunities tab -- this is the exact page from the screenshot.
resp = client.get("/production?activity=opportunities&hub=Jita")
assert resp.status_code == 200
html = resp.get_data(as_text=True)
assert 'max="-1"' not in html, "must never emit an invalid max=\"-1\" attribute"
assert "Unlimited" in html
print("OK: Opportunities tab has no max=\"-1\" and shows 'Unlimited' instead")

# 2. Manufacture tab dropdown.
resp2 = client.get("/production?activity=manufacturing&hub=Jita")
assert resp2.status_code == 200
html2 = resp2.get_data(as_text=True)
assert "BPC, -1 runs left" not in html2
assert "BPC, unlimited runs" in html2
print("OK: Manufacture dropdown shows 'unlimited runs' instead of '-1 runs left'")

# 3. Shopping list built with a huge runs count -- should not warn about exceeding.
resp3 = client.post("/production/shopping_list", data={
    "hub": "Jita", "opp_sort": "margin_pct", "opp_limit": "10",
    "item_id": ["9002"], "runs_9002": "9999",
})
assert resp3.status_code == 200
html3 = resp3.get_data(as_text=True)
assert "You asked for more runs than are left" not in html3
print("OK: shopping list with 9999 runs on an unlimited BPC raises no false overrun warning")

print()
print("ALL CASES PASSED")
