"""
What an item sells for is not what the cheapest one asks (2026-12-24).

A Medium Armor Repairer I asked 200,000 at Dodixie while people had been
paying 80,000 and building one cost 82,000, and Opportunities had it near the
top. Measured on the maintainer's own sales, the middle one of the daily highs of the
last five days of trading is within 10% of what he got four times in five.

And those sales have to be looked up. For most of what he could build, nobody
had since the last time he pressed the button.
"""
import test_support
test_support.install_stubs()
test_support.new_scratch_db()
test_support.block_market_prices({34: 5.0, 300: 900.0})

import datetime
import time

import db
import esi_client
import industry_calculator as ic
import market_history as mh
import market_universe as mu
import standing_orders as so
import station_trading as st
from industry_calculator import build_economics

CHAR, REGION, STATION = 1001, mu.HUBS["Dodixie"], mu.HUB_STATIONS["Dodixie"]
TRIT, GUN, BP = 34, 300, 1300
today = datetime.datetime.now(datetime.timezone.utc).date()
ago = lambda days: (today - datetime.timedelta(days=days)).isoformat()
day = lambda high, average=None: {"highest": high, "average": average or high}

print("=" * 72)
print("1. What people pay")
print("=" * 72)
assert mh.usual_price(None) is None and mh.usual_price([]) is None
assert mh.usual_price([day(None)]) is None
assert mh.usual_price([day(100.0, 60.0)]) == 100.0, "the high: the average has sales into buy orders in it"
assert mh.usual_price([day(p) for p in (1, 1, 1, 1, 1, 80, 82, 79, 900, 81)]) == 81, "the latest five days, and one freak sale is not a price"
print("   the middle one of the last five daily highs")

conn = db.get_connection()
db.register_character(CHAR, "the maintainer Prime", is_primary=True)
conn.executemany("INSERT INTO items (type_id, name) VALUES (?, ?)", ((TRIT, "Tritanium"), (GUN, "Gun I"), (BP, "Gun I Blueprint"), (301, "Gun II"), (1301, "Gun II Blueprint")))
conn.commit()


def sold_for(type_id, *prices, asked=None):
    """Its last days of trading, the latest last. Looked up just now, or `asked` days ago."""
    conn.execute("DELETE FROM market_history WHERE type_id = ?", (type_id,))
    conn.execute("DELETE FROM market_history_sync WHERE type_id = ?", (type_id,))
    for i, price in enumerate(reversed(prices)):
        conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume) "
                     "VALUES (?, ?, ?, ?, ?, ?, 5, 30)", (REGION, type_id, ago(i + 1), price * 0.8, price, price * 0.7))
    conn.execute("INSERT INTO market_history_sync (region_id, type_id, fetched_at) VALUES (?, ?, ?)",
                 (REGION, type_id, time.time() - (asked or 0) * 86400))
    conn.commit()


expect = lambda asking: mh.price_to_expect(REGION, GUN, asking)
assert expect(200.0) == (200.0, None), "nobody has looked: the asking price is all there is"
sold_for(GUN, 80.0, 80.0, 80.0)
assert expect(80.0) == (80.0, None) and expect(50.0) == (50.0, None), "he has to match the cheapest"
assert expect(87.9) == (87.9, None), "under 10% is as far out as the usual price is itself"
assert expect(200.0) == (80.0, 200.0) and expect(None) == (None, None)
assert mh.price_to_expect(None, GUN, 200.0) == (200.0, None)
order = lambda price, place=STATION: {"price": price, "volume_remain": 1000, "location_id": place}
assert ic.sale_price([order(200.0), order(300.0), order(1.0, 999)], "Dodixie", GUN) == (80.0, 200.0), "the hub's own station"
assert ic.sale_price([order(1.0, 999)], "Dodixie", GUN) == ic.sale_price(None, "Dodixie", GUN) == (None, None)
print("   and it counts only when they ask over 10% more than that")

import arbitrage_calculator
arbitrage_calculator._DAILY_VOLUME_MEMO.clear()
sold_for(GUN, *([500.0] * 20), 80.0, 81.0, 82.0, 83.0, 84.0)
assert arbitrage_calculator.market_at(REGION, GUN, allow_fetch=False)["typical_high"] == 82.0, "arbitrage goes by the same figure"

print("=" * 72)
print("2. On every page that prices something to sell")
print("=" * 72)
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Dodixie IX', ?, 0)",
             (STATION, mu.TRADE_HUB_IDS["Dodixie"]["system"]))
conn.executemany("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (?, ?, ?, ?, ?)",
                 ((BP, 1, GUN, 1, None), (1301, 1, 301, 1, None), (BP, 8, 1301, 10, 0.5)))
conn.executemany("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, ?, ?, ?)",
                 ((BP, 1, TRIT, 100), (1301, 1, TRIT, 100), (BP, 8, TRIT, 1)))
for activity in ("manufacturing", "invention", "copying"):
    conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, ?, 0.03, strftime('%s','now'))",
                 (mu.TRADE_HUB_IDS["Dodixie"]["system"], activity))
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, "
             "time_efficiency, runs) VALUES (1, ?, ?, ?, -1, 0, 0, -1)", (CHAR, BP, STATION))
conn.commit()
BOOK = {TRIT: {"liquid": True, "sell": [order(5.0)]}, GUN: {"liquid": True, "sell": [order(2000.0)]}, 301: {"liquid": True, "sell": [order(9000.0)]}}
st.peek_recent_hub_caches = st.peek_full_hub_caches = lambda *a, **k: {"Dodixie": BOOK}
ic.market_browser.get_item_order_book = lambda type_id, hub: {"sell_orders": BOOK.get(type_id, {}).get("sell", []), "buy_orders": [], "best_sell": None}
row = lambda: ic.scan_manufacturing_opportunities("Dodixie", character_id=CHAR)[0]
plan = lambda: build_economics.product_build_economics(conn.cursor(), GUN, "Dodixie", hub_caches={"Dodixie": BOOK}, character_id=CHAR, location_id=STATION)
job = lambda: ic.get_build_vs_buy(1, 2, "Dodixie", for_character_id=CHAR)
invent = lambda: ic.scan_potential_inventions("Dodixie", character_id=CHAR)[0]

sold_for(GUN, 1900.0, 1950.0, 1950.0)
assert (row()["sell_price"], row()["asking_price"]) == (2000.0, None) and plan()["asking_price"] is None and job()["asking_price"] is None
was = row()["net_margin"]
sold_for(GUN, 700.0, 700.0, 700.0)
sold_for(301, 1000.0)
assert (row()["sell_price"], row()["asking_price"]) == (700.0, 2000.0) and row()["net_margin"] < was - 1200 * 0.9
assert (plan()["sell_price"], plan()["asking_price"]) == (700.0, 2000.0)
assert (job()["sell_price_per_unit"], job()["asking_price"], job()["revenue"]) == (700.0, 2000.0, 1400.0)
assert (invent()["sell_price"], invent()["asking_price"]) == (1000.0, 9000.0)
BOOK[TRIT]["sell"] = [order(50.0)]
sold_for(TRIT, 5.0)
assert job()["material_cost"] == 100 * 2 * 50.0, "what he BUYS costs what they ask"
print("   the lists, the job page, the Build Plan and inventions; not what he buys")

import app as flaskapp
import app_routes.production_routes  # noqa: F401
import build_plan
flaskapp.app.config["TESTING"] = True
flaskapp.get_or_refresh_character_data = flaskapp.refresh_in_background = lambda *a, **k: None
client = flaskapp.app.test_client()
get = lambda url: " ".join(client.get(url).get_data(as_text=True).split())
BOOK[TRIT]["sell"] = [order(5.0)]
for url in ("activity=opportunities", "activity=potential_inventions", "activity=manufacturing&blueprint_item_id=1"):
    html = get("/production?hub=Dodixie&" + url)
    assert html.count(">overpriced</span>") == 1 and ("asks 2,000, but" in html or "asks 9,000, but" in html), url
build_plan.add_item(GUN, 5)
db.set_build_plan_price_hub("Dodixie")
assert "asks 2,000, but people have lately been paying about 700.00" in get("/plan")
print("   and they say so")

print("=" * 72)
print("3. Looking the sales up")
print("=" * 72)
assert ic.buildable_products() == {GUN, 301}, "what he has a blueprint for, and what it could be invented into"
asked = []
esi_client.fetch_market_history = mh.fetch_market_history = lambda region, type_id, timeout=15: asked.append((region, type_id)) or [
    {"date": ago(1), "average": 9.0, "highest": 10.0, "lowest": 8.0, "order_count": 1, "volume": 5}]
sold_for(GUN, 700.0, asked=1)
sold_for(301, 700.0, asked=3)
assert so.top_up_buildable_history(REGION) == 1 and asked == [(REGION, 301)], ("only the old one", asked)
assert so.top_up_buildable_history(REGION) == 0, "and once"
asked.clear()
sold_for(GUN, 700.0, asked=3)
sold_for(301, 700.0, asked=10)
assert so.top_up_buildable_history(REGION, at_most=1) == 1 and asked == [(REGION, 301)], "the oldest first, so many at a time"
conn.execute("DELETE FROM market_history_sync")
conn.commit()
asked.clear()
real_budget = esi_client.error_budget
esi_client.error_budget = lambda: {"remain": 3, "low": True, "seconds_until_reset": 20}
assert so.top_up_buildable_history(REGION) == 0 and not asked, "not when EVE has had enough of our mistakes"
esi_client.error_budget = real_budget


def full(region, type_id, timeout=15):
    asked.append(type_id)
    raise esi_client.EsiRateLimited("later")


mh.fetch_market_history = full
assert so.top_up_buildable_history(REGION) == 0 and len(asked) == 1, "the rest would wait in the same queue"


def down(region, type_id, timeout=15):
    asked.append(type_id)
    raise ConnectionError("no answer")


asked.clear()
mh.fetch_market_history = down
products = ic.buildable_products
ic.buildable_products = lambda: {GUN, 301, TRIT, BP, 1301}
assert so.top_up_buildable_history(REGION) == 0 and len(asked) == 3, "it isn't the items: stop"
asked.clear()
assert so.top_up_buildable_history(REGION) == 0 and len(asked) == 2, "the other two get their turn, and those three a day off"
asked.clear()
assert so.top_up_buildable_history(REGION) == 0 and not asked
so._NO_HISTORY_SINCE.clear()
ic.buildable_products = products
asked.clear()
mh.fetch_market_history = esi_client.fetch_market_history
sold_for(GUN, 700.0, asked=3)
sold_for(301, 700.0, asked=1)
OTHER = REGION + 1
TWO_DAYS = 2 * 86400
assert so.top_up_buildable_history(REGION, at_most=2, also=[(OTHER, {GUN, 301}, TWO_DAYS)]) == 2
assert asked == [(REGION, GUN), (OTHER, GUN)], ("his own hub first, and the other hubs get what is left", asked)
assert so.top_up_buildable_history(REGION, also=[(OTHER, {GUN, 301}, TWO_DAYS)]) == 1 and asked[2:] == [(OTHER, 301)]
assert so.top_up_buildable_history(REGION, also=[(OTHER, {GUN, 301}, TWO_DAYS)]) == 0, "and then not for two days"
asked.clear()
sold_for(301, 700.0, asked=3)
assert so.top_up_buildable_history(REGION, also=[(REGION, {GUN, 301}, TWO_DAYS)]) == 1 and asked == [(REGION, 301)], ("wanted twice, asked once", asked)
asked.clear()
sold_for(301, 700.0, asked=3)
products, ic.buildable_products = ic.buildable_products, lambda: set()
assert so.top_up_buildable_history(REGION, also=[(REGION, {301}, 7 * 86400)]) == 0 and not asked, "three days old, and that will do for a week"
sold_for(301, 700.0, asked=8)
assert so.top_up_buildable_history(REGION, also=[(REGION, {301}, 7 * 86400)]) == 1 and asked == [(REGION, 301)], asked
ic.buildable_products = products
print("   what is over two days old, the oldest first, and it stops when EVE says so")

from app_routes import character_data as cd
runs = []
import parts_to_make
import where_to_sell
import what_to_start
where_to_sell.wants_history = lambda hub: ["the others", hub]
parts_to_make.wants_history = lambda hub: ["parts he buys", hub]
what_to_start.wants_history = lambda hub: ["and to build", hub]
looked = []
where_to_sell.look_up_for_the_trip = looked.append       # asks EVE how big things are
so.top_up_buildable_history = lambda region, also: runs.append(region) if also == [
    "the others", "Dodixie", "parts he buys", "Dodixie", "and to build", "Dodixie",
    (REGION, "what it is made of", 7 * 86400), "not his", "Dodixie"] else 1 / 0
import blueprints_to_get
blueprints_to_get.wants_history = lambda hub: ["not his", hub]
ic.materials_within_reach = lambda: "what it is made of"
flaskapp.set_default_hub("Dodixie")
cd.set_auto_refresh_enabled(False)
cd.top_up_sales_figures()
assert not runs, "he turned refreshing by itself off"
cd.set_auto_refresh_enabled(True)
cd.top_up_sales_figures()
assert runs == [REGION] and looked == ["Dodixie"], (runs, looked)
cd._background_refresh(False)
assert len(runs) == 2, "after a refresh"
with cd._TOP_UP:
    cd.top_up_sales_figures()
assert len(runs) == 2, "one at a time"
so.top_up_buildable_history = lambda region, also: 1 / 0
cd.top_up_sales_figures()
assert cd._TOP_UP.acquire(blocking=False), "and one that goes wrong is over"
print("   after each refresh, on the thread nobody waits for")

print("\nALL CASES PASSED")
