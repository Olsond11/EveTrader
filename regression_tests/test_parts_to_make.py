"""
the maintainer, 2026-12-27: "I know it take T1 if those are profitable to build, but what
about smaller components? I have slots on lower skilled characters that could
always be producing those if it is profitable".

The third side of What to start (parts_to_make.py): what his own builds use that
he could make himself, how many, whether that saves anything, who can start it,
and which skill is missing. From there onto the Build Plan as "own use".
"""
import datetime

import test_support
test_support.install_stubs()
test_support.new_scratch_db()
test_support.block_market_prices({34: 5.0, 35: 10.0, 300: 500.0, 301: 1500.0, 400: 50.0, 410: 100.0, 420: 100.0})

import app as flaskapp
import app_routes.character_data as character_data
import build_plan
import db
import industry_calculator as ic
import market_share
import market_universe as mu
import parts_to_make as p
import standing_orders as so
import station_trading as st
import unlisted
import where_to_sell

character_data.top_up_sales_figures = character_data.refresh_in_background = lambda *a, **k: None
flaskapp.get_or_refresh_character_data = flaskapp.refresh_in_background = lambda *a, **k: None
ANN, BEN, HOME = 1, 2, 60011929
DODIXIE, REGION = mu.HUB_STATIONS["Dodixie"], mu.HUBS["Dodixie"]
SYSTEM = 30002641
TRIT, PYE, GUN1, GUN2, RAM, CHIP, COIL = 34, 35, 300, 301, 400, 410, 420
INDUSTRY, SCIENCE, CHIPS = 3380, 3402, 11453
BP = {GUN1: 1300, GUN2: 1301, RAM: 1400, CHIP: 1410, COIL: 1420}
NAMES = {TRIT: "Tritanium", PYE: "Pyerite", GUN1: "Gun I", GUN2: "Gun II", RAM: "R.A.M.", CHIP: "Chip", COIL: "Coil",
         INDUSTRY: "Industry", SCIENCE: "Science", CHIPS: "Chipmaking", **{bp: f"Blueprint {bp}" for bp in BP.values()}}
now = datetime.datetime.now(datetime.timezone.utc)
ago = lambda days: (now - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")

db.register_character(ANN, "Ann", is_primary=True)
db.register_character(BEN, "Ben", is_primary=False)
conn = db.get_connection()
conn.executemany("INSERT INTO items (type_id, name, volume) VALUES (?, ?, 1.0)", list(NAMES.items()))
conn.executemany("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, ?, 0)",
                 ((HOME, "Aufay V - Moon 1 - Testing Facilities", SYSTEM), (DODIXIE, "Dodixie IX - Moon 20 - Plant", 30002659)))
conn.execute("INSERT INTO corporations (corporation_id, name, fetched_at) VALUES (9, 'Test Corp', 1)")
conn.execute("UPDATE characters SET corporation_id = 9")
conn.commit()
db.set_corp_assets_enabled(True)
for made, blueprint in BP.items():
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity) VALUES (?, 1, ?, ?)",
                 (blueprint, made, 100 if made == RAM else 1))
    conn.execute("INSERT INTO sde_activity_skills (blueprint_type_id, activity_id, skill_type_id, level) VALUES (?, 1, ?, 1)", (blueprint, INDUSTRY))
    conn.execute("INSERT INTO sde_activity_times (blueprint_type_id, activity_id, seconds) VALUES (?, 1, 3600)", (blueprint,))
    conn.execute("INSERT INTO sde_blueprints (blueprint_type_id, max_production_limit) VALUES (?, 1000)", (blueprint,))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (1300, 8, 1301, 10, 0.5)")
for blueprint in (1301, 1410):
    conn.execute("INSERT INTO sde_activity_skills (blueprint_type_id, activity_id, skill_type_id, level) VALUES (?, 1, ?, 3)", (blueprint, CHIPS))
conn.executemany("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, 1, ?, ?)", (
    (1300, TRIT, 100), (1301, GUN1, 1), (1301, CHIP, 10), (1301, RAM, 1), (1301, COIL, 5), (1400, TRIT, 200), (1410, PYE, 10), (1420, PYE, 5)))
for who, chips in ((ANN, 3), (BEN, 1)):
    for skill, level in ((INDUSTRY, 5 if who == ANN else 1), (SCIENCE, 5 if who == ANN else 1), (CHIPS, chips)):
        conn.execute("INSERT INTO character_skills (character_id, skill_type_id, active_skill_level, trained_skill_level, skillpoints_in_skill) "
                     "VALUES (?, ?, ?, ?, 1)", (who, skill, level, level))
for activity in ("manufacturing", "invention", "copying"):
    conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, ?, 0.02, strftime('%s','now'))", (SYSTEM, activity))
conn.commit()
slots = {ANN: 3, BEN: 3}
ic.get_job_slot_status = lambda who: {f"{pool}_slots_{what}": n for pool in ("manufacturing", "science")
                                      for what, n in (("free", slots[who]), ("total", 5), ("used", 5 - slots[who]))}
order = lambda price, left=10 ** 9: {"price": price, "volume_remain": left, "location_id": DODIXIE, "is_buy_order": False}
BOOK = {}
st.peek_recent_hub_caches = st.peek_full_hub_caches = lambda *a, **k: {"Dodixie": BOOK}
st.get_hub_cache_status = lambda: {"has_data": True, "age_seconds": 5, "expires_at": 0, "seconds_remaining": 1, "ttl_seconds": 300}
ic.market_browser.get_item_order_book = lambda type_id, hub: {"sell_orders": BOOK.get(type_id, {}).get("sell", []), "buy_orders": [], "best_sell": None}
market_share.measure = lambda *a, **k: {}
sells_a_day = {}
so.earning_rate = lambda region, type_id, each, volume, shares: {"yours_per_day": sells_a_day.get(type_id, 0.0), "profit_per_day": 0.0, "share_note": "x"}
so.repricing_at = lambda *a: 0.0
near = lambda a, b: abs(a - b) < 0.01
fee = lambda blueprint, runs: ic.estimate_install_cost(blueprint, runs, SYSTEM)["total"]
client = flaskapp.app.test_client()
flat = lambda response: " ".join(response.get_data(as_text=True).split())
ids = iter(range(1000, 9000))


def on_sale(**prices):
    BOOK.clear()
    for type_id, price in {TRIT: 5.0, PYE: 10.0, GUN1: 2000.0, CHIP: 300.0, RAM: 10.0, COIL: 100.0,
                           **{globals()[name.upper()]: price for name, price in prices.items()}}.items():
        if price is not None:
            BOOK[type_id] = {"liquid": True, "buy": [], "sell": [order(price)]}


def original(made, me=0, item=None, quantity=-1, runs=-1, place=HOME):
    conn.execute("INSERT INTO corporation_blueprints (item_id, corporation_id, type_id, location_id, location_flag, quantity, material_efficiency, "
                 "time_efficiency, runs) VALUES (?, 9, ?, ?, 'CorpSAG1', ?, ?, 0, ?)", (item or BP[made] * 10, BP[made], place, quantity, me, runs))
    conn.commit()


def job(made, runs, days, status="delivered", activity=1, blueprint=1):
    conn.execute("INSERT INTO corporation_industry_jobs (job_id, corporation_id, installer_id, activity_id, blueprint_id, blueprint_type_id, product_type_id, "
                 "runs, status, start_date, end_date, facility_id) VALUES (?, 9, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (next(ids), ANN, activity, blueprint, BP[made], made, runs, status, ago(days), ago(days - 1) if status == "delivered" else "2099-01-01T00:00:00Z", HOME))
    conn.commit()


def hangar(type_id, units):
    conn.execute("INSERT INTO corporation_assets (item_id, corporation_id, type_id, location_id, location_flag, location_type, quantity, is_singleton) "
                 "VALUES (?, 9, ?, ?, 'CorpSAG1', 'station', ?, 0)", (next(ids), type_id, HOME, units))
    conn.commit()


def clear(*tables):
    for table in tables:
        conn.execute(f"DELETE FROM {table}")
    conn.commit()


def choose(**how):
    out = p.choose("Dodixie", character_id=ANN, **how)
    return out, {row["product_name"]: row for row in out["rows"] + out["more"]}


print("=" * 72)
print("1. What his builds use, and how many of it to make")
print("=" * 72)
for made in (GUN1, CHIP, RAM):
    original(made)
job(GUN2, 30, 10), job(GUN2, 60, 60), job(GUN2, 500, 91)      # that last one is too long ago
used = p.used_a_day(conn.cursor())
assert used == {GUN1: 1.0, CHIP: 10.0, RAM: 1.0, COIL: 5.0}, used
on_sale()
out, got = choose()
assert p.weeks() == 2 and out["weeks"] == 2
assert {name: (row["runs"], row["units"]) for name, row in got.items()} == {"Gun I": (14, 14), "Chip": (140, 140)}, got
assert near(got["Chip"]["used_a_month"], 300) and got["Chip"]["have"]["total"] == 0
assert out["dearer"] == ["R.A.M."] and [(b["name"], b["a_month"]) for b in out["no_blueprint"]] == [("Coil", 150.0)], out
p.set_weeks(4), p.set_weeks(3)
assert p.weeks() == 4 and choose()[1]["Chip"]["runs"] == 280, "one of the choices or nothing"
p.set_weeks(2)
hangar(CHIP, 50)
job(CHIP, 30, 0.1, "active", blueprint=7)
out, got = choose()
assert got["Chip"]["runs"] == 60 and (got["Chip"]["have"]["on_hand"], got["Chip"]["have"]["in_flight"]) == (50, 30), "less what he has and what is being made"
# (Those thirty used Pyerite, which nobody makes.)
hangar(CHIP, 60)
assert "Chip" not in choose()[1] and choose()[0]["stocked"] == ["Chip"]
# Five guns on the plan will use fifty of those: they aren't there to be had.
original(GUN2, me=0, item=77, quantity=-2, runs=10)
line = build_plan.add_item(GUN2, 5)
out, got = choose()
assert got["Chip"]["runs"] == 50 and got["Chip"]["have"]["claimed"] == 50, got.get("Chip")
build_plan.delete_item(line)
clear("corporation_assets")
conn.execute("DELETE FROM corporation_industry_jobs WHERE status = 'active'")
conn.commit()
conn.execute("DELETE FROM corporation_industry_jobs WHERE runs != 30")
conn.commit()
assert near(p.used_a_day(conn.cursor())[CHIP], 300 / p.LEAST_DAYS), "ten days of jobs are not a rate for ten days"
job(GUN2, 60, 60), job(GUN2, 500, 91)
assert p.used_a_day(conn.cursor()) == used
clear_all, kept = conn.execute("SELECT COUNT(*) FROM corporation_industry_jobs").fetchone()[0], 3
assert clear_all == kept
print("   three months of jobs, two weeks ahead, less what he has and the plan doesn't need")

print("=" * 72)
print("2. Whether that saves anything")
print("=" * 72)
chip = got["Chip"]
out, got = choose()
chip = got["Chip"]
build = 140 * 100.0 + fee(1410, 140)
assert near(chip["batch_cost"], build) and near(chip["saves"], 140 * 300.0 - build) and chip["buy_each"] == 300.0 and chip["today"] is None
assert [row["product_name"] for row in out["rows"]] == ["Chip", "Gun I"] and near(out["earns"], chip["saves"] + got["Gun I"]["saves"]), "the most saved first"
assert near(out["cost"], build + got["Gun I"]["batch_cost"])
on_sale(chip=build / 140 * 1.08)
assert "Chip" in choose()[0]["dearer"], "8% isn't worth a job"
db.set_substitute_min_saving(0.05)
assert "Chip" in choose()[1]
db.set_substitute_min_saving(0.10)
on_sale(chip=None, ram=None)
out, got = choose()
assert [row["product_name"] for row in out["rows"]][:2] == ["Chip", "R.A.M."] and got["Chip"]["saves"] is None and got["Chip"]["buy_each"] is None, (
    "nobody is selling any: his builds stand still without")
assert got["R.A.M."]["runs"] == 1 and got["R.A.M."]["units"] == 100 and near(out["earns"], got["Gun I"]["saves"])
on_sale(pye=None)
hangar(PYE, 450)
conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume) VALUES (?, ?, ?, 10, 10, 10, 5, 50)",
             (REGION, PYE, ago(1)[:10]))
conn.commit()
assert choose()[1]["Chip"]["runs"] == 45, "as many as there is Pyerite for"
clear("corporation_assets")
assert choose()[0]["no_parts"] == ["Chip"]
clear("market_history")
on_sale()
# 300 now, and 150 is normal: about two thirds of the rise is left by then.
for day in range(1, 41):
    conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume) VALUES (?, ?, ?, 150, 150, 150, 5, 50)",
                 (REGION, CHIP, ago(day)[:10]))
conn.commit()
chip = choose()[1]["Chip"]
assert near(chip["buy_each"], 150 + 150 * 0.67) and chip["today"] == {"price": 300.0, "normal": 150.0} and near(chip["saves"], 140 * chip["buy_each"] - build), chip
clear("market_history")
assert choose()[1]["Chip"]["sells"] is None
sells_a_day[CHIP] = 25.0
fees = ic.get_sell_fee_rate(DODIXIE)[0]
assert near(choose()[1]["Chip"]["sells"]["each"], 300 * (1 - fees) - build / 140) and choose()[1]["Chip"]["sells"]["a_day"] == 25.0
sells_a_day.clear()
print("   against buying them, at what they will cost by then, as many as there is material for")

print("=" * 72)
print("3. Who")
print("=" * 72)
out, got = choose()
assert [j["who"] for j in got["Gun I"]["jobs"]] == ["Ben"] and [j["who"] for j in got["Chip"]["jobs"]] == ["Ann"], "Ann is quicker, and the only one for a Chip"
assert got["Gun I"]["takes"] > 13 * 3600 * 0.9 and out["slots_free"] == 6 and out["slots_used"] == 2
assert [(s["skill"], s["level"], s["who"], s["parts"]) for s in out["skills"]] == [("Chipmaking", 3, ["Ben"], ["Chip"])], out["skills"]
gun, copying = [c["name"] for c in build_plan.suggest_characters(1300, 1)], [c["name"] for c in build_plan.suggest_characters(1300, 5)]
assert (gun, copying) == (["Ben", "Ann"], ["Ann", "Ben"]), ("only building goes to the slower one", gun, copying)
assert build_plan.suggest_characters(1301, 1)[0]["name"] == "Ann" and build_plan.suggest_characters(1300, 1, free_slots={ANN: 1, BEN: 0})[0]["name"] == "Ann"
conn.execute("UPDATE character_skills SET trained_skill_level = 0 WHERE character_id = ? AND skill_type_id = ?", (BEN, INDUSTRY))
conn.commit()
assert [(s["skill"], s["parts"]) for s in choose()[0]["skills"]] == [("Industry", ["Gun I"])], "two skills short, as for a Chip, is another matter"
conn.execute("UPDATE character_skills SET trained_skill_level = 1 WHERE character_id = ? AND skill_type_id = ?", (BEN, INDUSTRY))
conn.commit()
slots.update({BEN: 0})
out, got = choose()
assert [j["who"] for j in got["Gun I"]["jobs"]] == ["Ann"] and out["skills"] == [], "Ben has no slot to use it in"
slots.update({ANN: 1})
out, got = choose()
assert [row["product_name"] for row in out["rows"]] == ["Chip"] and [row["product_name"] for row in out["more"]] == ["Gun I"]
assert [j["who"] for j in out["more"][0]["jobs"]] == ["Ben"] and near(out["earns"], got["Chip"]["saves"]), "and who it would go to"
line = build_plan.add_item(GUN2, 1)
hangar(GUN1, 1), hangar(CHIP, 10), hangar(RAM, 1), hangar(COIL, 5)
out, _got = choose()
assert out["rows"] == [] and (out["plan_jobs"], out["plan_kept"]) == (1, 1) and len(out["more"]) == 2, "the plan's own job comes first"
assert len(choose(plan_first=False)[0]["rows"]) == 1
build_plan.delete_item(line)
clear("corporation_assets")
slots.update({ANN: 3, BEN: 3})
conn.execute("UPDATE character_skills SET trained_skill_level = 0, active_skill_level = 0 WHERE skill_type_id = ?", (CHIPS,))
conn.commit()
out, got = choose()
assert "Chip" not in got and out["cannot"] == [("Chip", "Chipmaking 3")] and out["skills"][0]["who"] == ["Ann", "Ben"]
conn.execute("UPDATE character_skills SET trained_skill_level = 3, active_skill_level = 3 WHERE skill_type_id = ? AND character_id = ?", (CHIPS, ANN))
conn.commit()
print("   whoever can't do Tech 2 first, and the one skill somebody is short of")

print("=" * 72)
print("4. What isn't there, and why")
print("=" * 72)
job(CHIP, 10, 1, "active", activity=4, blueprint=14100)
out, got = choose()
assert out["busy"] == ["Chip"] and "Chip" not in got, "being researched"
original(CHIP, item=5, quantity=-2, runs=60)
out, got = choose()
assert got["Chip"]["runs"] == 60 and not got["Chip"]["is_bpo"], "the copy isn't, and it has sixty runs"
conn.execute("DELETE FROM corporation_blueprints WHERE item_id = 5")
conn.execute("DELETE FROM corporation_industry_jobs WHERE activity_id = 4")
conn.commit()
line = build_plan.add_item(CHIP, 5)
assert choose()[0]["planned"] == ["Chip"]
build_plan.delete_item(line)
real, st.peek_recent_hub_caches = st.peek_recent_hub_caches, lambda *a, **k: None
assert p.choose("Dodixie") is None and "depends on what it costs to buy" in flat(client.get("/production?activity=start&side=parts&hub=Dodixie"))
st.peek_recent_hub_caches = real
print("   each with its reason")

print("=" * 72)
print("5. The page")
print("=" * 72)
sells_a_day[CHIP] = 25.0
html = flat(client.get("/production?activity=start&side=parts&hub=Dodixie"))
for said in ('class="active" aria-current="true">Parts</a>', '<option value="2" selected>2 weeks</option>', 'name="part_14100" value="410:1:Chip"',
             "<strong>Chipmaking 3</strong> is the one skill Ben is missing to make Chip.", "You could expect to sell about 25 a day at Dodixie.", "you can buy for about as little"):
    assert said in html, said
assert all(f'aria-label="Make {name}" checked>' in html for name in ("Chip", "Gun I")) and 'data-suggested="140"' in html
sells_a_day.clear()
client.get("/production?activity=start&side=parts&hub=Dodixie&weeks=1")
assert p.weeks() == 1 and 'data-suggested="70"' in flat(client.get("/production?activity=start&side=parts&hub=Dodixie"))
p.set_weeks(2)
assert "Tick at least one row" in flat(client.post("/production/start/parts", data={"hub": "Dodixie"}))
form = {"hub": "Dodixie", "tab": "start", "side": "parts", "item_id": ["14100", "13000"], "runs_14100": "150", "runs_13000": "14",
        "part_14100": "410:1:Chip", "part_13000": "300:1:Gun I", "substitute_buildable": "1"}
html = flat(client.post("/production/shopping_list", data=form))
assert 'aria-current="true">Parts</a>' in html and html.count('<input type="hidden" name="side" value="parts">') == 3 and "Pyerite" in html and db.is_substitute_buildable_enabled()
assert 'name="runs_14100" value="150" data-suggested="140"' in html, "his own number is still there"
html = flat(client.post("/production/start/parts", data=form))
assert "Added to your build plan: Chip x150, Gun I x14." in html and 'aria-current="true">Parts</a>' in html
assert {item["name"]: (item["target_quantity"], item["own_use"]) for item in build_plan.get_plan(with_suggestions=False)} == {"Chip": (150, True), "Gun I": (14, True)}
clear("build_plan_items")
client.post("/production/shopping_list/plan", data={**form, "plan_product": "410:150:Chip"})
client.post("/production/shopping_list/plan", data={**form, "side": "", "tab": "", "plan_product": "300:14:Gun I"})
assert {item["name"]: item["own_use"] for item in build_plan.get_plan(with_suggestions=False)} == {"Chip": True, "Gun I": False}, "from the list made here, and from another"
clear("build_plan_items")
build_plan.add_item(RAM, 100, own_use=True)
assert build_plan.get_plan(with_suggestions=False)[0]["own_use"] is True
clear("build_plan_items")
print("   ticks, weeks, the shopping list, and onto the Build Plan")

print("=" * 72)
print("6. The blueprints he doesn't have")
print("=" * 72)
# "Also I would like the parts section added", to "Do you want Parts to show what
# each of those blueprints would save you, so you can see which are worth buying?"
EVES_OWN = 60001213


def sold(type_id, price, days=range(1, 61), region=REGION, looked=True):
    """What people paid for it on each of those days, by whatever `price` says of the day."""
    conn.execute("DELETE FROM market_history WHERE region_id = ? AND type_id = ?", (region, type_id))
    for day in days:
        each = price(day) if callable(price) else price
        conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume) VALUES (?, ?, ?, ?, ?, ?, 5, 50)",
                     (region, type_id, ago(day)[:10], each, each, each))
    conn.execute("INSERT OR REPLACE INTO market_history_sync (region_id, type_id, fetched_at) VALUES (?, ?, ?)",
                 (region, type_id, now.timestamp() - (0 if looked else 8 * 86400)))
    conn.commit()


def coil():
    row, = choose()[0]["no_blueprint"]
    return row

at_ten = lambda pye: (-(-150 * 5 * 9 // 10) * pye + ic.estimate_install_cost(1420, 150, SYSTEM)["total"]) / 150     # 750 less a tenth
on_sale()
row = coil()
assert (row["a_month"], row["buy"], row["blueprint_name"], row["price"], row["days"], row["buy_it"]) == (150.0, 100.0, "Blueprint 1420", None, None, False)
assert near(row["build"], at_ten(10.0)) and near(row["build_fresh"] - row["build"], 5.0) and near(row["saves"], 150 * (100 - at_ten(10.0))) and near(row["now"], row["saves"])
assert row["worth"] and row["worth_now"] and row["who"] == ["Ben", "Ann"] and row["needs"] == ""
BOOK[1420] = {"liquid": True, "buy": [], "sell": [{**order(9000.0), "location_id": EVES_OWN}, order(9500.0, 1)]}
row = coil()
assert row["price"] == {"price": 9000.0, "hub": "Dodixie", "at_hub": False} and near(row["days"], 9000 / row["saves"] * 30) and row["buy_it"]
other = {1420: {"sell": [{**order(9000.0), "location_id": mu.HUB_STATIONS["Hek"]}]}}
real, st.peek_recent_hub_caches = st.peek_recent_hub_caches, lambda *a, **k: {"Hek": other, "Dodixie": BOOK}
assert coil()["price"]["hub"] == "Dodixie", "as cheap here"
other[1420]["sell"][0]["price"] = 8000.0
assert coil()["price"] == {"price": 8000.0, "hub": "Hek", "at_hub": True}
st.peek_recent_hub_caches = real
BOOK[1420]["sell"] = [{**order(row["saves"] * 3.1), "location_id": EVES_OWN}]
row = coil()
assert 90 < row["days"] < 95 and not row["buy_it"], "more than three months"
BOOK[1420]["sell"] = [order(9000.0)]
# Normally 200, this week 100 with Pyerite three times as dear.
sold(COIL, lambda day: 100.0 if day <= 10 else 200.0), sold(PYE, lambda day: 30.0 if day <= 10 else 10.0)
row = coil()
assert row["buy"] == 200.0 and near(row["build"], at_ten(10.0)) and near(row["saves"], 150 * (200 - at_ten(10.0))), row
assert near(row["now"], 150 * (100 - at_ten(30.0))) and row["worth"] and not row["worth_now"] and not row["buy_it"], "not at this week's prices"
sold(PYE, lambda day: 30.0 if day <= 10 else 10.0, looked=False)
assert near(coil()["now"], 150 * (100 - at_ten(10.0))), "nobody has looked for a week, so what it is for sale at"
sold(COIL, at_ten(10.0) * 1.05), sold(PYE, 10.0)
row = coil()
assert row["saves"] > 0 and not row["worth"] and row["days"] is None and not row["buy_it"], "5% isn't worth a job, with a blueprint or without"
sold(PYE, 10.0, days=())
on_sale(pye=None)
row = coil()
assert (row["saves"], row["build"], row["now"], row["reason"]) == (None, None, None, "nobody is selling Pyerite at Dodixie, and the app doesn't know what people usually pay")
on_sale()
conn.execute("INSERT INTO sde_activity_skills (blueprint_type_id, activity_id, skill_type_id, level) VALUES (1420, 1, ?, 5)", (CHIPS,))
conn.commit()
assert (coil()["who"], coil()["needs"]) == ([], "Chipmaking 5")
conn.execute("DELETE FROM sde_activity_skills WHERE blueprint_type_id = 1420 AND level = 5")
conn.execute("DELETE FROM corporation_blueprints WHERE item_id = 14100")
conn.commit()
sold(COIL, 100.0), sold(CHIP, 300.0), sold(PYE, 10.0)
order_of = lambda: [b["name"] for b in choose()[0]["no_blueprint"]]
assert order_of() == ["Chip", "Coil"], "what saves the most"
BOOK[1420] = {"liquid": True, "buy": [], "sell": [order(9000.0)]}
assert order_of() == ["Coil", "Chip"], "but first the one to buy"
sold(CHIP, 103.0), sold(COIL, 56.0)
del BOOK[1420]
coils, chips = choose()[0]["no_blueprint"]
assert (coils["name"], coils["worth"], chips["worth"]) == ("Coil", True, False) and chips["saves"] > coils["saves"], "and then the ones worth making"
sold(COIL, 100.0)
asked, = p.wants_history("Dodixie")
assert asked == (REGION, {COIL, CHIP, PYE}, 7 * 86400), asked
BOOK[1420] = {"liquid": True, "buy": [], "sell": [order(9000.0)]}
html = flat(client.get("/production?activity=start&side=parts&hub=Dodixie"))
for said in ('data-part="parts-blueprints">Blueprints to buy 1 <span class="muted">of 2</span></button>', "worth it</span>", "openInGame(1420, this)", 'title="At Dodixie itself.">9,000',
             "off a new one that isn't researched yet."):
    assert said in html, said
assert html.count("worth it</span>") == 1 and html.count(">none for sale</span>") == 1
clear("market_history", "market_history_sync")
original(CHIP)
on_sale()
assert p.wants_history("Dodixie") == [(REGION, {COIL, PYE}, 7 * 86400)], "somebody else looks up what he can build"
print("   what each would save, at normal prices and at this week's, and what it costs")

print("=" * 72)
print("7. A line for his own builds")
print("=" * 72)
db.set_build_plan_price_hub("Dodixie")
chip_line = build_plan.add_item(CHIP, 100, own_use=True)
each = 100.0 + fee(1410, 1)
html = flat(client.get("/plan"))
assert f"For your own builds. It <span class=\"good\"" in html and f"saves {(300 - each) * 100:,.0f} ISK on 100</span> against buying: {each:,.2f} to build one, and they sell for 300.00." in html, (
    html[html.find("For your own"):][:600])
assert "100 to start, for your own builds</small>" in html and "What is left to start takes" in html and "You haven't sold any" not in html
assert '<option value="own" selected>own use</option>' in html
on_sale(chip=80.0)
clear("build_economics_cache")
html = flat(client.get("/plan"))
assert f"costs {(each - 80) * 100:,.0f} ISK more on 100</span> against buying" in html and "for your own builds but cheaper to buy</small>" in html
on_sale()
client.post("/plan/update", data={"item_id": chip_line, "target_quantity": 100, "sell_hub": "Hek"})
assert (lambda i: (i["own_use"], i["sell_hub"]))(build_plan.get_plan(with_suggestions=False)[0]) == (False, "Hek")
client.post("/plan/update", data={"item_id": chip_line, "target_quantity": 100})
client.post("/plan/update", data={"item_id": chip_line, "target_quantity": 90, "sell_hub": "own"})
assert (lambda i: (i["own_use"], i["sell_hub"], i["target_quantity"]))(build_plan.get_plan(with_suggestions=False)[0]) == (True, None, 90)
clear("build_economics_cache")
assert "for your own builds" in flat(client.get("/plan"))
# Forty of them are in a job. A gun on the plan can count on those, because
# that is what they are for.
job(CHIP, 40, 0.1, "active", blueprint=7)
build_plan.add_item(GUN2, 5)
needs = lambda: next(m for item in build_plan.get_plan(with_materials=True, hub_name="Dodixie") if item["name"] == "Gun II"
                     for m in item["steps"][-1]["materials"] if m["name"] == "Chip")
assert (needs()["coming"], needs()["to_build"]) == (40, 10), needs()
build_plan.update_item(chip_line, own_use=False)
assert (needs()["coming"], needs()["to_build"]) == (0, 50), "and not on what is made to be sold"
build_plan.update_item(chip_line, own_use=True)
print("   weighed against buying it, and what it makes is there for the others")

print("=" * 72)
print("8. Not something he forgot to list")
print("=" * 72)
clear("corporation_industry_jobs")
job(CHIP, 100, 5), job(GUN1, 100, 5)
hangar(CHIP, 40_000), hangar(GUN1, 40_000)
where_to_sell.set_hubs(["Hek"])
seen = lambda: (sorted(r["name"] for r in unlisted.find("Dodixie")["rows"]),
                sorted(NAMES[line["type_id"]] for line in where_to_sell._what_he_has(conn.cursor())))
assert seen() == (["Gun I"], ["Gun I"]) and unlisted.find("Dodixie")["own_use"] == ["Chip"], seen()
assert "1 left out that is for your own builds." in flat(client.get("/orders/unlisted"))
build_plan.update_item(chip_line, archived=True)
assert seen() == (["Gun I"], ["Gun I"]), "nor when that line is done"
build_plan.add_item(CHIP, 10)
assert seen()[0] == ["Chip", "Gun I"], "until he makes some to sell"
print("   on the two pages for what he has to sell")

print("\nALL CASES PASSED")
