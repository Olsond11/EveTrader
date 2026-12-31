"""
What every job fee is made of, when EVE doesn't answer (2026-12-28).

Found by opening every page with EVE out of reach. CCP's adjusted prices are
kept for a day and the cost indices for a week. When either had just run out and
EVE was down, as it is every day for a while, the pages of Production ended in
an error, one after the other, with yesterday's on the disk.
"""
import json
import os
import tempfile
import time

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import requests

import app as flaskapp
import app_routes.character_data as character_data
import db
import esi_client
import industry_calculator as ic
import market_browser
import market_universe as mu
import station_trading as st
from industry_calculator import pricing

character_data.refresh_in_background = lambda *a, **k: None
flaskapp.get_or_refresh_character_data = flaskapp.refresh_in_background = lambda *a, **k: None
HOUR, DAY = 3600, 86400
TRIT, GUN, BP, HERE, NOWHERE = 34, 300, 1300, 30002641, 31000001
ic.MARKET_PRICES_CACHE_PATH = os.path.join(tempfile.mkdtemp(), "prices.json")
asked = []


def eve(prices=None, indices=None):
    """What EVE says from here on: a list, or an exception to raise."""
    def answer(what, with_):
        def call(*a, **k):
            asked.append(what)
            if isinstance(with_, Exception):
                raise with_
            return with_
        return call
    asked.clear()
    pricing._NO_ANSWER.clear()
    esi_client.fetch_market_prices = answer("prices", prices)
    esi_client.fetch_industry_cost_indices = answer("indices", indices)


def on_disk(price, age):
    with open(ic.MARKET_PRICES_CACHE_PATH, "w") as f:
        json.dump({"built_at": time.time() - age, "adjusted_price_by_type_id": {str(TRIT): price}}, f)
    # It is read again when its time or its size has changed. On Windows two
    # written in the same hundredth of a second have the same time.
    pricing._ADJUSTED["file"] = None


def in_table(age, value=0.05):
    conn = db.get_connection()
    conn.execute("DELETE FROM industry_cost_indices")
    if age is not None:
        conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, 'manufacturing', ?, ?)",
                     (HERE, value, time.time() - age))
    conn.commit()
    conn.close()


DOWN = requests.ConnectionError("no route")


def no_orders(*a, **k):
    raise DOWN


test_support.block_location_lookups()
market_browser.fetch_region_order_book = no_orders
NEW = [{"type_id": TRIT, "adjusted_price": 7.0}]
NEW_INDEX = [{"solar_system_id": HERE, "cost_indices": [{"activity": "manufacturing", "cost_index": 0.08}]}]

print("=" * 72)
print("1. The adjusted prices")
print("=" * 72)
eve(DOWN)
on_disk(5.0, HOUR)
assert ic.get_adjusted_prices() == {TRIT: 5.0} and not asked, "today's"
on_disk(5.0, 2 * DAY)
assert [ic.get_adjusted_prices() for _ in range(5)] == [{TRIT: 5.0}] * 5 and asked == ["prices"], ("the last ones, and it isn't asked for every row", asked)
pricing._NO_ANSWER["adjusted prices"] -= pricing.ASK_AGAIN_SECONDS
esi_client.fetch_market_prices = lambda: NEW
assert ic.get_adjusted_prices() == {TRIT: 7.0} and not pricing._NO_ANSWER, "and it is asked again later"
eve(DOWN)
assert ic.get_adjusted_prices() == {TRIT: 7.0} and not asked, "those are today's now"
for trouble in (esi_client.EsiRateLimited("later"), requests.HTTPError("503"), requests.Timeout("slow"), ValueError("no JSON"), []):
    eve(trouble)
    on_disk(5.0, 2 * DAY)
    assert ic.get_adjusted_prices() == {TRIT: 5.0}, trouble
assert json.load(open(ic.MARKET_PRICES_CACHE_PATH))["adjusted_price_by_type_id"] == {str(TRIT): 5.0}, "an empty list isn't kept for a day"
os.unlink(ic.MARKET_PRICES_CACHE_PATH)
eve(DOWN)
assert ic.get_adjusted_prices() == {} == ic.get_adjusted_prices() and asked == ["prices"], "there never were any"
eve(TypeError("a fault of ours"))
try:
    ic.get_adjusted_prices()
    raise SystemExit("that isn't EVE's doing and shouldn't be hidden")
except TypeError:
    pass
print("   yesterday's, until it answers")

print("=" * 72)
print("2. The cost indices")
print("=" * 72)
eve(indices=DOWN)
in_table(DAY)
assert ic.get_cost_index(HERE) == 0.05 and not asked
in_table(30 * DAY)
assert [ic.get_cost_index(HERE) for _ in range(5)] == [0.05] * 5 and asked == ["indices"], asked
eve(indices=[])
assert ic.get_cost_index(HERE) == 0.05, "an empty list doesn't wipe what there is"
eve(indices=NEW_INDEX)
assert ic.get_cost_index(HERE) == 0.08 and asked == ["indices"]
assert ic.get_cost_index(NOWHERE) is None and ic.get_cost_index(HERE, "copying") is None and asked == ["indices"], (
    "one that isn't in this week's isn't in it a second later either", asked)
eve(indices=DOWN)
in_table(None)
assert ic.get_cost_index(HERE) is None is ic.get_cost_index(HERE) and asked == ["indices"]
print("   last week's, and a system without one is no reason to ask")

print("=" * 72)
print("3. The pages")
print("=" * 72)
conn = db.get_connection()
conn.executemany("INSERT INTO items (type_id, name, volume) VALUES (?, ?, 1)", ((TRIT, "Tritanium"), (GUN, "Gun I"), (BP, "Gun I Blueprint")))
conn.execute("INSERT INTO stations (location_id, name, system_id) VALUES (60011929, 'Home', ?)", (HERE,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1, 'Ann', 1, 1, 0)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity) VALUES (?, 1, ?, 1)", (BP, GUN))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, 1, ?, 1000)", (BP, TRIT))
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (1, 1, ?, 60011929, -1, 10, 0, -1)", (BP,))
conn.commit()
conn.close()
at = mu.HUB_STATIONS["Dodixie"]
BOOK = {t: {"liquid": True, "buy": [], "sell": [{"price": p, "volume_remain": 10 ** 6, "location_id": at}]} for t, p in ((TRIT, 5.0), (GUN, 9000.0))}
st.peek_recent_hub_caches = st.peek_full_hub_caches = lambda *a, **k: {"Dodixie": BOOK}
flaskapp._sde_data_present = lambda: True
db.set_setting("default_hub", "Dodixie")
client = flaskapp.app.test_client()
page = lambda activity: client.get(f"/production?hub=Dodixie&activity={activity}")
PAGES = ("opportunities", "opportunities&blueprints=all", "manufacturing&blueprint_item_id=1", "me&blueprint_item_id=1", "potential_inventions",
         "start", "start&side=invent", "start&side=parts", "buildable", "material_buying")
on_disk(5.0, 2 * DAY), in_table(30 * DAY)
for activity in PAGES:
    eve(DOWN, DOWN)
    answer = page(activity)
    assert answer.status_code == 200 and "Something went wrong" not in answer.get_data(as_text=True), activity
eve(DOWN, DOWN)
assert "Gun I</span>" in page("opportunities&blueprints=mine").get_data(as_text=True) and sorted(asked) == ["indices", "prices"], asked
os.unlink(ic.MARKET_PRICES_CACHE_PATH), in_table(None)
eve(DOWN, DOWN)
for activity in PAGES:
    assert page(activity).status_code == 200, ("without either there is no fee to be had", activity)
html = page("opportunities&blueprints=mine").get_data(as_text=True)
assert "Gun I</span>" not in html and "None of your blueprints can be priced" in html, "and then no profit that leaves it out"
print("   open, whether it answers or not")

print("\nALL CASES PASSED")
