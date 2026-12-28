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
    (100, "Widget I Blueprint"), (101, "Gadget I Blueprint"), (200, "Widget II Blueprint"),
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
# A second owned BPO, with an invention recipe that shares material 500 with
# the first, to exercise the "combine checked rows" summing behavior.
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (8002, 1001, 101, ?, -1, 10, 20, -1)
""", (JITA_STATION,))
# Invention: BPO type 100 -> T2 blueprint 200, product_runs=10, base_chance=0.34
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 8, 200, 10, 0.34)")
# Invention materials for blueprint 100: 1x Datacore (type 500) per attempt
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 8, 500, 1)")
# Invention materials for blueprint 101 (no product row needed -- this
# function never looks up what it invents INTO, only its own materials):
# 2x the same Datacore (type 500) per attempt.
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (101, 8, 500, 2)")
# Manufacturing recipe for the (unrelated) T2 blueprint 200 -- present so
# other tests/tabs on this fixture still work, but deliberately NOT used
# by get_invention_shopping_list itself.
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (200, 1, 300, 1, NULL)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (200, 1, 400, 10)")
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
HUB_BOOK = {
    "Jita": {
        300: {"liquid": True, "sell": [{"price": 50000.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
        400: {"liquid": True, "sell": [{"price": 1200.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
        500: {"liquid": True, "sell": [{"price": 6000.0, "location_id": 60003760, "volume_remain": 99999}], "buy": []},
    }
}
st.peek_full_hub_caches = lambda: HUB_BOOK

# NO LIVE ESI FROM THE TEST SUITE (2026-10-30). HUB_BOOK covers the
# pooled snapshot path; the single-item path (market_browser.
# get_item_order_book) is a separate live fetch per type_id, and this
# test was making seven of them against CCP's real API. An empty book is
# the same answer the blocked fetch already produced here.
def _no_live_order_book(type_id, hub_name):
    return {"sell_orders": [], "buy_orders": [], "best_sell": None,
            "best_buy": None, "spread": None, "spread_pct": None}


import market_browser as _market_browser
_market_browser.get_item_order_book = _no_live_order_book
ic.market_browser.get_item_order_book = _no_live_order_book
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200}

import app as flaskapp
client = flaskapp.app.test_client()

# --- 1. Direct function test: default (no runs_by_item_id given) is exactly 1 attempt ---
result = ic.get_invention_shopping_list([8001], "Jita")
assert result is not None
bp = result["blueprints"][0]
assert bp["attempts"] == 1, bp
assert bp["name"] == "Widget I Blueprint", bp
by_type = {li["type_id"]: li["quantity"] for li in result["line_items"]}
assert by_type[500] == 1, by_type  # 1 attempt x 1 datacore, no probability rounding at all
print("OK: get_invention_shopping_list defaults to exactly 1 attempt, no chance/batch rounding")

# --- 2. Requested attempts is used EXACTLY as entered -- no ceil(attempts/chance) math ---
result2 = ic.get_invention_shopping_list([8001], "Jita", runs_by_item_id={8001: "7"})
bp2 = result2["blueprints"][0]
assert bp2["attempts"] == 7, bp2
by_type2 = {li["type_id"]: li["quantity"] for li in result2["line_items"]}
assert by_type2[500] == 7, by_type2  # exactly 7, not scaled by 1/chance
print("OK: the requested attempt count is used exactly as entered, not run through any probability-based rounding")

# --- 3. Invalid/zero attempts falls back to 1 ---
for bad in ("not-a-number", "0", "-5"):
    r = ic.get_invention_shopping_list([8001], "Jita", runs_by_item_id={8001: bad})
    assert r["blueprints"][0]["attempts"] == 1, (bad, r)
print("OK: invalid/zero/negative attempts all fall back to 1 rather than erroring")

# --- 4. Combining two selected rows sums a shared material, doesn't fold in any manufacturing materials ---
result3 = ic.get_invention_shopping_list([8001, 8002], "Jita", runs_by_item_id={8001: "3", 8002: "2"})
assert len(result3["blueprints"]) == 2
by_type3 = {li["type_id"]: li["quantity"] for li in result3["line_items"]}
# 8001: 3 attempts x 1 datacore = 3; 8002: 2 attempts x 2 datacore = 4; combined = 7
assert by_type3[500] == 7, by_type3
assert 400 not in by_type3, "manufacturing materials (Widget Parts) should NOT appear in an invention-only shopping list"
print("OK: checking multiple rows combines their invention materials (matching quantities summed), with no manufacturing materials mixed in")

# --- 5. Unknown item_id returns None (nothing resolves) ---
assert ic.get_invention_shopping_list([999999], "Jita") is None
print("OK: an item_id that doesn't resolve to an owned BPO returns None")

# --- 6. Route: GET renders the checkbox/Shop-for column (default 1) and both submit buttons ---
resp = client.get("/production?activity=potential_inventions&hub=Jita")
assert resp.status_code == 200, resp.status_code
html = resp.get_data(as_text=True)
assert 'name="source_item_id" value="8001"' in html
assert 'name="runs_8001" value="1"' in html  # pre-filled with 1, not final_runs
assert "Make shopping list" in html
assert 'formaction="/production/potential_inventions/shopping_list"' in html
assert "Rank again with my costs" in html
print("OK: GET /production?activity=potential_inventions renders the checkbox column, Shop-for input defaulting to 1, and both submit buttons")

# --- 7. Route: POST with no rows checked shows the same error as Opportunities' version ---
resp_empty = client.post("/production/potential_inventions/shopping_list", data={"hub": "Jita"})
assert resp_empty.status_code == 200, resp_empty.status_code
html_empty = resp_empty.get_data(as_text=True)
assert "No blueprints were selected" in html_empty
print("OK: POST with nothing checked shows the same 'no blueprints selected' error as the Opportunities shopping list")

# --- 8. Route: POST with a checked row builds and renders an invention-only shopping list ---
resp2 = client.post("/production/potential_inventions/shopping_list", data={
    "hub": "Jita", "pi_sort": "margin_pct", "pi_limit": "10",
    "source_item_id": "8001", "runs_8001": "5",
})
assert resp2.status_code == 200, resp2.status_code
html2 = resp2.get_data(as_text=True)
assert "Widget I Blueprint" in html2
assert "Datacore - Widgetry" in html2
assert "Shopping list" in html2
assert "5 attempts" in html2
# Widget Parts (manufacturing material) should not appear anywhere inside
# the shopping-list panel itself -- it's fine if "Widget Parts" appears
# elsewhere on the page (the underlying table's Manufacturing cost column
# text doesn't name materials), but the materials table must not have a row for it.
assert "Widget Parts" not in html2[html2.index('id="view-list"'):]
print("OK: POST with a checked row renders a clean invention-only shopping list -- no manufacturing materials, no batch/chance summary table")

# --- 9. Route: the table is still there to go back to, as it was left ---
table = html2[html2.index('id="view-table"'):]
row = table[table.index('name="source_item_id" value="8001"'):][:400]
assert " checked" in row, row
assert 'name="runs_8001" value="5"' in table
print("OK: the table is still there behind the list, with the row ticked and its 5 attempts")

print()
print("ALL POTENTIAL-INVENTIONS SHOPPING LIST CASES PASSED")
