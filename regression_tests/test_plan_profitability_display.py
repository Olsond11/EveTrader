"""
The Build Plan says what a batch is worth right now -- without going to
ESI behind your back.

Phase 2 of BUILD_PROFITABILITY_PLAN.md. Phase 1 built the economics
(test_build_economics.py); this is the half the maintainer sees, plus the caching
policy he and I settled on 2026-10-26:

    opening the page never spends ESI calls. It shows the last answer
    and how old it is. Refreshing is free while the shared 5-hub
    snapshot is warm, and otherwise something he asks for with "Price
    now" -- which is also where the hub choice is saved, because he
    asked for it to default to the last one checked.

WHY THE CACHING IS TESTED AS HARD AS THE NUMBERS

"Price it on render" is the obvious implementation and it would put
50-75 live fetches behind a page he opens constantly. The test holds the
policy by counting fetches, because nothing about the rendered page
would reveal that it had just hammered ESI.
"""
import tempfile
import time

import test_support
test_support.install_stubs()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA, CHAR = 60003760, 1001
BP, ITEM, TRIT = 3101, 3102, 34

conn = db.get_connection()
cur = conn.cursor()
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Jita IV - Moon 4 - Caldari Navy Assembly Plant', 30000142, 0)",
            (JITA,))
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
            "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
for type_id, name in [(BP, "Widget Blueprint"), (ITEM, "Widget"), (TRIT, "Tritanium")]:
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
            "product_type_id, quantity) VALUES (?, 1, ?, 1)", (BP, ITEM))
cur.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
            "material_type_id, quantity) VALUES (?, 1, ?, 100)", (BP, TRIT))
cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
            "location_id, quantity, material_efficiency, time_efficiency, runs) "
            "VALUES (9500, ?, ?, ?, -1, 0, 0, -1)", (CHAR, BP, JITA))
cur.execute("INSERT INTO build_plan_items (product_type_id, target_quantity, created_at) "
            "VALUES (?, 10, ?)", (ITEM, time.time()))
conn.commit()
conn.close()

import station_trading as st
import industry_calculator as ic
from industry_calculator import build_economics, pricing

ic.esi_client.fetch_industry_cost_indices = lambda: []


def _install(blueprint_type_id, runs, system_id, *a, **k):
    return {"total": 100.0 * runs}


pricing.estimate_install_cost = _install
build_economics.estimate_install_cost = _install
build_economics.get_invention_amortization = lambda *a, **k: None
pricing.get_sell_fee_rate = lambda location_id=None: (0.10, 0.075, 0.025, "test")


def book(price):
    return {"liquid": True,
            "sell": [{"price": price, "location_id": JITA, "volume_remain": 10 ** 9}],
            "buy": []}


WARM = {"Jita": {TRIT: book(5.0), ITEM: book(3000.0)}}
snapshot = {"value": None}
st.peek_full_hub_caches = lambda: snapshot["value"]

live_fetches = []


def fake_order_book(type_id, hub_name):
    live_fetches.append(type_id)
    price = {TRIT: 5.0, ITEM: 3000.0}[type_id]
    return {"sell_orders": [{"price": price, "location_id": JITA,
                             "volume_remain": 10 ** 9}],
            "buy_orders": [], "best_sell": price, "best_buy": price}


import market_browser
market_browser.get_item_order_book = fake_order_book
pricing.market_browser.get_item_order_book = fake_order_book

import app as flaskapp                # before app_routes: they import `app`
import app_routes.build_plan_routes   # noqa: F401
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()


def page():
    return " ".join(client.get("/plan").get_data(as_text=True).split())


print("=" * 72)
print("1. A cold snapshot means a cold page -- and NO fetches")
print("=" * 72)

snapshot["value"] = None
live_fetches.clear()
flat = page()
assert "Not priced yet." in flat, flat[flat.find("Widget"):][:300]
assert live_fetches == [], (
    "opening the Build Plan must not go to ESI. Pricing on render is the obvious "
    "implementation and it would put dozens of live fetches behind a page he "
    "opens constantly", live_fetches)
print(f"   page renders 'not priced yet', {len(live_fetches)} fetches")

print("=" * 72)
print("2. Press Price now and it pays, once")
print("=" * 72)

client.post("/plan/price", data={"price_hub": "Jita"})
assert live_fetches, "the button has to actually fetch something"
paid = len(live_fetches)
flat = page()
# 10 remaining x (2,700 net - 600 build) = 21,000.
assert "makes 21,000 ISK on 10" in flat, flat[flat.find("Widget"):][:400]
assert "just now" in flat, flat[flat.find("makes 21,000"):][:200]
print(f"   {paid} fetch(es) -> the line reads: makes 21,000 ISK on 10")

live_fetches.clear()
page()
assert live_fetches == [], (
    "and the answer is cached -- rendering again must not re-fetch", live_fetches)
print("   rendering again costs nothing")

print("=" * 72)
print("3. A warm snapshot refreshes for free")
print("=" * 72)

# Age the cached answer out, then put a snapshot in place. The refresh
# should happen on render, because reading a warm snapshot is free.
conn = db.get_connection()
conn.execute("UPDATE build_economics_cache SET computed_at = ?", (time.time() - 7200,))
conn.commit()
conn.close()
snapshot["value"] = {"Jita": {TRIT: book(5.0), ITEM: book(4000.0)}}
live_fetches.clear()
flat = page()
assert live_fetches == [], (
    "a warm snapshot is already paid for -- refreshing from it must not fetch",
    live_fetches)
# At 4,000 a unit: 3,600 net - 600 = 3,000 each, 30,000 on ten.
assert "makes 30,000 ISK on 10" in flat, flat[flat.find("Widget"):][:400]
print("   price moved to 4,000 -> makes 30,000 ISK on 10, no fetches")

print("=" * 72)
print("4. Underwater says how far under, and what would fix it")
print("=" * 72)

snapshot["value"] = {"Jita": {TRIT: book(80.0), ITEM: book(3000.0)}}
conn = db.get_connection()
conn.execute("UPDATE build_economics_cache SET computed_at = ?", (time.time() - 7200,))
conn.commit()
conn.close()
flat = page()
# 100 Trit at 80 = 8,000 + 100 install = 8,100 against 2,700 net.
assert "loses 54,000 ISK on 10" in flat, flat[flat.find("Widget"):][:400]
assert "needs 9,000, selling at 3,000" in flat, flat[flat.find("loses"):][:300]
print("   loses 54,000 ISK on 10; needs 9,000, selling at 3,000")

# Flagged, not blocked (decision 2): the line is still there, still
# editable, with its Target box and its copy buttons.
assert "Target" in flat and "Archive" in flat, (
    "an unprofitable line must stay fully usable -- an app that refuses is one "
    "he works around")
print("   the line stays fully usable")

print("=" * 72)
print("5. The hub is remembered")
print("=" * 72)

client.post("/plan/price", data={"price_hub": "Amarr"})
assert db.get_build_plan_price_hub() == "Amarr", db.get_build_plan_price_hub()
flat = page()
assert 'value="Amarr" selected' in flat.replace("&#34;", '"') or "Amarr</option>" in flat
print("   picked Amarr -> remembered as the default next time")

client.post("/plan/price", data={"price_hub": "Jita"})

print("=" * 72)
print("6. What can't be priced says so, and isn't counted as fine")
print("=" * 72)

snapshot["value"] = {"Jita": {ITEM: book(3000.0)}}        # no Tritanium
conn = db.get_connection()
conn.execute("UPDATE build_economics_cache SET computed_at = ?", (time.time() - 7200,))
conn.commit()
conn.close()
flat = page()
assert "can't price this" in flat and "Tritanium" in flat, (
    "a material that can't be priced has to be NAMED on the page. An item that "
    "drops silently out of a profitability check reads exactly like one that "
    "passed it", flat[flat.find("Widget"):][:400])
assert " ISK on 10" not in flat.split('class="line-detail"')[1], (
    "and it must not fall back to a cheerful number", flat[flat.find("Widget"):][:300])
print("   \"can't price this: no price for Tritanium at Jita\"")

print()
print("ALL CASES PASSED")
