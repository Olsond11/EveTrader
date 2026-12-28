"""
What he could put up for sale and hasn't (2026-12-24). 600 million ISK of
things the maintainer had built was in hangars with no order up, some of it for two
months, at the station he sells at.
"""
import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import datetime
import time

import app as flaskapp
import db
import market_universe as mu
import report
import station_trading as st
import unlisted

ANN, BEN, CORP = 1, 2, 98000001
HUB, HOME, OFFICE, TOWER = mu.HUB_STATIONS["Dodixie"], 60011929, 1055882378119, 1040000000001
REGION = mu.HUBS["Dodixie"]
GUN, SCOOP, TRIT, GOO, SHIP, GEM, OLD, BOX, SAFE, GUN2 = 300, 301, 34, 302, 303, 304, 305, 17366, 60, 310
names = {GUN: "Gun I", SCOOP: "Scoop II", TRIT: "Tritanium", GOO: "Coolant", SHIP: "Barge", GEM: "Gem", OLD: "Sold long ago", BOX: "Station Container",
         SAFE: "Asset Safety Wrap", 27: "Office", GUN2: "Gun II", 1310: "Gun II Blueprint"}
db.register_character(ANN, "Ann", is_primary=True)
db.register_character(BEN, "Ben", is_primary=False)
conn = db.get_connection()
conn.executemany("INSERT INTO items (type_id, name) VALUES (?, ?)", names.items())
conn.execute("INSERT INTO corporations (corporation_id, name, fetched_at) VALUES (?, 'Test Corp', 1)", (CORP,))
conn.execute("UPDATE characters SET corporation_id = ?", (CORP,))
conn.executemany("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, 1, 0)",
                 ((HUB, "Dodixie IX - Moon 20 - Federation Navy Assembly Plant"), (HOME, "Aufay V - Moon 1 - Testing Facilities")))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity) VALUES (1310, 1, ?, 1)", (GUN2,))
conn.executemany("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (1310, 1, ?, 1)", ((GUN,), (TRIT,)))
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (1, ?, 1310, ?, -1, 0, 0, -1)", (ANN, HOME))
now = datetime.datetime.now(datetime.timezone.utc)
ago = lambda days: (now - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
for job, made in enumerate((GUN, SCOOP, SHIP)):
    conn.execute("INSERT INTO corporation_industry_jobs (job_id, corporation_id, installer_id, activity_id, blueprint_id, blueprint_type_id, product_type_id, runs, "
                 "status, start_date, end_date, facility_id) VALUES (?, ?, ?, 1, 1, 1, ?, 5, 'delivered', ?, ?, ?)", (job, CORP, ANN, made, ago(90), ago(89), HOME))
for n, (sold, days) in enumerate(((GOO, 5), (TRIT, 5), (OLD, 120), (GEM, 5))):
    conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (?, ?, ?, 1, 1.0, 0, ?)", (n + 1, ago(days), sold, HUB))
conn.commit()
db.set_corp_assets_enabled(True)
ids = iter(range(100, 999))


def mine(type_id, units, where=HUB, flag="Hangar", kind="station", who=ANN, item=None):
    conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_singleton) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?, 0)", (item or next(ids), who, type_id, where, flag, kind, units))
    conn.commit()


def corps(type_id, units, where=OFFICE, flag="CorpSAG1", kind="item", item=None):
    conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, location_flag, location_type, quantity, is_singleton) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?, 0)", (item or next(ids), CORP, type_id, where, flag, kind, units))
    conn.commit()


corps(27, 1, HOME, "OfficeFolder", "station", item=OFFICE)
order = lambda price, place=HUB: {"price": price, "volume_remain": 1000, "location_id": place}
BOOK = {GUN: {"liquid": True, "sell": [order(1e6)]}, SCOOP: {"liquid": True, "sell": [order(5e6)]}, GOO: {"liquid": True, "sell": [order(10000.0)]},
        TRIT: {"liquid": True, "sell": [order(5.0)]}, SHIP: {"liquid": True, "sell": [order(2e7)]}, OLD: {"liquid": True, "sell": [order(2e7)]}}
st.peek_recent_hub_caches = lambda *a, **k: {"Dodixie": BOOK}
unlisted.industry_calculator.get_sell_fee_rate = lambda station=None: (0.05, 0.03, 0.02, "test")
found = lambda: unlisted.find("Dodixie")
lines = lambda: {(r["name"], r["place_name"][:7]): r for r in found()["rows"]}

print("=" * 72)
print("1. What is on it")
print("=" * 72)
mine(SCOOP, 19)
mine(GUN, 4)
mine(GUN, 3)
mine(GUN, 2, who=BEN)
corps(GUN, 6)
mine(GOO, 5000, who=BEN)
mine(TRIT, 10 ** 9)
mine(OLD, 5)
got = lines()
assert set(got) == {("Scoop II", "Dodixie"), ("Gun I", "Dodixie"), ("Gun I", "Aufay V"), ("Coolant", "Dodixie")}, set(got)
assert (got["Gun I", "Dodixie"]["units"], got["Gun I", "Dodixie"]["owners"]) == (9, ["Ann", "Ben"]), "one line for what is in one place"
assert (got["Gun I", "Aufay V"]["units"], got["Gun I", "Aufay V"]["owners"], got["Gun I", "Aufay V"]["units_everywhere"]) == (6, ["Test Corp"], 15)
assert got["Gun I", "Dodixie"]["used_for"] == ["Gun II"] and got["Scoop II", "Dodixie"]["used_for"] == []
print("   what he built, and what he sells and doesn't build with. By station, everybody's")

mine(BOX, 1, item=50)
mine(SHIP, 1, where=50, flag="Unlocked", kind="item")
mine(SHIP, 1, where=50, flag="Hangar", kind="item")
mine(SHIP, 1, flag="AssetSafety")
corps(SAFE, 1, HOME, "AssetSafety", "station", item=60)
corps(SHIP, 1, where=60)
corps(BOX, 1, item=61)
corps(SHIP, 1, where=61)
assert not any(name == "Barge" for name, _place in lines()), "in a container, in asset safety: nothing he can list"
corps(SHIP, 1, HOME, "CorpDeliveries", "station")
mine(SHIP, 1, where=TOWER, kind="item")
got = lines()
assert {place for name, place in got if name == "Barge"} == {"Aufay V", "Unnamed"}, ("just delivered, or in a structure's hangar, is", set(got))
conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, region_id, volume_remain) VALUES (1, ?, 1, 1.0, ?, ?, 4)", (SCOOP, HUB, REGION))
conn.commit()
assert ("Scoop II", "Dodixie") in lines(), "a BUY order for it is not selling it"
conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, region_id, volume_remain) VALUES (2, ?, 0, 1.0, ?, ?, 4)", (SCOOP, 1, REGION))
conn.commit()
assert ("Scoop II", "Dodixie") not in lines(), "some of it is up somewhere"
conn.execute("DELETE FROM character_orders")
conn.commit()
print("   not what is packed away, and not what has an order up")

print("=" * 72)
print("2. What it is worth")
print("=" * 72)
all_of_it = found()
assert abs(got["Scoop II", "Dodixie"]["worth"] - 19 * 5e6 * 0.95) < 1 and abs(all_of_it["worth"] - sum(r["worth"] for r in all_of_it["rows"])) < 1
assert abs(all_of_it["at_hub"] - (19 * 5e6 + 9 * 1e6 + 5000 * 1e4) * 0.95) < 1 and all_of_it["places"][0][0] == HUB
assert all_of_it["soon"] == 0 and got["Scoop II", "Dodixie"]["sells_in"] is None, "nobody has looked up how fast any of it sells"


def sells(type_id, price, a_day, days=30):
    conn.execute("DELETE FROM market_history WHERE type_id = ?", (type_id,))
    for i in range(1, days + 1):
        conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume) "
                     "VALUES (?, ?, ?, ?, ?, ?, 1, ?)", (REGION, type_id, ago(i)[:10], price, price, price, a_day))
    conn.execute("INSERT OR REPLACE INTO market_history_sync (region_id, type_id, fetched_at) VALUES (?, ?, ?)", (REGION, type_id, time.time()))
    conn.commit()


unlisted.market_share.measure = lambda: {"items": {}, "typical": {0: (0.1, 12), (REGION, 0): (0.1, 12)}}
sells(GUN, 1e6, 2)          # his part is 0.2 a day, and he has 15: 75 days, 6 of them in the first 30
sells(SCOOP, 2e6, 100)      # they ask 5 million, and people pay 2
got = lines()
assert abs(got["Gun I", "Dodixie"]["sells_in"] - 75.25) < 1e-6 and abs(got["Gun I", "Aufay V"]["sells_in"] - 75.25) < 1e-6, "all fifteen, wherever they are"
assert abs(found()["soon"] - (6 * 1e6 + 19 * 2e6) * 0.95) < 1, found()["soon"]
scoop = got["Scoop II", "Dodixie"]
assert (scoop["price"], scoop["asking"]) == (2e6, 5e6) and [r["name"] for r in found()["rows"]][0] == "Scoop II", "the most to be had soonest, first"
report.get_breakeven_by_type = lambda listed_only=False: {SCOOP: 2.5e6, GUN: 9e5}
got = lines()
assert got["Scoop II", "Dodixie"]["below"] and not got["Gun I", "Dodixie"]["below"] and got["Coolant", "Dodixie"]["breakeven"] is None
mine(GEM, 3)
assert lines()["Gem", "Dodixie"]["price"] is None, "nobody sells it and nobody has looked: on the list, with no price"
sells(GEM, 4e6, 10)
gem = lines()["Gem", "Dodixie"]
assert gem["price"] == 4e6 and gem["from_sales"], "nobody selling any: what they paid"
st.peek_recent_hub_caches = lambda *a, **k: None
cold = found()
assert not cold["has_prices"] and {r["name"]: r["price"] for r in cold["rows"]}["Scoop II"] == 2e6 and all(r["from_sales"] or r["price"] is None for r in cold["rows"])
st.peek_recent_hub_caches = lambda *a, **k: {"Dodixie": BOOK}
small = found()["small"]
conn.execute("UPDATE character_assets SET quantity = 10 WHERE type_id = ?", (GOO,))
conn.commit()
assert found()["small"] == small + 1 and ("Coolant", "Dodixie") not in lines(), "95,000 ISK of it isn't worth a line, but is counted"
print("   after fees, at what people pay; and how much of it soon")

print("=" * 72)
print("3. The page")
print("=" * 72)
flaskapp.app.config["TESTING"] = True
flaskapp.get_or_refresh_character_data = flaskapp.refresh_in_background = lambda *a, **k: None
flaskapp.set_default_hub("Dodixie")
client = flaskapp.app.test_client()
get = lambda url="/orders/unlisted": " ".join(client.get(url).get_data(as_text=True).split())
html = get()
assert ">Scoop II</span>" in html and "overpriced</span>" in html and "You also build with it: Gun II." in html and "Unnamed structure" in html
summary = client.get("/orders/unlisted/summary").get_json()
assert summary["lines"] == len(found()["rows"]) and abs(summary["worth"] - found()["worth"]) < 1
answer = client.post("/holdings/tag", data={"type_id": SCOOP, "back": "unlisted", "hub": "Dodixie"})
assert answer.location.endswith("/orders/unlisted?hub=Dodixie") and report.get_personal_holdings_type_ids() == {SCOOP}, "the Overview's own list"
html = get()
assert ">Scoop II</span>" not in html and "Scoop II &times;19" in html and "Keeping 1" in html
answer = client.post("/holdings/untag", data={"type_id": SCOOP, "back": "unlisted", "hub": "Dodixie"})
assert "/orders/unlisted" in answer.location and ">Scoop II</span>" in get()
assert "/orders" not in client.post("/holdings/tag", data={"type_id": SCOOP}).location, "from the Overview it goes back there"
conn.execute("DELETE FROM character_assets")
conn.execute("DELETE FROM corporation_assets")
conn.commit()
assert "Everything you have to sell is listed." in get()
assert 'href="/orders/unlisted"' in get("/orders")
print("   Keep is the Overview's Not for sale, and comes back here")

print("\nALL CASES PASSED")
