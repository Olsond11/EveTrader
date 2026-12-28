"""
Which hub what he has would sell best at (where_to_sell.py, 2026-12-25). The
next hub over paid a quarter more for the middle one of the things the maintainer builds
and traded half as many. A price alone or a number of days alone sends him the
wrong way, and so does a hub nobody has looked at. Only what he has: "which
listed item or items I have built but haven't sold yet."
"""
import datetime
import time

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import app as flaskapp
import app_routes.character_data
import db
import market_share
import market_universe as mu
import report
import standing_orders
import station_trading as st
import where_to_sell as where

ANN, CORP = 1, 98000001
HOME, HEK, JITA = (mu.HUB_STATIONS[name] for name in ("Dodixie", "Hek", "Jita"))
REGION = mu.HUBS
WORKSHOP = 60011929
names = {300: "Gun I", 301: "Shield II", 302: "Probe I", 303: "Hull I", 304: "Drone I", 305: "Old Gun", 306: "Rig I", 307: "Chip I", 310: "Gun II", 1310: "Gun II Blueprint"}
db.register_character(ANN, "Ann", is_primary=True)
conn = db.get_connection()
conn.executemany("INSERT INTO items (type_id, name) VALUES (?, ?)", names.items())
conn.execute("INSERT INTO corporations (corporation_id, name, fetched_at) VALUES (?, 'Test Corp', 1)", (CORP,))
conn.execute("UPDATE characters SET corporation_id = ?", (CORP,))
conn.executemany("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, 1, 0)",
                 ((HOME, "Dodixie IX - Moon 20 - Federation Navy Assembly Plant"), (WORKSHOP, "Aufay V - Moon 1 - Testing Facilities")))
for product in [t for t in names if t < 1000]:
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity) VALUES (?, 1, ?, ?)",
                 (product + 1000, product, 100 if product == 302 else 1))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (1310, 1, 300, 1)")
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (1, ?, 1310, ?, -1, 0, 0, -1)", (ANN, WORKSHOP))
conn.commit()
db.set_corp_assets_enabled(True)
now = datetime.datetime.now(datetime.timezone.utc)
ago = lambda days: (now - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
ids = iter(range(1, 9999))


def job(product, runs, days, status="delivered", activity=1, corp=True):
    table, whose = ("corporation_industry_jobs", "corporation_id, installer_id") if corp else ("character_industry_jobs", "character_id")
    owner = (CORP, ANN) if corp else (ANN,)
    conn.execute(f"INSERT INTO {table} (job_id, {whose}, activity_id, blueprint_id, blueprint_type_id, product_type_id, runs, status, start_date, "
                 f"end_date, facility_id) VALUES (?, {', '.join('?' * len(owner))}, ?, 1, ?, ?, ?, ?, ?, ?, ?)",
                 (next(ids), *owner, activity, product + 1000, product, runs, status, ago(days), ago(days - 1), WORKSHOP))
    conn.commit()


def mine(type_id, units, place=WORKSHOP):
    conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_singleton) "
                 "VALUES (?, ?, ?, ?, 'Hangar', 'station', ?, 0)", (next(ids), ANN, type_id, place, units))
    conn.commit()


def sells(type_id, hub, a_day, price):
    """That many a day in the hub's region for a month, at that price."""
    conn.execute("DELETE FROM market_history WHERE type_id = ? AND region_id = ?", (type_id, REGION[hub]))
    for i in range(1, 31 if a_day else 0):
        conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume) "
                     "VALUES (?, ?, ?, ?, ?, ?, 1, ?)", (REGION[hub], type_id, ago(i)[:10], price, price, price, a_day))
    conn.execute("INSERT OR REPLACE INTO market_history_sync (region_id, type_id, fetched_at) VALUES (?, ?, ?)", (REGION[hub], type_id, time.time()))
    conn.commit()


def order_up(type_id, units, place, region):
    conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, region_id, volume_remain) VALUES (?, ?, 0, 1.0, ?, ?, ?)",
                 (next(ids), type_id, place, region, units))
    conn.commit()


BOOKS = {name: {} for name in mu.HUBS}


def asks(type_id, hub, price, station=None):
    BOOKS[hub][type_id] = {"liquid": True, "buy": [], "sell": [{"price": price, "volume_remain": 1000, "location_id": station or mu.HUB_STATIONS[hub]}]}


st.peek_recent_hub_caches = lambda *a, **k: BOOKS
FEES = {HOME: 0.05, HEK: 0.10, JITA: 0.05}
where.industry_calculator.get_sell_fee_rate = lambda location_id=None: (FEES[location_id], 0.03, FEES[location_id] - 0.03, "test")
standing_orders.repricing_each = lambda price, units, per_day, location: price * 0.01
market_share.measure = lambda: {"items": {}, "typical": {0: (0.5, 40), **{(region, 0): (0.5, 40) for region in REGION.values()}}}

print("=" * 72)
print("1. What waiting costs")
print("=" * 72)
kept = where.kept_while_waiting
assert where.WAITING_COSTS == 0.01 and abs(kept(0, 20) - 0.90) < 1e-12, "sold evenly over twenty days, the price is ten per cent down on average"
assert abs(kept(20, 40) - 0.70) < 1e-12, "behind twenty days' worth of his own, thirty"
assert abs(kept(0, 200) - 0.25) < 1e-12 and kept(100, 300) == 0, "and after a hundred days there is nothing left to lose"
print("   1% a day, over the time they really take to go")

print("=" * 72)
print("2. Which hubs, and what he builds")
print("=" * 72)
assert where.hubs("Dodixie") == ["Dodixie"], "he has never sold anywhere"
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (?, ?, 300, 1, 1.0, 0, ?)", (next(ids), ago(5), HEK))
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (?, ?, 300, 1, 1.0, 1, ?)", (next(ids), ago(5), mu.HUB_STATIONS["Amarr"]))
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (?, ?, 300, 1, 1.0, 0, ?)", (next(ids), ago(95), mu.HUB_STATIONS["Rens"]))
order_up(305, 1, JITA, REGION["Jita"])
assert where.hubs("Dodixie") == ["Dodixie", "Jita", "Hek"], ("where he has sold lately or has an order up, his own first", where.hubs("Dodixie"))
assert where.hubs("Hek") == ["Hek", "Jita"]
where.set_hubs(["Hek", "Nowhere"])
assert where.hubs("Dodixie") == ["Dodixie", "Hek"], "what he ticked"
where.set_hubs([])
assert where.hubs("Dodixie") == ["Dodixie"], "none is an answer"
where.set_hubs(["Hek", "Jita"])
conn.execute("DELETE FROM character_orders")
conn.commit()
job(300, 10, 40)
job(301, 7, 200, corp=False)
job(302, 2, 20, status="active")
job(306, 5, 3, activity=5)
job(305, 5, 3, activity=5, corp=False)
mine(300, 15)
mine(300, 20, HOME)
mine(301, 3)
mine(305, 9)
mine(306, 9)
order_up(300, 4, HOME, REGION["Dodixie"])
order_up(300, 6, HOME, REGION["Dodixie"])
order_up(300, 1, HEK, REGION["Hek"])
order_up(305, 2, HEK, REGION["Hek"])
conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, region_id, volume_remain) VALUES (?, 304, 1, 1.0, ?, ?, 5)", (next(ids), HOME, REGION["Dodixie"]))
conn.commit()
has = lambda: sorted(((line["type_id"], line["station"], line["units"], line["places"], line["kept"]) for line in where._what_he_has(conn.cursor())),
                     key=lambda line: (line[0], line[1] or 0))
assert has() == [(300, None, 35, [(HOME, 20, ["Ann"]), (WORKSHOP, 15, ["Ann"])], 0), (300, HEK, 1, [], 0), (300, HOME, 10, [], 0),
                 (301, None, 3, [(WORKSHOP, 3, ["Ann"])], 0), (305, HEK, 2, [], 0)], (
    "what is up, by station, whoever made it; and what he built that is in a hangar", has())
report.get_personal_holdings_type_ids = lambda: {300}
assert [line[:2] for line in has()] == [(300, HEK), (300, HOME), (301, None), (305, HEK)], "not for sale, except what is for sale"
report.get_personal_holdings_type_ids = lambda: set()
db.set_subtract_committed_enabled(True)
where.build_plan.committed_materials = lambda: {300: {"name": "Gun I", "quantity": 17.2}, 301: {"name": "Shield II", "quantity": 3}}
assert [line for line in has() if line[1] is None] == [(300, None, 17, [(HOME, 17, ["Ann"])], 18)], (
    "less what the Build Plan will use, out of where he builds before where he sells", has())
db.set_subtract_committed_enabled(False)
assert len([line for line in has() if line[1] is None]) == 2, "unless he has that off"
db.set_subtract_committed_enabled(True)
where.build_plan.committed_materials = lambda: {}
print("   where he sells, or what he ticked; what he has listed, and what he built and hasn't sold")

print("=" * 72)
print("3. One item at one hub")
print("=" * 72)
sells(300, "Dodixie", 10, 1e6)
one = lambda hub="Dodixie", units=20, ahead=0, sell=None, **more: where.at_hub(hub, 300, units, ahead, sell if sell is not None else BOOKS[hub].get(300, {}).get("sell"), **more)
asks(300, "Dodixie", 1e6)
got = one()
assert (got["price"], got["volume"], got["checked"], got["from_sales"]) == (1e6, 10, True, False) and abs(got["each"] - 940000) < 1e-6, got
assert abs(got["days"] - 4.25) < 1e-9 and "50% of what trades" in got["share_note"], ("20 at five a day", got)
assert abs(got["worth"] - 20 * 940000 * kept(0, 4.25)) < 1e-3
behind = one(ahead=30)
assert abs(behind["days"] - 10.25) < 1e-9 and abs(behind["worth"] - 20 * 940000 * kept(6, 10.25)) < 1e-3, "after the thirty he has up there"
assert abs(one(listed=True)["each"] - 960000) < 1e-6 and one(listed=True)["days"] == got["days"], "up there already: the broker has been paid"
asks(300, "Dodixie", 3e6)
assert (one()["price"], one()["asking"]) == (1e6, 3e6), "what people pay, not what somebody would like"
asks(300, "Dodixie", 1e6, station=HOME + 1)
nobody = one()
assert (nobody["price"], nobody["from_sales"], nobody["worth"]) == (1e6, True, None) and nobody["each"] and nobody["days"], "nobody selling at the station itself: shown, not judged"
unknown = one("Hek", sell=[{"price": 2e6, "volume_remain": 1, "location_id": HEK}])
assert (unknown["price"], unknown["checked"], unknown["days"], unknown["worth"]) == (2e6, False, None, None) and abs(unknown["each"] - 2e6 * 0.89) < 1e-6, unknown
sells(300, "Hek", 0, 0)
dead = one("Hek", sell=[{"price": 2e6, "volume_remain": 1, "location_id": HEK}])
assert (dead["checked"], dead["days"], dead["worth"]) == (True, None, None), "none sold in a month"
assert one("Jita")["each"] is None and one("Jita")["price"] is None
print("   the station's own fees, his own orders first, and no judging what isn't known")

print("=" * 72)
print("4. Side by side")
print("=" * 72)
conn.execute("DELETE FROM character_orders")
conn.execute("DELETE FROM character_assets")
conn.commit()
for product in (302, 303, 304, 306, 307, 310):
    job(product, 10, 10)
asks(300, "Dodixie", 1e6)
asks(300, "Hek", 1.5e6)                     # better, and as quick
sells(300, "Hek", 10, 1.5e6)
mine(300, 15)
mine(300, 5, HOME)
order_up(300, 10, HOME, REGION["Dodixie"])
for hub, price, a_day in (("Dodixie", 1e6, 100), ("Hek", 1.5e6, 0.2)):      # 301: half as much again, in a hundred days
    asks(301, hub, price)
    sells(301, hub, a_day, price)
mine(301, 7)
for hub, price in (("Dodixie", 10000.0), ("Hek", 12000.0)):                 # 302: a tenth more, and not a million
    asks(302, hub, price)
    sells(302, hub, 1000, price)
mine(302, 200)
asks(303, "Dodixie", 5e6)                   # 303: far better, and nobody has looked how many sell
sells(303, "Dodixie", 100, 5e6)
asks(303, "Hek", 5e7)
mine(303, 1)
asks(304, "Hek", 2e6)                       # 304: nothing known at home
sells(304, "Hek", 100, 2e6)
mine(304, 5)
asks(306, "Hek", 20000.0)                   # 306: nor here, and it is small change
sells(306, "Hek", 100, 20000.0)
order_up(306, 5, HOME, REGION["Dodixie"])
for hub, price in (("Dodixie", 1e8), ("Hek", 1.12e8)):                      # 307: ten millions more, but only 6%
    asks(307, hub, price)
    sells(307, hub, 100, price)
mine(307, 1)
mine(306, 5)                                # and a pile of it, not worth a line
order_up(307, 1, HEK, REGION["Hek"])        # and one that is where it does best
mine(310, 1)                                # 310: nobody sells it anywhere
found = where.compare("Dodixie")
rows = {(r["name"], r["listed_at"] and r["listed_at"][:7]): r for r in found["rows"]}
assert found["hubs"] == ["Dodixie", "Jita", "Hek"] and found["has_prices"] and found["small"] == 1 and set(rows) == {
    ("Gun I", None), ("Gun I", "Dodixie"), ("Shield II", None), ("Probe I", None), ("Hull I", None), ("Drone I", None), ("Rig I", "Dodixie"), ("Chip I", None), ("Chip I", "Unnamed"), ("Gun II", None)}, (found["small"], set(rows))
gun, up = rows["Gun I", None], rows["Gun I", "Dodixie"]
assert (gun["units"], gun["used_for"], gun["now"]) == (20, ["Gun II"], "Dodixie") and (up["units"], up["places"], up["now"]) == (10, [], "Dodixie"), (gun, up)
assert [(p["name"], p["station"], p["units"], p["whose"]) for p in gun["places"]] == [
    ("Aufay V - Moon 1 - Testing Facilities", WORKSHOP, 15, ["Ann"]), ("Dodixie IX - Moon 20 - Federation Navy Assembly Plant", HOME, 5, ["Ann"])]
assert (gun["at"]["Dodixie"]["ahead"], gun["at"]["Dodixie"]["listed"], up["at"]["Dodixie"]["ahead"], up["at"]["Dodixie"]["listed"], up["at"]["Hek"]["listed"]) == (10, False, 0, True, False), (
    "the ones in the hangar go behind the ones that are up, and those behind nothing")
assert gun["best"] == up["best"] == "Hek" and abs(gun["gain"] - (gun["at"]["Hek"]["worth"] - gun["at"]["Dodixie"]["worth"])) < 1e-6 and 8e6 < gun["gain"] < 9e6, gun["gain"]
shield = rows["Shield II", None]
assert (shield["best"], shield["gain"], shield["units"]) == ("Dodixie", 0.0, 7), ("half as much again is not worth a hundred days", shield)
assert rows["Probe I", None]["best"] == "Dodixie" and rows["Chip I", None]["best"] == "Dodixie", "not for a few thousand, nor for six per cent"
assert rows["Chip I", "Unnamed"]["best"] == rows["Chip I", "Unnamed"]["now"] == "Hek" and rows["Gun II", None]["best"] is None
assert rows["Hull I", None]["best"] == "Dodixie", "never to a hub nobody has looked at"
assert (rows["Drone I", None]["best"], rows["Drone I", None]["gain"]) == ("Hek", None) and rows["Rig I", "Dodixie"]["best"] is None
assert [r["name"] for r in found["rows"]][:4] == ["Gun I", "Gun I", "Drone I", "Chip I"], [r["name"] for r in found["rows"]]
assert found["unchecked"] == {"Dodixie": 3, "Jita": 10, "Hek": 2}, found["unchecked"]
order_up(300, 400, HEK, REGION["Hek"])
full = {(r["name"], r["listed_at"]): r for r in where.compare("Dodixie")["rows"]}
assert full["Gun I", None]["best"] == "Dodixie", "Hek is full of his own already"
assert full["Gun I", "Unnamed structure"]["now"] == "Hek", "held against where it is, not against his default hub"
conn.execute("UPDATE character_orders SET location_id = ? WHERE volume_remain = 400", (HEK + 1,))
conn.commit()
stray = [r for r in where.compare("Dodixie")["rows"] if r["units"] == 400][0]
assert (stray["now"], stray["gain"], stray["best"]) == (None, None, "Hek"), "listed where there is no hub: only where it would do best"
conn.execute("UPDATE character_orders SET location_id = ? WHERE volume_remain = 400", (HEK,))
conn.commit()
where.set_hubs([])
only = [r for r in where.compare("Dodixie")["rows"] if r["units"] == 400][0]
assert set(only["at"]) == {"Dodixie", "Hek"} and only["now"] == "Hek", "where it is counts, ticked or not"
where.set_hubs(["Hek", "Jita"])
conn.execute("DELETE FROM character_orders WHERE volume_remain = 400")
conn.commit()
print("   a tenth and a million more, with the wait counted, at a hub that is known")

print("=" * 72)
print("5. The page")
print("=" * 72)
flaskapp.app.config["TESTING"] = True
flaskapp.get_or_refresh_character_data = flaskapp.refresh_in_background = lambda *a, **k: None
app_routes.character_data.top_up_sales_figures = lambda: None      # asks EVE, in the background
flaskapp.set_default_hub("Dodixie")
client = flaskapp.app.test_client()
get = lambda url="/orders/where": " ".join(client.get(url).get_data(as_text=True).split())
html = get()
assert html.count("<tr data-to") == 10 and html.count('<tr data-to="Hek" data-gain="') == 3, html[-6000:]
assert "Better elsewhere 3" in html and "Listed 3" in html and "In a hangar 7" in html and "1 pile in a hangar worth under a million left out." in html
assert "15 at Aufay V - Moon 1 - Testing Facilities, 5 at Dodixie IX" in html and ">Hangar, Aufay +1</td>" in html and ">Listed, Dodixie</td>" in html and "You also build with it: Gun II." in html
assert "50% of what trades is usual for your sell orders. All 20 would take 6 days, after the 10 you have listed there." in html, "what the days go by, in the tip"
assert "after sales tax and repricing (its broker fee is paid)" in html
assert "Nobody has looked up how many sell there yet." in html and "10 of the lines here" in html and "Nobody is selling any at Jita" in html
assert '<input type="checkbox" name="hubs" value="Hek" checked>' in html and '<input type="checkbox" name="hubs" value="Amarr">' in html and 'value="Dodixie"' not in html.split('id="which"')[1].split("</form>")[0]
answer = client.post("/orders/where/hubs", data={"hubs": ["Hek"]})
assert answer.location.endswith("/orders/where") and where.hubs("Dodixie") == ["Dodixie", "Hek"] and "Move to Jita" not in get()
client.post("/orders/where/hubs", data={})
assert "Pick a hub under Hubs" in get()
st.peek_recent_hub_caches = lambda *a, **k: None
cold = get()
assert "Load market prices" in cold and "<tr data-to" not in cold
conn.execute("DELETE FROM character_orders")       # My Orders would ask EVE about those
conn.commit()
for page in ("/orders", "/orders/unlisted"):
    assert 'href="/orders/where"' in get(page), page
for page in (cold, get("/production?activity=start&hub=Dodixie")):
    assert page.count("function warmOpportunitiesCache()") == 1, "the button's script, once"
print("   what each cell goes by, and the hubs he picks")

print("=" * 72)
print("6. Its sales figures, sizes and distances")
print("=" * 72)
where.set_hubs(["Hek", "Jita"])
wants = where.wants_history("Dodixie")
assert wants == [(REGION[hub], {300, 301, 302, 303, 304, 306, 307, 310}, 2 * 86400) for hub in ("Dodixie", "Jita", "Hek")], wants
sized, measured = [], []
mu.ensure_item_volumes_cached = lambda types: sized.append(types)
mu.ensure_jump_counts_cached = lambda pairs: measured.append(pairs)
SYSTEM = {name: ids["system"] for name, ids in mu.TRADE_HUB_IDS.items()}
conn.execute("UPDATE stations SET system_id = ? WHERE location_id = ?", (SYSTEM["Dodixie"], HOME))
conn.execute("UPDATE stations SET system_id = 77 WHERE location_id = ?", (WORKSHOP,))
conn.commit()
where.look_up_for_the_trip("Dodixie")
assert sized == [{300, 301, 302, 303, 304, 306, 307, 310}] and measured == [
    {(start, SYSTEM[hub]) for start in (77, SYSTEM["Dodixie"]) for hub in ("Dodixie", "Jita", "Hek")}], (sized, measured)
print("   for what he has, at every hub he compares")

print("=" * 72)
print("7. One trip")
print("=" * 72)
st.peek_recent_hub_caches = lambda *a, **k: None
assert where.load("Dodixie", "Hek", 100) is None, "not without prices"
st.peek_recent_hub_caches = lambda *a, **k: BOOKS
order_up(300, 10, HOME, REGION["Dodixie"])
for type_id, m3 in ((300, 5), (301, 5), (302, 0.1), (303, 5), (304, 50), (306, 5), (307, 5)):
    conn.execute("UPDATE items SET volume = ? WHERE type_id = ?", (m3, type_id))
conn.execute("INSERT INTO jump_routes (origin_system_id, destination_system_id, jumps) VALUES (77, ?, 5), (?, ?, 8)", (SYSTEM["Hek"], SYSTEM["Dodixie"], SYSTEM["Hek"]))
conn.commit()
trip = where.load("Dodixie", "Hek", 1000)
lines = {(line["name"], stop["name"][:5], line["listed"]): line for stop in trip["stops"] for line in stop["lines"]}
assert set(lines) == {("Gun I", "Aufay", False), ("Gun I", "Dodix", False), ("Gun I", "Dodix", True), ("Probe I", "Aufay", False), ("Drone I", "Aufay", False)}, (
    "what is better there, from wherever it is; and what is only a little better comes along", set(lines))
assert lines["Probe I", "Aufay", False]["by_the_way"] and not lines["Gun I", "Aufay", False]["by_the_way"]
assert [(stop["name"][:5], stop["jumps"]) for stop in trip["stops"]] == [("Aufay", 5), ("Dodix", 8)] and trip["jumps"] == 8
assert trip["m3"] == trip["all_m3"] == 30 * 5 + 200 * 0.1 + 5 * 50 and not trip["later"] and not trip["unmeasured"], trip["m3"]
assert lines["Gun I", "Aufay", False]["whose"] == ["Ann"] and lines["Gun I", "Aufay", False]["used_for"] == ["Gun II"]
guns = [line for line in lines.values() if line["name"] == "Gun I"]
alone = where.at_hub("Hek", 300, 30, 0, BOOKS["Hek"][300]["sell"])["worth"]
assert abs(sum(line["worth"] for line in guns) - alone) < 1, ("the second lot waits for the first one", sum(line["worth"] for line in guns), alone)
assert lines["Drone I", "Aufay", False]["gain"] is None and abs(trip["gain"] - sum(line["gain"] or 0 for line in lines.values())) < 1e-6 and trip["gain"] < trip["worth"]
print("   from every station, and the same thing twice waits for itself")

def took(m3):
    trip, units = where.load("Dodixie", "Hek", m3), {}
    for stop in trip["stops"]:
        for line in stop["lines"]:
            units[line["name"]] = units.get(line["name"], 0) + line["take"]
    left = {}
    for line in trip["later"]:
        left[line["name"]] = left.get(line["name"], 0) + line["take"]
    return trip["m3"], units, left, trip["all_m3"]


assert took(130) == (130, {"Gun I": 26}, {"Gun I": 4, "Drone I": 5, "Probe I": 200}, 420), took(130)
assert took(170) == (170, {"Gun I": 30, "Probe I": 200}, {"Drone I": 5}, 420), ("what is too big makes way for what isn't", took(170))
assert took(152)[1:3] == ({"Gun I": 30}, {"Drone I": 5, "Probe I": 200}), "twenty probes of the two hundred aren't worth the bother"
assert where.load("Dodixie", "Hek", 1)["stops"] == [], "nothing fits"
print("   the most ISK for a cubic metre first, as many as fit")

key = lines["Gun I", "Dodix", True]["key"]
less = where.load("Dodixie", "Hek", 1000, leave={WORKSHOP}, skip={key})
assert [stop["leave"] for stop in less["stops"]] == [False, True] and less["m3"] == less["all_m3"] == 5 * 5, less["m3"]
assert [(line["listed"], line["skip"], line["take"]) for line in less["stops"][0]["lines"]] == [(False, False, 5), (True, True, 0)]
conn.execute("UPDATE items SET volume = NULL WHERE type_id = 304")
conn.commit()
assert where.load("Dodixie", "Hek", 1000)["unmeasured"] == ["Drone I"]
home = where.load("Dodixie", "Dodixie", 10 ** 6)
got = {line["name"]: line for stop in home["stops"] for line in stop["lines"]}
assert set(got) == {"Shield II", "Probe I", "Hull I", "Chip I"} and all(line["gain"] is None and not line["listed"] for line in got.values()) and home["gain"] == 0, (
    "to his own hub: what is in a hangar elsewhere and sells best there", set(got))
mine(306, 500, HEK)
assert not any(line["name"] == "Rig I" for stop in where.load("Dodixie", "Hek", 10 ** 6)["stops"] for line in stop["lines"]), "it is there already"
conn.execute("DELETE FROM character_assets WHERE location_id = ?", (HEK,))
conn.commit()
print("   not by a station he passes over, nor what he leaves; and to his own hub what he built elsewhere")

page = lambda url: " ".join(client.get(url).get_data(as_text=True).split())
flaskapp.LAST_SCAN_PARAMS["cargo_m3"] = 777
html = page("/orders/where/load?hub=Hek")
assert 'name="m3" value="777"' in html and "Take to Hek" in html and "Cancel your order" in html and "by the way</span>" in html and "8 jumps" in html
assert "size not known yet" in html and 'data-stop="%d"' % WORKSHOP in html and f'data-line="{key}"' in html
html = page(f"/orders/where/load?hub=Hek&m3=60.5&leave={WORKSHOP},x&skip={key}")
assert 'name="m3" value="60.5"' in html and "not going by" in html and where.cargo_m3() == 60.5 and where.not_going_by() == {WORKSHOP}
assert "not going by" in page("/orders/where/load?hub=Hek"), "remembered"
assert 'name="m3" value="60.5"' in page("/orders/where/load?hub=Hek&m3=nan&leave="), "nonsense changes nothing"
assert where.not_going_by() == set()
for url in ("/orders/where/load?hub=Nowhere", "/orders/where/load"):
    assert client.get(url).location.endswith("/orders/where"), url
assert 'href="/orders/where/load?hub=Hek"' in page("/orders/where")
conn.execute("INSERT INTO cargo_profiles (name, cargo_m3) VALUES ('My Epithal', 6000)")
conn.commit()
assert " selected>My Epithal (6,000 m&sup3;)" in page("/orders/where/load?hub=Hek&m3=6000") and "Gallente haulers" in page("/orders/where/load?hub=Hek")
st.peek_recent_hub_caches = lambda *a, **k: None
assert client.get("/orders/where/load?hub=Hek").location.endswith("/orders/where"), "that page has the button for prices"
print("   and the page remembers the ship and the stations")

print("\nALL CASES PASSED")
