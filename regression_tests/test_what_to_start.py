"""
What to start: the free job slots, filled with what is worth building
(2026-12-24). The maintainer had 40 of 48 manufacturing slots empty and the blueprints
for 32 things that sell and that he had none of.

What a run costs and earns is made up here; test_building_the_t1 and
test_price_people_pay have those. This is about the picking: how many, which
first, who, and what is left out and why.
"""
import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import app as flaskapp
import build_plan
import db
import industry_calculator as ic
import restock
import standing_orders as so
import what_to_start as w

ANN, BEN, CORP, HOME = 1, 2, 98000001, 60011866
SELLS, UNCHECKED = so.SELLABILITY_SELLS, so.SELLABILITY_UNCHECKED
db.register_character(ANN, "Ann", is_primary=True)
db.register_character(BEN, "Ben", is_primary=False)
conn = db.get_connection()
conn.execute("INSERT INTO corporations (corporation_id, name, fetched_at) VALUES (?, 'Test Corp', 1)", (CORP,))
conn.execute("UPDATE characters SET corporation_id = ?", (CORP,))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Dodixie IX', 30002659, 0)", (HOME,))
conn.execute("INSERT INTO items (type_id, name) VALUES (3380, 'Industry')")
conn.execute("INSERT INTO character_skills (character_id, skill_type_id, active_skill_level, trained_skill_level, skillpoints_in_skill) VALUES (?, 3380, 5, 5, 256000)", (ANN,))
conn.commit()
db.set_corp_assets_enabled(True)
restock.set_target_cover_days(7)

slots = {ANN: 4, BEN: 4}
ic.get_job_slot_status = lambda who: {"manufacturing_slots_free": slots[who], "manufacturing_slots_total": 5, "manufacturing_slots_used": 5 - slots[who],
                                      "science_slots_free": 0, "science_slots_total": 1, "science_slots_used": 1}
reprice = {}
# By item, which reprice_drag isn't told.
now_for, real_repricing = [None], w.repricing
w.repricing = lambda row, units: (now_for.__setitem__(0, row["product_type_id"]), real_repricing(row, units))[1]
asked_days = []
so.reprice_drag = lambda value, days, location_id=None: asked_days.append(days) or {"total": reprice[now_for[0]] * value} if now_for[0] in reprice else None
rows = []


def item(n, name, earns, a_day, cost=100.0, per_run=1, copies=None, cap=1000, me=0, band=SELLS, mine=None, busy=False, blueprint=None, hours=None, te=0):
    """Something he can build: `earns` on a run, and he'd sell `a_day`. copies is the runs on each, or None for an original. hours is for one run."""
    blueprint = blueprint or 1000 + n
    conn.execute("INSERT OR IGNORE INTO items (type_id, name) VALUES (?, ?), (?, ?)", (n, name, blueprint, name + " Blueprint"))
    conn.execute("INSERT OR IGNORE INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity) VALUES (?, 1, ?, ?)",
                 (blueprint, n, per_run))
    conn.execute("INSERT OR REPLACE INTO sde_blueprints (blueprint_type_id, max_production_limit) VALUES (?, ?)", (blueprint, cap))
    for i, runs in enumerate(copies or [-1]):
        conn.execute("INSERT INTO corporation_blueprints (item_id, corporation_id, type_id, location_id, location_flag, quantity, material_efficiency, "
                     "time_efficiency, runs) VALUES (?, ?, ?, ?, 'CorpSAG1', ?, ?, ?, ?)",
                     (blueprint * 100 + i, CORP, blueprint, HOME, -2 if copies else -1, me, te, runs))
    if hours:
        conn.execute("INSERT OR REPLACE INTO sde_activity_times (blueprint_type_id, activity_id, seconds) VALUES (?, 1, ?)", (blueprint, hours * 3600))
    conn.commit()
    rows.append({
        "item_id": blueprint * 100, "blueprint_type_id": blueprint, "blueprint_name": name + " Blueprint", "product_type_id": n, "product_name": name,
        "is_bpo": not copies, "runs_available": sum(copies) if copies else None, "in_use": busy, "in_use_until": None, "material_efficiency": me,
        "location_name": "Dodixie IX", "is_corp_owned": mine is None, "character_id": mine, "build_cost": cost, "sell_price": (cost + earns) / per_run,
        "units_per_run": per_run, "net_margin": earns - 0.5, "repricing": 0.5, "sellability": band, "yours_per_day": a_day, "asking_price": None, "built_parts": [],
        "short_parts": [], "thin_order_book": False, "sell_fee_rate": 0.05, "at_normal": None,
        "daily_volume": a_day and a_day * 4, "share_note": "a quarter is usually yours"})


def start(**how):
    out = w.choose("Dodixie", character_id=ANN, **how)
    return out, {r["product_name"]: r for r in out["rows"]}


def clear():
    rows.clear()
    for table in ("corporation_blueprints", "character_assets", "build_plan_items", "corporation_industry_jobs", "character_orders", "sde_activity_times"):
        conn.execute(f"DELETE FROM {table}")
    conn.commit()
    slots.update({ANN: 4, BEN: 4})
    reprice.clear()


can_make, dearer = {}, {}
ic.cost_of_runs = lambda row, runs, hub: (min(runs, can_make.get(row["product_name"], runs)), {
    **row, "build_cost": row["build_cost"] + dearer.get(row["product_name"], 0.0), "net_margin": row["net_margin"] - dearer.get(row["product_name"], 0.0)})
ic.scan_manufacturing_opportunities = lambda *a, **k: None
assert w.choose("Dodixie") is None, "no prices: can't say, which is not the same as nothing to build"
ic.scan_manufacturing_opportunities = lambda *a, **k: list(rows)

print("=" * 72)
print("1. How many")
print("=" * 72)
item(1, "Launcher", 50.0, 3.0)
item(2, "Ammo", 50.0, 250.0, per_run=100)
out, got = start()
assert (got["Launcher"]["runs"], got["Launcher"]["units"]) == (21, 21), "a week of what he could sell"
assert (got["Ammo"]["runs"], got["Ammo"]["units"]) == (18, 1800), "1,750 of them, in runs of 100"
assert got["Launcher"]["batch_cost"] == 2100.0 and got["Launcher"]["batch_earns"] == 1050.0 and got["Launcher"]["lasts_days"] == 7.0
assert (out["cost"], out["earns"]) == (2100.0 + 1800.0, 1050.0 + 900.0) and out["slots_used"] == 2
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_singleton) "
             "VALUES (1, ?, 1, ?, 'Hangar', 'station', 5, 0)", (ANN, HOME))
conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, region_id, volume_remain) VALUES (1, 1, 0, 1.0, ?, 10000032, 4)", (HOME,))
conn.execute("INSERT INTO corporation_industry_jobs (job_id, corporation_id, installer_id, activity_id, blueprint_id, blueprint_type_id, product_type_id, runs, "
             "status, start_date, end_date, facility_id) VALUES (1, ?, ?, 1, 5, 1001, 1, 2, 'active', '2026-12-20T00:00:00Z', '2099-01-01T00:00:00Z', ?)", (CORP, ANN, HOME))
conn.commit()
out, got = start()
assert got["Launcher"]["runs"] == 21 - 5 - 4 - 2 and got["Launcher"]["have"]["total"] == 11, "less what he has: in the hangar, on the market, in a job"
conn.execute("UPDATE character_orders SET volume_remain = 14")
conn.commit()
out, got = start()
assert "Launcher" not in got and out["stocked"] == ["Launcher"], out
clear()
item(3, "Museum piece", 9e6, 0.03)
item(4, "Slow one", 50.0, 0.05)
out, got = start()
assert out["slow"] == ["Museum piece"] and got["Slow one"]["runs"] == 1, "33 days to sell one, and 20"
print("   a week of sales, less what he has; not what takes over a month to sell")

# One run is cheap out of what he has in the hangar. What it costs is what all
# of them cost, and there may not be enough for all of them (2026-12-27).
clear()
item(5, "Scarce", 50.0, 3.0)
item(6, "Dearer", 50.0, 3.0)
item(7, "Not worth it", 50.0, 3.0)
item(8, "Nothing to make it of", 50.0, 3.0)
can_make.update({"Scarce": 5, "Nothing to make it of": 0})
dearer.update({"Dearer": 20.0, "Not worth it": 45.0})
out, got = start()
assert (got["Scarce"]["runs"], got["Scarce"]["runs_wanted"]) == (5, 21) and set(got) == {"Scarce", "Dearer"}, got
assert (got["Dearer"]["batch_cost"], got["Dearer"]["batch_earns"]) == (21 * 120.0, 21 * 30.0)
assert out["thin"] == ["Not worth it"] and out["no_parts"] == ["Nothing to make it of"]
can_make.clear(), dearer.clear()
print("   at what the whole batch costs, and no more than there are materials for")

print("=" * 72)
print("2. Which first")
print("=" * 72)
clear()
item(1, "Fat and slow", 300.0, 0.1)               # one run: 300, but only 0.7 of it in a week
item(2, "Thin and fast", 10.0, 100.0)             # 700 runs, 7,000
item(3, "Six copies", 20.0, 8.0, copies=[10] * 6)  # 56 runs, 1,120 over six jobs: 187 a job
item(4, "One job", 100.0, 1.0)                     # 700 in one
slots.update({ANN: 3, BEN: 0})
out, got = start()
assert set(got) == {"Thin and fast", "One job", "Fat and slow"} and out["waiting"] == ["Six copies"], (list(got), out["waiting"])
six, = out["more"]
assert (six["runs"], len(six["jobs"]), {j["who"] for j in six["jobs"]}, six["runs_wanted"]) == (56, 6, {"Ann"}, None), "and that one as if there were slots: all of it, by the best for it"
assert abs(six["batch_earns"] - 1120.0) < 1e-6 and six["lasts_days"] == 7.0 and (out["slots_used"], out["cost"]) == (3, 100.0 * (1 + 700 + 7)), "not in what the ticked ones come to"
assert [r["product_name"] for r in out["rows"]] == ["Thin and fast", "One job", "Fat and slow"], "shown by what each earns"
slots.update({ANN: 5, BEN: 0})
out, got = start()
assert got["Six copies"]["runs"] == 20 and got["Six copies"]["runs_wanted"] == 56 and len(got["Six copies"]["jobs"]) == 2, "what is left of the slots"
assert got["Thin and fast"]["runs_wanted"] is None and out["slots_used"] == 5
assert [r["product_name"] for r in out["rows"]] == ["Thin and fast", "One job", "Six copies", "Fat and slow"], "though it was picked last"
reprice.update({2: 0.043, 4: 0.2})
out, got = start()
assert abs(got["Thin and fast"]["batch_earns"] - (7000.0 - 0.043 * 700 * 110.0)) < 1e-6 and out["thin"] == [], "what repricing costs comes off"
now_for[0] = 2
real_repricing({"yours_per_day": 4.0, "sell_price": 1000.0, "sell_hub": "Dodixie"}, 20)
assert asked_days[-1] == 5.25, "over the days they take to sell"
reprice.update({2: 0.06})
out, got = start()
assert out["thin"] == ["Thin and fast"], "10% before that, 3.4% after: not worth a job"
clear()
item(8, "Big run", 9000.0, 40.0, per_run=1000)      # 280 of its 1,000 in a week: 2,520
item(9, "Small run", 3000.0, 0.14)
slots.update({ANN: 1, BEN: 0})
out, got = start()
assert list(got) == ["Small run"], "what is still there after the week isn't earned in it"
clear()
item(1, "Launcher", 50.0, 3.0, copies=[6, 4])
out, got = start()
assert (got["Launcher"]["runs"], got["Launcher"]["runs_wanted"], len(got["Launcher"]["jobs"])) == (10, 21, 2), "his copies have ten runs between them"
clear()
item(1, "A day each", 100.0, 1.0, hours=24)              # Ann takes 134 hours, and three to collect: 5 an hour
item(2, "Minutes", 10.0, 1.0, hours=0.1)                 # 34 minutes, but he isn't back for ten hours: 7
item(3, "Never timed", 50.0, 1.0)                        # as long as the average job here, 28 hours: 11
item(4, "Three jobs", 90.0, 1.0, cap=3, hours=1, te=20)  # an hour or two each, so three times ten: 21
order = []
for free in (3, 4, 5, 6):
    slots.update({ANN: free, BEN: 0})
    order.append(set(start()[1]))
assert order == [{"Three jobs"}, {"Three jobs", "Never timed"}, {"Three jobs", "Minutes", "Never timed"},
                 {"Three jobs", "Minutes", "Never timed", "A day each"}], order
out, got = start()
quick = 0.8 * 3600                                        # Ann has Industry V
assert abs(got["A day each"]["takes"] - 168 * quick) < 1e-6 and got["Never timed"]["takes"] is None
assert [round(j["seconds"]) for j in got["Three jobs"]["jobs"]] == [round(3 * .8 * quick), round(3 * .8 * quick), round(.8 * quick)], "the blueprint's TE 20 too"
assert got["Three jobs"]["takes"] == got["Three jobs"]["jobs"][0]["seconds"], "the longest"
clear()
item(1, "Seven trips", 110.0, 1.0, cap=1, hours=1)
item(2, "One trip", 100.0, 1.0, hours=1)
slots.update({ANN: 1, BEN: 0})
assert list(start()[1]) == ["One trip"], "the same work, but seven jobs to come back for"
clear()
item(1, "Quick and small", 100.0, 1.0, hours=0.01)
item(2, "A night's work", 150.0, 1.0, hours=1)          # 5.6 hours of it
item(3, "Seven small jobs", 1200.0, 1.0, cap=1, copies=[1] * 7, hours=0.01)
slots.update({ANN: 0, BEN: 0})
out, got = start()
assert [r["product_name"] for r in out["more"]] == ["Seven small jobs", "A night's work", "Quick and small"] == out["waiting"], "by what each earns, like the others"
slots.update({ANN: 1})
assert list(start()[1]) == ["Seven small jobs"], "1,200 a job"
rows[-1].update(net_margin=140.0 - 0.5)
assert list(start()[1]) == ["A night's work"], "140 a job, and ten hours is one job, however short it is"
slots.update({ANN: 0})
assert start()[0]["waiting"] == ["A night's work", "Seven small jobs", "Quick and small"], "980 is more than 700"
clear()
item(1, "Eight hours", 105.0, 1.0, hours=8 / 5.6)
item(2, "One hour", 100.0, 1.0, hours=1 / 5.6)
slots.update({ANN: 0, BEN: 0})
slots.update({ANN: 1})
assert list(start()[1]) == ["One hour"], "eight, and three until he collects it: that is eleven"
slots.update({ANN: 0})
item(3, "Another", 100.0, 1.0)
item(4, "Too dear", 100.0, 1.0, cost=9000.0)
assert "Too dear" in start(isk_limit=10.0)[0]["thin"] and len(start(isk_limit=10.0)[0]["more"]) == 3, "his limit is for what is ticked"
print("   by what a job he starts earns in that week, after repricing, and 5% at least")

print("=" * 72)
print("2b. A price far above normal")
print("=" * 72)
clear()
item(1, "Fluke", 200.0, 1.0)                             # sells for 300, and for 120 normally
rows[-1].update(at_normal={"price": 120.0, "net_margin": 20.0 - 0.2}, sell_price=300.0)
item(2, "Steady", 150.0, 1.0)
slots.update({ANN: 1, BEN: 0})
out, got = start()
assert list(got) == ["Steady"], "a third of the difference is gone by the time he sells them"
fluke, = out["more"]
assert abs(fluke["sell_price"] - 240.6) < 1e-9 and fluke["today"] == {"price": 300.0, "net_margin": 199.5}, fluke["today"]
assert abs(fluke["batch_earns"] - 7 * (19.8 + 179.7 * 0.67 + 0.5 * 240.6 / 300)) < 1e-6, fluke["batch_earns"]
rows[0].update(at_normal={"price": 50.0, "net_margin": -395.0})
assert start()[0]["thin"] == ["Fluke"] and not start()[0]["more"], "3% with what is left of it"
rows[0].update(at_normal={"price": 50.0, "net_margin": -450.0})
out, got = start()
assert not out["thin"] and not out["more"], "a loss"
assert not start()[1]["Steady"]["today"]
print("   counts for what is usually left of it")

print("=" * 72)
print("3. Who")
print("=" * 72)
clear()
item(1, "Launcher", 50.0, 3.0, cap=7)
conn.execute("INSERT INTO sde_activity_skills (blueprint_type_id, activity_id, skill_type_id, level) VALUES (1001, 1, 3380, 4)")
conn.commit()
slots.update({ANN: 2, BEN: 4})
out, got = start()
assert [(j["who"], j["runs"]) for j in got["Launcher"]["jobs"]] == [("Ann", 7), ("Ann", 7)] and got["Launcher"]["runs_wanted"] == 21, "Ben can't build it"
conn.execute("DELETE FROM sde_activity_skills")
conn.commit()
out, got = start()
assert [j["who"] for j in got["Launcher"]["jobs"]] == ["Ann", "Ann", "Ben"], "the quicker one first, then whoever has a slot"
item(2, "Ben's own", 5000.0, 3.0, mine=BEN)
out, got = start()
assert {j["who"] for j in got["Ben's own"]["jobs"]} == {"Ben"}, "nobody else can use his blueprint"
slots.update({ANN: 4, BEN: 0})
out, got = start()
assert out["waiting"] == ["Ben's own"] and "Launcher" in got
conn.execute("INSERT INTO sde_activity_skills (blueprint_type_id, activity_id, skill_type_id, level) VALUES (1002, 1, 3380, 5)")
conn.commit()
out, got = start()
assert out["cannot"] == [("Ben's own", "Industry 5")], out["cannot"]
conn.execute("DELETE FROM sde_activity_skills")
conn.commit()
first = lambda free: build_plan.suggest_characters(1001, build_plan.MANUFACTURING, free_slots=free)[0]
assert (first({ANN: 0, BEN: 2})["name"], first({ANN: 1, BEN: 2})["name"], first({ANN: 0, BEN: 2})["free_slots"]) == ("Ben", "Ann", 2)
print("   whoever has the skills, a slot, and the blueprint")

print("=" * 72)
print("4. What doesn't belong")
print("=" * 72)
clear()
item(1, "Launcher", 50.0, 3.0)
item(2, "At a loss", -1.0, 100.0)
item(3, "Never looked up", 50.0, None, band=UNCHECKED)
item(4, "Dead", 50.0, None, band=so.SELLABILITY_NO_SALES)
item(5, "Busy", 50.0, 3.0, busy=True)
item(1, "Launcher", 90.0, 3.0, me=10, blueprint=1100)
out, got = start()
assert list(got) == ["Launcher"] and got["Launcher"]["batch_earns"] == 21 * 90.0, "the better blueprint of two, once"
assert out["unchecked"] == ["Never looked up"]
item(6, "Dear", 10000.0, 1.0, cost=1000.0)
out, got = start(isk_limit=5000.0)
assert out["too_dear"] == ["Dear"] and "Launcher" in got and out["cost"] <= 5000.0, "what fits is still there"
item(7, "Another", 40.0, 3.0)
out, got = start(isk_limit=3000.0)
assert list(got) == ["Launcher"] and sorted(out["too_dear"]) == ["Another", "Dear"], "2,100 each, and both are over it"
print("   losses, what nobody buys or has looked up, a blueprint in a job, over his limit")

clear()
item(1, "Launcher", 50.0, 3.0)
item(22, "Planned", 50.0, 3.0, cap=5)
item(7, "Another", 40.0, 3.0)
build_plan.add_item(22, 12)
slots.update({ANN: 4, BEN: 0})
out, got = start()
assert out["planned"] == ["Planned"] and out["plan_jobs"] == 3, "12 runs, five to a job"
assert list(got) == ["Launcher"] and out["waiting"] == ["Another"], "three of the four slots are for the plan"
out, got = start(plan_first=False)
assert set(got) == {"Launcher", "Another"} and out["planned"] == ["Planned"]
slots.update({ANN: 2})
out, got = start()
assert not got and sorted(out["waiting"]) == ["Another", "Launcher"], out
print("   and the Build Plan's jobs have their slots first")

print("=" * 72)
print("5. The page")
print("=" * 72)
import app_routes.production_routes as routes
import station_trading as st
flaskapp.app.config["TESTING"] = True
flaskapp._sde_data_present = lambda: True
flaskapp.get_or_refresh_character_data = flaskapp.refresh_in_background = lambda *a, **k: None
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200, "ttl_seconds": 300, "age_seconds": 5}
client = flaskapp.app.test_client()
flat = lambda r: " ".join(r.get_data(as_text=True).split())
get = lambda url="": flat(client.get("/production?activity=start&hub=Dodixie" + url))
html = get()
assert "Build Plan</a> has 3 jobs waiting for your 2 free slots.</strong> 2 more would be worth starting" in html
assert "side=" not in html.split("use the Build Plan's slots too")[0].rsplit("<a", 1)[1], "and the link to them stays on this side"
assert 'aria-label="Put Launcher on the shopping list">' in html and 'on the shopping list" checked' not in html, "all there, none of it ticked"
assert '<strong id="start-jobs" data-free="2">0</strong>' in html and "No slot free. The best for it would be Ann: 21 runs" in html
assert '>3.0</span>' in html and "12 sell in a day in Dodixie's region, and a quarter is usually yours. What you have and these would last 7 days." in html, html[html.find("sell in a day in Dodixie") - 60:][:300]
conn.execute("INSERT INTO sde_activity_times (blueprint_type_id, activity_id, seconds) VALUES (1001, 1, 3600)")
conn.commit()
assert '<span data-seconds-each="2880.0" data-less="0">16 h 48 min</span>' in get("&every_slot=1"), "21 hours, less Ann's Industry V"
html = get("&every_slot=1")
assert 'name="runs_100100" value="21" data-suggested="21"' in html and "1 on your Build Plan</span>" in html and "Ann" in html
slots.update({ANN: 0})
assert "No manufacturing slot is free right now.</strong> 1 thing would be worth starting when one is." in get("&every_slot=1") or "things would be worth starting when one is." in get("&every_slot=1")
slots.update({ANN: 5})
assert '<input type="hidden" name="every_slot" value="1"> <label>Price at' in get("&every_slot=1") and '"every_slot" value="1"> <label' not in get(), "another hub, the same slots"
assert 'value="0.001"' in get("&spend=0.001") and "2 over your limit</span>" in get("&spend=0.001")
for junk in ("abc", "-5", "nan", "inf", "0"):
    assert "over your limit" not in get("&spend=" + junk), junk
html = get()
rows[0].update(at_normal={"price": 100.0, "net_margin": -0.25}, asking_price=900.0)
now = get()
assert "It sells for about 150.00 now, and 100.00 is normal over the last three months. This row counts 133.50:" in now and "At the normal price a run would lose 0.25." in now
assert "people paid about 150.00." in now and 'data-sell-price="133.5"' in now, "what they pay today is not what the row counts"
rows[0].update(at_normal=None, asking_price=None)
can_make.update({"Launcher": 5, "Another": 0})
assert "16 runs short</span>" in get("&every_slot=1") and '<span title="Another.">1 whose materials nobody is selling</span>' in get("&every_slot=1")
can_make.clear()
two = get("&every_slot=1").split('class="band"')
assert two[0].count('on the shopping list" checked>') == two[0].count('name="item_id"') > 0, "what there are slots for is ticked"
ic.get_shopping_list = lambda ids, hub, **k: {
    "hub_name": hub, "blueprints": [{"item_id": i, "name": "Launcher Blueprint", "runs": int(k["runs_by_item_id"][i]), "product_type_id": 1,
                                     "product_name": "Launcher", "product_quantity": 4} for i in ids],
    "line_items": [], "total_cost": 0.0, "substitutions": [], "hub_comparison": None, "ore_option": None, "ore_option_note": None, "skipped_item_ids": []}
posted = {"tab": "start", "hub": "Dodixie", "every_slot": "1", "spend": "9", "item_id": "100100", "runs_100100": "4"}
html = flat(client.post("/production/shopping_list", data=posted))
assert 'aria-current="page">What to start</a>' in html and html.count('name="tab" value="start"') == 2, "the list comes back on this tab, and so will its plan button"
assert 'name="runs_100100" value="4" data-suggested="21"' in html, "with the runs he typed"
assert html.count('name="item_id" value="100100" aria-label="Put Launcher on the shopping list" checked') == 1
assert 'name="item_id" value="100700" aria-label="Put Another on the shopping list">' in html, "and only that one ticked"
html = flat(client.post("/production/shopping_list/plan", data={**posted, "plan_product": "1:4:Launcher"}))
assert "Added to your build plan: Launcher x4." in html and 'aria-current="page">What to start</a>' in html and "2 on your Build Plan</span>" in html
for r in rows:                                          # the rest of what that tab shows
    r.update(net_margin_pct=50.0, margin=50.0, margin_pct=50.0, profit_per_day=1.0, daily_volume=1.0, volume_checked=True, volume_days=30,
             share_note="", is_invented=False, skill_gate={"meets_requirements": True, "missing": []})
html = flat(client.post("/production/shopping_list", data={"hub": "Dodixie", "item_id": "100100", "runs_100100": "4"}))
assert 'aria-current="page">Opportunities</a>' in html, "a list from Opportunities stays there"
ic.scan_manufacturing_opportunities = lambda *a, **k: None
assert "Load market prices" in get()
print("   ticks, runs and the shopping list, on this tab")

print("\nALL CASES PASSED")
