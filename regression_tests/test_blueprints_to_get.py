"""
the maintainer, 2026-12-28: "I would like to bring in an option to include blueprints I
don't own in opportunities and manufacturing. That way I can see which
blueprints are worth picking up that I don't have".

blueprints_to_get.py: which they are, what they would earn, how soon that pays
for the blueprint, and the two pages. And what made room for it: the
Opportunities list read the same 17,000 prices from disk for every job in it.
"""
import datetime
import json
import os
import pathlib
import tempfile

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import app as flaskapp
import app_routes.character_data as character_data
import app_routes.sde_import_routes as import_routes
import blueprints_to_get as b
import db
import industry_calculator as ic
import market_browser
import market_universe as mu
import standing_orders as so
import station_trading as st

character_data.refresh_in_background = lambda *a, **k: None
flaskapp.get_or_refresh_character_data = flaskapp.refresh_in_background = lambda *a, **k: None
ANN, BEN, HOME = 1, 2, 60011929
DODIXIE, REGION, SYSTEM = mu.HUB_STATIONS["Dodixie"], mu.HUBS["Dodixie"], 30002641
EVES_OWN = 60000001                 # a station of EVE's own, somewhere in the region
TRIT, CORE, INDUSTRY, SCIENCE = 34, 500, 3380, 3402
# Item: its blueprint. The Tech 2 ones are each invented from the one before.
MINE, SHIP, GUN1, GUN2, DRONE1, DRONE2, NAVY, RETIRED = 300, 310, 320, 321, 330, 331, 340, 350
BP = {item: item + 1000 for item in (MINE, SHIP, GUN1, GUN2, DRONE1, DRONE2, NAVY, RETIRED)}
NAMES = {TRIT: "Tritanium", CORE: "Datacore", INDUSTRY: "Industry", SCIENCE: "Science", MINE: "Mine", SHIP: "Ship", GUN1: "Gun I",
         GUN2: "Gun II", DRONE1: "Drone I", DRONE2: "Drone II", NAVY: "Navy Ship", RETIRED: "Ship Quafe Edition"}
now = datetime.datetime.now(datetime.timezone.utc)
near = lambda a, z: abs(a - z) < 0.01

print("=" * 72)
print("1. The prices EVE goes by are read once")
print("=" * 72)
folder = tempfile.mkdtemp()
ic.MARKET_PRICES_CACHE_PATH = os.path.join(folder, "prices.json")
prices = lambda trit, built=None: (pathlib.Path(ic.MARKET_PRICES_CACHE_PATH).write_text(json.dumps(
    {"built_at": built or now.timestamp(), "adjusted_price_by_type_id": {str(TRIT): trit, str(CORE): 100.0}})))
prices(5.0)
read, real = [], json.load
json.load = lambda f: read.append(1) or real(f)
assert [ic.pricing.get_adjusted_prices()[TRIT] for _ in range(50)] == [5.0] * 50 and len(read) == 1, read
prices(5.25)
assert ic.pricing.get_adjusted_prices()[TRIT] == 5.25 and len(read) == 2, "and again when there are new ones"
asked = []
ic.pricing.esi_client.fetch_market_prices = lambda: asked.append(1) or [{"type_id": TRIT, "adjusted_price": 7.125}]
prices(5.0, built=1000)
assert ic.pricing.get_adjusted_prices()[TRIT] == 7.125 and asked == [1], "too old is too old"
os.remove(ic.MARKET_PRICES_CACHE_PATH)
assert ic.pricing.get_adjusted_prices()[TRIT] == 7.125 and asked == [1, 1], "a file that is gone isn't remembered"
json.load = real
prices(5.0)
print("   five and a half of the six seconds his list took")

db.register_character(ANN, "Ann", is_primary=True)
db.register_character(BEN, "Ben", is_primary=False)
conn = db.get_connection()
conn.executemany("INSERT INTO items (type_id, name, volume) VALUES (?, ?, 1.0)",
                 [*NAMES.items(), *((BP[item], f"{NAMES[item]} Blueprint") for item in BP)])
conn.executemany("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, ?, 0)",
                 ((HOME, "Aufay V - Moon 1 - Testing Facilities", SYSTEM), (DODIXIE, "Dodixie IX - Moon 20 - Plant", 30002659)))
for item, blueprint in BP.items():
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity) VALUES (?, 1, ?, 1)", (blueprint, item))
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, 1, ?, 1000)", (blueprint, TRIT))
    conn.execute("INSERT INTO sde_activity_skills (blueprint_type_id, activity_id, skill_type_id, level) VALUES (?, 1, ?, 1)", (blueprint, INDUSTRY))
    conn.execute("INSERT INTO sde_activity_times (blueprint_type_id, activity_id, seconds) VALUES (?, 1, 21600)", (blueprint,))
for t1, t2 in ((GUN1, GUN2), (DRONE1, DRONE2)):
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (?, 8, ?, 10, 0.5)", (BP[t1], BP[t2]))
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, 8, ?, 2)", (BP[t1], CORE))
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, 1, ?, 1)", (BP[t2], t1))
    conn.execute("INSERT INTO sde_activity_skills (blueprint_type_id, activity_id, skill_type_id, level) VALUES (?, 8, ?, 3)", (BP[t1], SCIENCE))
for system in (SYSTEM, 30002659):
    for activity in ("manufacturing", "invention", "copying", "researching_material_efficiency"):
        conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, ?, 0.05, strftime('%s','now'))", (system, activity))
conn.executemany("INSERT INTO character_skills (character_id, skill_type_id, trained_skill_level, active_skill_level, skillpoints_in_skill) VALUES (?, ?, ?, 0, 0)",
                 ((ANN, INDUSTRY, 1), (ANN, SCIENCE, 3), (BEN, INDUSTRY, 1), (BEN, SCIENCE, 3)))


def blueprint(item_id, item, owner=ANN, quantity=-1, runs=-1, me=10):
    conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, "
                 "time_efficiency, runs) VALUES (?, ?, ?, ?, ?, ?, 0, ?)", (item_id, owner, BP[item], HOME, quantity, me, runs))
    conn.commit()


blueprint(1, MINE), blueprint(2, DRONE1, owner=BEN)
conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, blueprint_id, blueprint_type_id, product_type_id, runs, status, "
             "start_date, end_date, facility_id, cost) VALUES (50, ?, 1, 1, ?, ?, 1, 'delivered', '2026-10-01T00:00:00Z', '2026-10-01T04:00:00Z', ?, 0)", (ANN, BP[MINE], MINE, HOME))
conn.commit()
order = lambda price, left=10 ** 6, place=DODIXIE: {"price": price, "volume_remain": left, "location_id": place}
BOOK, HEK = {}, {}


def on_sale(**more):
    BOOK.clear(), HEK.clear()
    for item, price in {TRIT: 5.0, CORE: 100.0, MINE: 9000.0, SHIP: 20000.0, GUN1: 15000.0, GUN2: 40000.0, DRONE1: 9000.0, DRONE2: 40000.0,
                        NAVY: 90000.0, RETIRED: 90000.0}.items():
        BOOK[item] = {"liquid": True, "buy": [], "sell": [order(price)]}
    for item, price in {SHIP: 100000.0, GUN1: 30000.0, RETIRED: 1.0, MINE: 1.0, DRONE1: 1.0}.items():
        BOOK[BP[item]] = {"liquid": True, "buy": [], "sell": [order(price, place=EVES_OWN)]}


st.peek_recent_hub_caches = st.peek_full_hub_caches = lambda *a, **k: {"Dodixie": BOOK, "Hek": HEK}
so.repricing_each = lambda *a, **k: 0.0
ic.get_sell_fee_rate = lambda *a, **k: (0.10, 0.05, 0.05, "skills")
on_sale()


def sold(item, a_day, high=None):
    conn.execute("DELETE FROM market_history WHERE type_id = ?", (item,))
    for back in range(1, 31):
        conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume) VALUES (?, ?, ?, 1, ?, 1, 5, ?)",
                     (REGION, item, (now - datetime.timedelta(days=back)).date().isoformat(), high or BOOK[item]["sell"][0]["price"], a_day))
    conn.execute("INSERT OR REPLACE INTO market_history_sync (region_id, type_id, fetched_at) VALUES (?, ?, ?)", (REGION, item, now.timestamp()))
    conn.commit()


def get(**how):
    found, left_out = b.rows("Dodixie", **{"character_id": ANN, **how})
    return {row["product_type_id"]: row for row in found}, left_out

fee = lambda item: ic.estimate_install_cost(BP[item], 1, SYSTEM)["total"]
research = lambda item: ic.estimate_research_job_cost(BP[item], SYSTEM, b.ME_RESEARCH, 0, 10)["total"]

print("=" * 72)
print("2. Which ones")
print("=" * 72)
rows, left_out = get()
assert set(rows) == {SHIP, GUN1, GUN2}, ("not what he has, Ben's Drone or what that is invented into, nor a ship nobody can get", set(rows))
assert left_out == {"loses": 0, "not_sold": 1, "no_price": 0, "tech": 0}, ("the Navy Ship's isn't on the market", left_out)
blueprint(3, SHIP, quantity=-2, runs=5)
rows, _left_out = get()
assert rows[SHIP]["to_get"]["copies"] is True and rows[GUN1]["to_get"]["copies"] is False, "copies run out, an original doesn't"
conn.execute("DELETE FROM character_blueprints WHERE item_id = 3")
blueprint(3, GUN2, quantity=-2, runs=5)
assert set(get()[0]) == {SHIP, GUN1}, "he has those from somewhere: they are among his own"
conn.execute("DELETE FROM character_blueprints WHERE item_id = 3")
conn.commit()
BOOK[SHIP]["sell"] = [order(5000.0)]
assert get()[1]["loses"] == 1 and SHIP not in get()[0]
BOOK[SHIP]["sell"] = [order(5000.0, place=EVES_OWN)]
assert get()[1] == {"loses": 0, "not_sold": 1, "no_price": 0, "tech": 0} and SHIP not in get()[0], "it isn't sold at the hub, so there is no saying"
on_sale()
BOOK.pop(CORE)
assert get()[1]["no_price"] == 1 and GUN2 not in get()[0]
on_sale()
st.peek_recent_hub_caches = lambda *a, **k: None
assert b.rows("Dodixie", ANN) == (None, {})
st.peek_recent_hub_caches = lambda *a, **k: {"Dodixie": BOOK, "Hek": HEK}
print("   an original he can buy, or what he could invent from one")

print("=" * 72)
print("3. What it earns")
print("=" * 72)
rows, _left_out = get()
ship = rows[SHIP]
assert ship["item_id"] == f"t{BP[SHIP]}" and ship["material_efficiency"] == 10 and near(ship["build_cost"], 900 * 5.0 + fee(SHIP)), ship
assert near(ship["net_margin"], 18000.0 - ship["build_cost"]) and ship["to_get"]["price"] == {"price": 100000.0, "hub": "Dodixie", "at_hub": False}
assert near(ship["to_get"]["research"], research(SHIP)) and not ship["to_get"]["invents"] and ship["to_get"]["type_id"] == BP[SHIP]
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_singleton) "
             "VALUES (9, ?, ?, ?, 'Hangar', 'station', 900, 0)", (ANN, TRIT, HOME))
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (9, '2026-10-01T00:00:00Z', ?, 900, 1.0, 1, ?)", (TRIT, HOME))
conn.commit()
import matching
matching.run_matching()
own = {row["product_type_id"]: row for row in ic.scan_manufacturing_opportunities("Dodixie", character_id=ANN)}
assert set(own) == {MINE} and own[MINE]["to_get"] is None and near(own[MINE]["material_cost"], 900 * 1.0), ("his own, at what he paid", own)
assert near(get()[0][SHIP]["build_cost"], ship["build_cost"]), "what he has would be gone after one"
HEK[BP[SHIP]] = {"sell": [order(90000.0, place=mu.HUB_STATIONS["Hek"])]}
assert get()[0][SHIP]["to_get"]["price"] == {"price": 90000.0, "hub": "Hek", "at_hub": True}
# Two attempts for a copy of ten runs at ME 2. Building the Gun I saves two thirds.
gun = rows[GUN2]
assert (gun["material_efficiency"], gun["is_bpo"], gun["to_get"]["invents"], gun["to_get"]["type_id"], gun["to_get"]["price"]["price"]) == (2, False, True, BP[GUN1], 30000.0)
chance = ic.get_invention_probability(BP[GUN1], ANN)["chance"]
invented = (2 * 100.0 + ic.estimate_install_cost(BP[GUN1], 1, SYSTEM, activity_id=8)["total"]) / chance / 10
assert [part["name"] for part in gun["built_parts"]] == ["Gun I"] and near(
    gun["build_cost"], 980 * 5.0 + 900 * 5.0 + fee(GUN1) + fee(GUN2) + invented), (gun["build_cost"], gun["built_parts"])
print("   an original at ME 10, everything at today's prices, and the invention where there is one")

print("=" * 72)
print("4. How soon it is paid back")
print("=" * 72)
to_get = {"price": {"price": 900.0}, "research": 100.0, "invents": False}
assert b.pays_back(to_get, 5.0, 4.0, None) == {"days": 50.0, "cost": 1000.0, "a_day": 20.0, "one_job": False}, "5 on each, 4 a day"
assert b.pays_back(to_get, 5.0, 4.0, 43200) == {"days": 100.0, "cost": 1000.0, "a_day": 10.0, "one_job": True}, "a job makes no more than two"
assert b.pays_back(to_get, 5.0, 4.0, 3600)["a_day"] == 20.0
assert b.pays_back(to_get, 5.0, None, None) is b.pays_back(to_get, -5.0, 4.0, None) is b.pays_back({**to_get, "price": None}, 5.0, 4.0, None) is None
assert get()[0][SHIP]["pays_back"] is None, "nobody has looked up how many sell"
sold(SHIP, 5)
row = get()[0][SHIP]
yours = row["yours_per_day"]
assert 0 < yours < 4 and near(row["pays_back"]["days"], (90000.0 + research(SHIP)) / (row["net_margin"] * yours))
sold(SHIP, 5000)
assert get()[0][SHIP]["pays_back"]["one_job"] and near(get()[0][SHIP]["pays_back"]["a_day"], 4 / 0.96 * row["net_margin"]), "six hours each, less 4% for Industry I"
row = get()[0][SHIP]
assert near(row["profit_per_day"], row["pays_back"]["a_day"]) and row["yours_per_day"] > 100, "one original isn't in two jobs"
sold(GUN2, 5000)
row = get()[0][GUN2]
assert row["pays_back"]["one_job"] and near(row["profit_per_day"], row["net_margin"] * row["yours_per_day"]), "of what he invents he can have as many as he likes"
conn.execute("DELETE FROM market_history WHERE type_id = ?", (GUN2,)), conn.execute("DELETE FROM market_history_sync WHERE type_id = ?", (GUN2,))
conn.commit()
print("   the blueprint and its research, out of what sells or what one job makes")

print("=" * 72)
print("5. Who could")
print("=" * 72)
assert get()[0][GUN2]["skill_gate"]["meets_requirements"] and get()[0][GUN2]["others_can"] == []
conn.execute("UPDATE character_skills SET trained_skill_level = 1 WHERE character_id = ? AND skill_type_id = ?", (ANN, SCIENCE))
conn.commit()
row = get()[0][GUN2]
assert [(m["name"], m["required_level"], m["trained_level"]) for m in row["skill_gate"]["missing"]] == [("Science", 3, 1)] and row["others_can"] == ["Ben"], "inventing it is part of it"
assert get()[0][GUN1]["skill_gate"]["meets_requirements"]
conn.execute("DELETE FROM character_skills WHERE character_id = ?", (BEN,))
conn.commit()
assert get()[0][GUN2]["others_can"] == []
conn.execute("INSERT INTO character_skills (character_id, skill_type_id, trained_skill_level, active_skill_level, skillpoints_in_skill) VALUES (?, ?, 1, 0, 0), (?, ?, 3, 0, 0)", (BEN, INDUSTRY, BEN, SCIENCE))
conn.commit()
print("   and who else, when it isn't the one he picked")

print("=" * 72)
print("6. Opportunities")
print("=" * 72)
flaskapp.app.config["TESTING"] = True
flaskapp._sde_data_present = lambda: True
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200, "ttl_seconds": 300, "age_seconds": 5}
db.set_setting("default_hub", "Dodixie"), db.set_setting("selected_character_id", str(ANN))
started = []
flaskapp.start_times_import_if_needed = lambda: started.append(b.shown())
client = flaskapp.app.test_client()
flat = lambda r: " ".join(r.get_data(as_text=True).split())
page = lambda url="": flat(client.get("/production?activity=opportunities&hub=Dodixie" + url))
html = page()
assert '<option value="mine" selected>My blueprints</option>' in html and "Paid back" not in html and ">Ship<" not in html and "Not shown" not in html and started == [], "as it always was"
html = page("&blueprints=all")
assert started == ["all"] and b.shown() == "all" and ">Mine</span>" in html and ">Ship</a>" in html and ">Paid back in</th>" in html, "and the job times of the others are asked for"
assert 'href="/production?activity=manufacturing&amp;hub=Dodixie&amp;blueprint_item_id=t1310">Ship</a>' in html and f"openInGame({BP[SHIP]}, this)" in html
assert ">90,000</button> <span class=\"muted\">Hek</span>" in html and ">T1 30,000</button>" in html and f"openInGame({BP[GUN1]}, this)" in html
assert "It is 90,000, at Hek itself." in html and "It is invented from a Gun I Blueprint, which you don&#39;t have. That one is 30,000, somewhere in Dodixie&#39;s region." in html or "which you don't have. That one is 30,000, somewhere in Dodixie's region." in html, html[html.find("It is invented"):][:200]
assert "Ben can</span>" in html and html.count('name="item_id"') == 1, "only his own can go on a shopping list"
assert "0 you would usually lose money on; 1 <span" in html and "with a material that has no price" not in html
assert page() == page("&blueprints=nonsense") and b.shown() == "all" and started == ["all"], "it stays as he left it"
html = page("&blueprints=others")
assert started == ["all"] and ">Mine<" not in html and ">Ship</a>" in html and "Make shopping list" not in html and 'name="item_id"' not in html
columns = lambda html: (html.split("<thead>")[1].split("</thead>")[0].count("<th"), html.split('<tr class="band"> <td colspan="')[1].split('"')[0])
assert "Runs left" not in html and columns(html) == (9, "9") and columns(page("&blueprints=all")) == (12, "12"), columns(html)
html = page("&blueprints=others")
sold(GUN1, 0.5)
order_of = lambda html: [name for _at, name in sorted((html.find(f">{name}</a>"), name) for name in ("Ship", "Gun I", "Gun II"))]
assert order_of(page("&opp_sort=payback")) == ["Ship", "Gun I", "Gun II"] and order_of(page("&opp_sort=net_margin_pct"))[-1] == "Gun II", "that is the band nobody has looked up"
html = page("&opp_sort=payback")
assert '<option value="payback" selected>Paid back soonest</option>' in html and "It earns about" in html and "one job at a time, day and night" in html
page("&blueprints=mine")
assert '<option value="net_margin_pct" selected' in page("&opp_sort=payback") and "payback" not in page("&opp_sort=payback").split("<form")[2], "nothing to be paid back"
b.set_shown("others")
BOOK.update({item: {"liquid": True, "sell": [order(1.0)], "buy": []} for item in (SHIP, GUN1, GUN2)})
conn.execute("DELETE FROM market_history")
conn.commit()
assert "Nothing you don't have a blueprint for usually makes money at Dodixie." in page()
on_sale()
sold(SHIP, 5000), sold(GUN1, 0.5)
fetched = []
flaskapp.market_history.get_history = lambda region, type_id, **k: fetched.append(type_id) or []
import esi_client
esi_client.error_budget = lambda: {"remain": 100, "low": False}
client.post("/production/opportunities/fetch_history", data={"hub": "Dodixie", "opp_sort": "payback", "opp_limit": "all"})
assert fetched == [GUN2], ("the one on the page nobody has looked up", fetched)
print("   among his own or by themselves, and never on a shopping list")

print("=" * 72)
print("7. Manufacture")
print("=" * 72)
market_browser.get_item_order_book = lambda type_id, hub: {"sell_orders": BOOK.get(type_id, {}).get("sell", []), "buy_orders": [], "best_sell": None}
job = lambda url="": flat(client.get("/production?activity=manufacturing&hub=Dodixie" + url))
html = job()
assert "5 you don't have</p>" in html and ">Navy Ship Blueprint</button>" in html and "Quafe" not in html and ">Drone II Blueprint</button>" in html and ">Drone I Blueprint</button>" not in html
assert "Mine Blueprint <small" not in html, "only the others"
html = job("&blueprints=all")
assert "Mine Blueprint <small" in html and "5 you don't have</p>" in html
assert "you don't have</p>" not in flat(client.get("/production?activity=me&hub=Dodixie")), "nothing to research on those"
html = job(f"&blueprint_item_id=t{BP[SHIP]}")
stat = lambda html, name: html.split(f"<small>{name}</small>")[1].split("</div>")[0]
assert "of Ship Blueprint at Dodixie prices. You don't have it" in html and f'name="me_t{BP[SHIP]}" min="0" max="10" value="10"' in html
assert "<strong>4,500</strong>" in stat(html, "Materials") and "<strong>100,000</strong>" in stat(html, "Blueprint") and "~" in stat(html, "Paid back in"), stat(html, "Paid back in")
html = job(f"&blueprint_item_id=t{BP[SHIP]}&me_t{BP[SHIP]}=0&runs=3&me_t{BP[GUN2]}=7")
assert "<strong>15,000</strong>" in stat(html, "Materials") and "100,000 for the blueprint. It earns" in html and 'value="0"></label>' in html, "a new one, as it is"
assert 'max="10" value="10"' in job(f"&blueprint_item_id=t{BP[SHIP]}&me_t{BP[SHIP]}=99")
html = job(f"&blueprint_item_id=t{BP[GUN2]}")
assert 'value="2"></label>' in html and "<strong>30,000</strong>" in stat(html, "Tech 1 blueprint") and "sales not looked up" in stat(html, "Paid back in")
assert "Ben can do this, but not the character you have picked." in html and "Gun I is built, not bought" in html
days = lambda runs: b.worked_out(b.candidate(BP[SHIP], "Dodixie", ANN), runs, "Dodixie", None, ANN)["pays_back"]["days"]
assert near(days(1), days(10)), "however many runs he looks at"
sold(SHIP, 1)
assert near(days(1), days(10)), "also when it goes by the sales"
html = job(f"&blueprint_item_id=t{BP[NAVY]}")
assert "not for sale" in stat(html, "Blueprint") and "blueprint not for sale" in stat(html, "Paid back in") and "<strong>4,500</strong>" in stat(html, "Materials"), "for one he finds in a contract"
BOOK[NAVY]["sell"] = []
assert "blueprint not for sale" in job(f"&blueprint_item_id=t{BP[NAVY]}")
BOOK[SHIP]["sell"] = [order(100.0)]
conn.execute("DELETE FROM market_history")
conn.commit()
assert "it loses money" in stat(job(f"&blueprint_item_id=t{BP[SHIP]}"), "Paid back in")
on_sale()
assert "The app doesn't know that blueprint" in job("&blueprint_item_id=t999999").replace("&#39;", "'") and "of Mine Blueprint at Dodixie prices" in job("&blueprint_item_id=1")
st.peek_recent_hub_caches = lambda *a, **k: None
assert "<strong>100,000</strong>" in stat(job(f"&blueprint_item_id=t{BP[SHIP]}"), "Blueprint"), "without the hubs' prices it asks"
st.peek_recent_hub_caches = lambda *a, **k: {"Dodixie": BOOK, "Hek": HEK}
print("   any of them, at any ME")

print("=" * 72)
print("8. Three months of prices, and not today's")
print("=" * 72)
# "Do you want me to make that list rank by three months of prices instead?" "yes" (2026-12-30)


def traded(item, *spells, asked=now):
    """spells: (days back from, to, price, how many a day)"""
    conn.execute("DELETE FROM market_history WHERE type_id = ?", (item,))
    for first, last, price, a_day in spells:
        conn.executemany("INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume) VALUES (?, ?, ?, 1, ?, 1, 5, ?)",
                         [(REGION, item, (asked - datetime.timedelta(days=back)).date().isoformat(), price, a_day) for back in range(first, last, -1)])
    conn.execute("INSERT OR REPLACE INTO market_history_sync (region_id, type_id, fetched_at) VALUES (?, ?, ?)", (REGION, item, asked.timestamp()))
    conn.commit()


def ship():
    return get()[0].get(SHIP)

leaves = lambda price, trit=5.0: price * 0.9 - 900 * trit - fee(SHIP)
traded(SHIP, (90, 1, 20000.0, 10), (1, 0, 60000.0, 4000))
on_sale()
BOOK[SHIP]["sell"] = [order(60000.0)]
row = ship()
assert (row["sell_price"], row["asking_price"], row["sellability"]) == (20000.0, None, "sells") and near(row["net_margin"], leaves(20000.0)), row
assert near(row["daily_volume"], (89 * 10 + 40) / 90), row["daily_volume"]
assert near(row["profit_per_day"], row["net_margin"] * row["yours_per_day"]) and near(row["pays_back"]["a_day"], row["profit_per_day"]), "one day of 4,000 isn't 4,000 a day"
assert near(row["yours_per_day"], so.yours_per_day(REGION, SHIP, row["daily_volume"]))
BOOK[SHIP]["sell"] = [order(21000.0)]
found = [ship(), get()[0][GUN1]]
b.note_today(found, "Dodixie", ANN)
assert near(found[0]["net_margin"], leaves(20000.0)) and near(found[0]["today"]["net_margin"], leaves(21000.0)), found[0]
assert near(found[0]["today"]["net_margin_pct"], leaves(21000.0) / (4500 + fee(SHIP)) * 100) and near(found[1]["today"]["net_margin"], found[1]["net_margin"])
own = ic.scan_manufacturing_opportunities("Dodixie", character_id=ANN)
b.note_today(own, "Dodixie", ANN)
assert "today" not in own[0], "his own are at today's prices already"

BOOK[SHIP]["sell"] = [order(20000.0)]
traded(SHIP, (90, 0, 5000.0, 10))
assert ship() is None and get()[1]["loses"] == 1, "a dear day after three months of losses"
BOOK[SHIP]["sell"] = [order(4000.0)]
traded(SHIP, (90, 5, 20000.0, 10), (5, 0, 4000.0, 10))
assert ship()["sell_price"] == 20000.0, "and a cheap week after three months of making money"
traded(SHIP, (90, 30, 20000.0, 10), (30, 0, 15000.0, 10))
assert ship()["sell_price"] == 15000.0, "but not when it has been like that for a month"
traded(SHIP, (90, 30, 20000.0, 10), (30, 0, 5000.0, 10))
assert ship() is None and get()[1]["loses"] == 1
traded(SHIP, (90, 30, 20000.0, 10), (30, 0, 30000.0, 10))
assert ship()["sell_price"] == 20000.0, "whichever leaves less"
traded(SHIP, (90, 30, 20000.0, 10), (4, 0, 10000.0, 10))
assert ship()["sell_price"] == 20000.0, "four days don't make a month"
traded(SHIP, (90, 30, 20000.0, 10), (5, 0, 10000.0, 10))
assert ship()["sell_price"] == 10000.0
traded(SHIP, (14, 0, 9000.0, 10))
row = ship()
assert row is None, "at 4,000 it loses, and there is no saying what it usually brings"
BOOK[SHIP]["sell"] = [order(9000.0)]
row = ship()
assert (row["sellability"], row["sell_price"]) == ("hardly sells", 9000.0) and near(row["daily_volume"], 140 / 90), row
traded(SHIP, (15, 0, 9000.0, 10))
assert ship()["sellability"] == "sells"
traded(SHIP, (80, 30, 9000.0, 10))
assert (ship()["sellability"], ship()["daily_volume"], ship()["pays_back"]) == ("no recorded sales", None, None)
ago = lambda days: now - datetime.timedelta(days=days)
traded(SHIP, (90, 0, 20000.0, 10), asked=ago(40))
assert ship()["sell_price"] == 20000.0 and near(ship()["daily_volume"], 10), "the days nobody has asked about are not days without sales"
traded(SHIP, (90, 0, 20000.0, 10), asked=ago(50))
row = ship()
assert (row["sell_price"], row["sellability"], row["volume_checked"], row["daily_volume"], row["profit_per_day"], row["pays_back"]) == (
    9000.0, "not checked", False, None, None, None), ("too long ago to say", row)
print("   the middle price of them, or of the last month's when that leaves less")

traded(SHIP, (90, 0, 20000.0, 10))
make = lambda many: (conn.execute("UPDATE sde_blueprint_products SET quantity = ? WHERE product_type_id = ?", (many, SHIP)), conn.commit())
make(4)
row = ship()
assert near(row["net_margin"], leaves(80000.0)) and near(row["profit_per_day"], leaves(80000.0) / 4 * row["yours_per_day"]), "four out of every run"
assert near(row["pays_back"]["a_day"], row["profit_per_day"])
make(1)
traded(TRIT, (90, 0, 8.0, 10 ** 6))
assert near(ship()["net_margin"], leaves(20000.0, 8.0)), "what it is made of too"
traded(TRIT, (90, 30, 8.0, 10 ** 6), (30, 0, 11.0, 10 ** 6))
assert near(ship()["net_margin"], leaves(20000.0, 11.0))
traded(TRIT, (90, 30, 8.0, 10 ** 6), (30, 0, 6.0, 10 ** 6))
assert near(ship()["net_margin"], leaves(20000.0, 8.0))
traded(TRIT, (90, 0, 12.0, 10 ** 6), asked=ago(50))
assert near(ship()["net_margin"], leaves(20000.0, 5.0)), "today's, when it is too long ago to say"
traded(TRIT, (90, 30, 8.0, 10 ** 6), (30, 0, 6.0, 10 ** 6))
gun = get()[0][GUN2]
assert near(gun["build_cost"], (980 + 900) * 8.0 + fee(GUN1) + fee(GUN2) + invented), "and the Tech 1 item in a Tech 2 one"
assert near({row["product_type_id"]: row for row in ic.scan_manufacturing_opportunities("Dodixie", character_id=ANN)}[MINE]["net_margin"],
            own[0]["net_margin"]), "his own go by today's"

BOOK[SHIP]["sell"] = [order(4000.0)]
html = page("&blueprints=others&tech=any&opp_sort=net_margin_pct&opp_limit=all")
of_ship = next(part for part in html.split("<tr") if ">Ship</a>" in part)
assert ">loses today</span>" in of_ship and f"At today's prices a run would lose {-leaves(4000.0):,.0f}." in of_ship.replace("&#39;", "'"), of_ship
assert f"After fees at today's prices: {leaves(4000.0):,.0f}" in of_ship.replace("&#39;", "'")
assert ">20,000</td>" in of_ship and html.count(">loses today</span>") == 1, of_ship
assert "What it usually sold for in the last three months." in html and "over the last three months. Not a promise" in html
html = job(f"&blueprint_item_id=t{BP[SHIP]}&runs=3")
assert f"{leaves(20000.0, 8.0) * 3:,.0f}" in stat(html, "Usual margin") and "at the prices of the last three months" in stat(html, "Paid back in"), stat(html, "Usual margin")
listed_at, on_manufacture = ship()["pays_back"], b.worked_out(b.candidate(BP[SHIP], "Dodixie", ANN), 7, "Dodixie", None, ANN)
assert on_manufacture["pays_back"] == listed_at and on_manufacture["net_margin"] < 0, "the same on both pages"
traded(SHIP, (90, 0, 5000.0, 10))
assert "usually loses money" in stat(job(f"&blueprint_item_id=t{BP[SHIP]}"), "Paid back in")
traded(SHIP, (10, 0, 20000.0, 10))
BOOK[SHIP]["sell"] = [order(20000.0)]
html = page("&blueprints=others&opp_limit=all")
assert "Hardly sells <small>1</small></strong> sold on fewer than 15 days of the last three months" in html, html[html.find("Hardly"):][:200]
assert "Usual margin</small>" not in job(f"&blueprint_item_id=t{BP[SHIP]}")
assert ic.sale_price(ic.as_orders({SHIP: 90000.0}, "Dodixie")["Dodixie"][SHIP]["sell"], "Dodixie", SHIP) == (90000.0, None), "it is what was paid"
assert ic.sale_price([order(90000.0)], "Dodixie", SHIP) == (20000.0, 90000.0)
import market_history as mh
assert mh.steady_volume(REGION, 999) is None and (traded(CORE, (90, 0, 100.0, 0)), mh.steady_volume(REGION, CORE))[1] is None
conn.execute("DELETE FROM market_history"), conn.execute("DELETE FROM market_history_sync")
conn.commit()
on_sale()
print("   on both pages, with today's next to it")

print("=" * 72)
print("9. What it needs to know")
print("=" * 72)
week, month = 7 * 86400, 30 * 86400
assert b.wants_history("Dodixie") == [(REGION, {SHIP, GUN1, GUN2}, week), (REGION, {TRIT, CORE}, month), (REGION, set(), month)], b.wants_history("Dodixie")
BOOK[SHIP]["sell"] = [order(4000.0)]
assert b.wants_history("Dodixie") == [(REGION, {GUN1, GUN2}, week), (REGION, {TRIT, CORE}, month), (REGION, {SHIP}, month)], "it could usually bring more"
on_sale()
st.peek_recent_hub_caches = lambda *a, **k: None
assert b.wants_history("Dodixie") == []
st.peek_recent_hub_caches = lambda *a, **k: {"Dodixie": BOOK, "Hek": HEK}
b.set_shown("mine")
assert b.wants_history("Dodixie") == [], "not while he doesn't look at them"
conn.execute("DELETE FROM sde_activity_times WHERE blueprint_type_id IN (?, ?)", (BP[MINE], BP[NAVY]))
conn.commit()
assert ic.blueprints_without_times() == [BP[MINE]] and ic.blueprints_without_times(True) == [BP[MINE], BP[NAVY]]
imported = []


class Now:
    def __init__(self, target, args, **k):
        self.run = lambda: target(*args)

    def start(self):
        waiting.append(self.run)

waiting = []
import_routes.threading.Thread, real = Now, import_routes.threading.Thread
import_routes._sde_data_present = lambda: True
import_routes.sde_import.import_times = lambda ids: imported.append(ids)
for shown in ("mine", "others", "others"):
    b.set_shown(shown)
    import_routes.start_times_import_if_needed()
    if shown == "mine":
        waiting.pop()()
assert len(waiting) == 1, "one at a time"
waiting.pop()()
assert imported == [[BP[MINE]], [BP[MINE], BP[NAVY]]], imported
import_routes.start_times_import_if_needed()
assert len(waiting) == 1
import_routes.threading.Thread = real
print("   sales figures once a week, and how long each takes to make")

print("=" * 72)
print("10. Without Tech 2, or only that")
print("=" * 72)
# "can you add a way to filter out tech 2 BPCs when needed?" (2026-12-28)
b.set_shown("all"), on_sale()
blueprint(4, DRONE2, quantity=-2, runs=5, me=2)
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (99999, 8, ?, 1, 0.3)", (BP[NAVY],))
conn.execute("INSERT INTO items (type_id, name) VALUES (99999, 'Some Relic')")
conn.commit()
names = {">Mine</span>": "Mine", ">Drone II</span>": "Drone II", ">Ship</a>": "Ship", ">Gun I</a>": "Gun I", ">Gun II</a>": "Gun II"}
listed = lambda html: {name for text, name in names.items() if text in html}
foot = lambda html: html.split('<p class="left-out">')[1].split("</p>")[0].replace("&#39;", "'") if '<p class="left-out">' in html else None
html = page()
assert b.tech() == "any" and listed(html) == set(names.values()) and '<option value="any" selected>Any tech</option>' in html and "hidden:" not in html
html = page("&tech=not2")
assert listed(html) == {"Mine", "Ship", "Gun I"} and '<option value="not2" selected>No Tech 2</option>' in html, listed(html)
assert foot(html).startswith("Tech 2 is hidden: 1 of yours and 1 you have no blueprint for. What you have no blueprint for goes by the prices of the last three months, not today's. Not shown of that: 0 you"), foot(html)
assert listed(page()) == listed(page("&tech=junk")) == {"Mine", "Ship", "Gun I"} and b.tech() == "not2", "it stays as he left it"
headings = lambda html: sum(int(part.split("</small>")[0]) for part in html.split("<tbody>")[1].split("<small>")[1:])
assert headings(html) == 3 and headings(page("&tech=any")) == 5, "the headings count what is there"
assert listed(page("&tech=only2&opp_limit=1")) < {"Drone II", "Gun II"} and len(listed(page("&opp_limit=1"))) == 1, "the first ten are ten of what he asked for"
page("&tech=not2")
html = page("&tech=only2")
assert listed(html) == {"Drone II", "Gun II"} and foot(html).startswith("What isn't Tech 2 is hidden: 1 of yours and 3 you have no blueprint for."), foot(html)
assert "0 <span" in foot(html), "the Navy Ship isn't on the market either, but it is counted once"
html = page("&blueprints=mine")
assert listed(html) == {"Drone II"} and foot(html) == "What isn't Tech 2 is hidden: 1 of yours.", foot(html)
assert listed(page("&tech=not2")) == {"Mine"} and foot(page()) == "Tech 2 is hidden: 1 of yours."
html = page("&tech=any")
assert listed(html) == {"Mine", "Drone II"} and foot(html) is None
html = page("&blueprints=others&tech=not2")
assert listed(html) == {"Ship", "Gun I"} and foot(html).startswith("Tech 2 is hidden: 1 you have no blueprint for. What you"), foot(html)
listing = client.post("/production/shopping_list", data={"hub": "Dodixie", "opp_sort": "net_margin_pct", "opp_limit": "all", "item_id": "1", "runs_1": "1"})
assert listed(flat(listing)) == {"Ship", "Gun I"}, "the list under a shopping list is the same one"
assert {row["product_type_id"] for row in b.rows("Dodixie", ANN)[0]} == {SHIP, GUN1, GUN2} and b.wants_history("Dodixie")[0][1] == {SHIP, GUN1, GUN2}, "their sales are looked up either way"

conn.execute("INSERT INTO items (type_id, name) VALUES (360, '\u4e4c\u9e26\u7ea7'), (1360, '\u4e4c\u9e26\u7ea7\u84dd\u56fe'), (361, 'Zorya\u2019s Gun'), (1361, 'Zorya\u2019s Gun Blueprint')")
conn.executemany("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity) VALUES (?, 1, ?, 1)", ((1360, 360), (1361, 361)))
conn.commit()
assert [row["blueprint_name"] for row in b.names() if row["type_id"] in (1360, 1361)] == ["Zorya\u2019s Gun Blueprint"], "nobody here can get what only the Chinese server had"
conn.execute("DELETE FROM sde_blueprint_products WHERE blueprint_type_id IN (1360, 1361)")
conn.commit()

in_list = lambda html: {name for name in NAMES.values() if f"{name} Blueprint <small" in html or f">{name} Blueprint</button>" in html}
html = job("&blueprints=all")
assert in_list(html) == {"Mine", "Ship", "Gun I", "Navy Ship"} and "2 Tech 2 hidden</p>" in html and "3 you don't have</p>" in html, (in_list(html), "Tech 3 is not Tech 2")
html = job("&tech=only2")
assert in_list(html) == {"Drone II", "Gun II"} and "4 that aren't Tech 2 hidden</p>" in html.replace("&#39;", "'"), in_list(html)
assert "of Ship Blueprint at Dodixie prices" in job(f"&blueprint_item_id=t{BP[SHIP]}") and "of Mine Blueprint at Dodixie prices" in job("&blueprint_item_id=1"), "one he asks for is worked out all the same"
assert "hidden</p>" not in job("&tech=any")
research_tab = flat(client.get("/production?activity=me&hub=Dodixie&tech=only2"))
assert "Mine Blueprint <small" in research_tab and 'name="tech"' not in research_tab, "research has nothing to do with it"
conn.execute("DELETE FROM character_blueprints WHERE item_id = 4")
conn.commit()
html = page("&blueprints=mine")
assert "Nothing here at Dodixie with &ldquo;Only Tech 2&rdquo; picked." in html and "What isn't Tech 2 is hidden: 1 of yours." in html.replace("&#39;", "'"), "and not that none of his can be priced"
html = job()
assert "None of your blueprints are Tech 2." in html and "to see the other 1." in html and "press Refresh" not in html
page("&tech=any")
assert "/production?activity=opportunities&hub=Dodixie" in client.get("/production").headers["Location"].replace("&amp;", "&") and "tech" not in client.get("/production").headers["Location"], "coming back doesn't set it again"
print("   on both pages, for his own and the others, and it says how many it hides")

print("\nALL CASES PASSED")
