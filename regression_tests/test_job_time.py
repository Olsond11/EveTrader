"""
How long a job takes (2026-12-24): industry_calculator/job_time.py, where the
times come from, and the pages that say it.

The expected times are how long real jobs took, by EVE's own start and end.
"""
import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import asyncio
import time

import app as flaskapp
import build_plan
import db
import industry_calculator as ic
import sde_import
from industry_calculator import job_time as jt

ANN, BEN, HOME = 1, 2, 60011866
MAKE, TE, ME, COPY, INVENT = 1, 3, 4, 5, 8
INDUSTRY, ADVANCED, SCIENCE, RESEARCH, METALLURGY, LASERS, RIGGING = 3380, 3388, 3402, 3403, 3409, 11447, 26261
db.register_character(ANN, "Ann", is_primary=True)
db.register_character(BEN, "Ben", is_primary=False)
conn = db.get_connection()
cur = conn.cursor()
cur.executemany("INSERT INTO items (type_id, name) VALUES (?, ?)", [
    (INDUSTRY, "Industry"), (ADVANCED, "Advanced Industry"), (SCIENCE, "Science"), (RESEARCH, "Research"),
    (METALLURGY, "Metallurgy"), (LASERS, "Laser Physics"), (RIGGING, "Armor Rigging"), (34, "Tritanium"),
    (10, "Railgun I"), (11, "Railgun II"), (110, "Railgun I Blueprint"), (111, "Railgun II Blueprint"), (900, "Datacore")])
levels = {INDUSTRY: 5, ADVANCED: 4, SCIENCE: 5, RESEARCH: 5, METALLURGY: 5, LASERS: 4, RIGGING: 5}
cur.executemany("INSERT INTO character_skills (character_id, skill_type_id, active_skill_level, trained_skill_level, skillpoints_in_skill) "
                "VALUES (?, ?, 0, ?, 0)", [(ANN, skill, level) for skill, level in levels.items()])
cur.executemany("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (?, ?, ?, ?, ?)",
                [(110, MAKE, 10, 1, None), (111, MAKE, 11, 1, None), (110, INVENT, 111, 10, 0.34)])
cur.executemany("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, ?, ?, ?)",
                [(110, MAKE, 34, 100), (111, MAKE, 34, 1000), (110, INVENT, 900, 2)])
cur.execute("INSERT INTO sde_blueprints (blueprint_type_id, max_production_limit) VALUES (110, 60)")
cur.executemany("INSERT INTO sde_activity_skills (blueprint_type_id, activity_id, skill_type_id, level) VALUES (?, ?, ?, ?)",
                [(110, MAKE, LASERS, 1), (111, MAKE, INDUSTRY, 4), (111, MAKE, LASERS, 1), (111, MAKE, RIGGING, 1)])
conn.commit()


def times(rows):
    cur.execute("DELETE FROM sde_activity_times")
    cur.executemany("INSERT INTO sde_activity_times (blueprint_type_id, activity_id, seconds) VALUES (?, ?, ?)", rows)
    conn.commit()


print("=" * 72)
print("1. The formula")
print("=" * 72)
hours = lambda *job: round(jt.time_job(*job) / 3600, 2)
assert jt.time_job(110, MAKE, 1, ANN) is None, "not known is not quick"
times([(110, MAKE, 2700), (111, MAKE, 9750), (110, COPY, 480), (110, INVENT, 30900), (110, TE, 315), (110, ME, 315)])
near = lambda got, want: abs(got - want) < 0.01
assert near(jt.time_job(110, MAKE, 10, BEN), 27000) and near(jt.time_job(110, MAKE, 10, BEN, 20), 21600), "no skills: just the runs, and the blueprint's TE"
assert near(jt.time_job(110, MAKE, 10, ANN, 20), 27000 * .8 * .8 * .88 * .96), "Industry V, Advanced Industry IV and Laser Physics IV"
assert near(jt.time_job(111, MAKE, 1, ANN, 4), 9750 * .96 * .8 * .88 * .96), "rigging makes no job quicker, and Industry isn't counted twice"
assert hours(110, COPY, 300, ANN) == 26.4 and hours(110, COPY, 300, ANN, 20) == 26.4, "a 300-run copy of a small module; TE is for building"
assert hours(110, INVENT, 20, ANN) == 151.07, "twenty attempts at a medium one"
assert hours(110, MAKE, 0, ANN) == 0
research = lambda who, activity, a, b: round(jt.time_job(110, activity, a, b, who, how=jt.research_seconds) / 3600, 1)
assert research(BEN, ME, 0, 10) == 213.3 and research(ANN, ME, 0, 10) == 140.8 == research(ANN, TE, 0, 10), "3 x 256,000 seconds"
assert research(BEN, ME, 9, 10) == round(3 * (256000 - 107700) / 3600, 1), "one level is most of it"
assert research(BEN, ME, 10, 10) == 0
print("   manufacturing, copying, inventing and research, as his own jobs took")

fee = ic.estimate_install_cost
ic.pricing.get_adjusted_prices = lambda *a, **k: {34: 1000.0}
ic.pricing.get_cost_index = lambda system, activity: {"manufacturing": 0.10, "copying": 0.01, "invention": 0.02}.get(activity, 0.03)
rates = dict(facility_tax_rate=0.0, scc_surcharge_rate=0.0)
assert near(fee(110, 50, 1, **rates)["total"], 100000 * 50 * .10)
assert near(fee(110, 50, 1, activity_id=COPY, **rates)["total"], 100000 * 50 * .02 * .01), "2% of it, at the copying index"
print("   and what copying costs")

say = flaskapp._format_how_long
for hours_long, words in ((0.001, "1 min"), (0.75, "45 min"), (1, "1 h"), (4.17, "4 h 10 min"), (23.999, "1 day"), (24, "1 day"),
                          (33, "1 day 9 h"), (72.2, "3 days"), (151.07, "6 days 7 h")):
    assert say(hours_long * 3600) == words, (hours_long, say(hours_long * 3600))

print("=" * 72)
print("2. Where the times come from")
print("=" * 72)
EVEREF = {110: {"activities": {"manufacturing": {"time": 2700}, "copying": {"time": 2160}, "invention": {"time": 51000}, "juggling": {"time": 1}}},
          111: {"activities": {"manufacturing": {"time": 9750, "materials": {"34": {"type_id": 34, "quantity": 1000}},
                                                 "products": {"11": {"type_id": 11, "quantity": 1}}}, "copying": {}}}}
asked, also = [], []


class NotThere(Exception):
    pass


async def fetch(session, url, semaphore):
    asked.append(url.split("/")[-1])
    if asked[-1] == "blueprints":
        return list(EVEREF) + also
    if int(asked[-1]) not in EVEREF:
        raise NotThere(url)
    return EVEREF[int(asked[-1])]


class Session:
    def __init__(self, **k): pass
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False

sde_import.aiohttp.ClientSession = Session
sde_import.aiohttp.ClientResponseError = NotThere
sde_import._fetch_json = fetch
known = lambda: sorted(cur.execute("SELECT blueprint_type_id, activity_id, seconds FROM sde_activity_times").fetchall())
times([(110, MAKE, 1), (555, MAKE, 7)])
assert sde_import.import_times([110, 777]) == 1 and sorted(asked) == ["110", "777"], "just those, and one it doesn't have loses nothing"
assert known() == [(110, MAKE, 2700), (110, COPY, 2160), (110, INVENT, 51000), (555, MAKE, 7)], known()
sde_import._backfill_item_names = lambda ids: None
materials = cur.execute("SELECT * FROM sde_blueprint_materials").fetchall(), cur.execute("SELECT * FROM sde_blueprint_products").fetchall(), cur.execute("SELECT * FROM sde_activity_skills").fetchall()
conn.commit()
sde_import.import_sde()
assert known() == [(110, MAKE, 2700), (110, COPY, 2160), (110, INVENT, 51000), (111, MAKE, 9750)], "the whole import has them too, and only them"
also.append(888)
try:
    asyncio.run(sde_import._fetch_all_blueprints())
    went_on = True
except NotThere:
    went_on = False
assert not went_on, "the whole import replaces everything, so it needs every one"
print("   from the same place as the recipes, for all of them or a few")

cur.executemany("INSERT OR REPLACE INTO sde_blueprint_materials VALUES (?, ?, ?, ?)", materials[0])
cur.executemany(f"INSERT OR REPLACE INTO sde_blueprint_products VALUES ({','.join('?' * len(materials[1][0]))})", materials[1])
cur.executemany("INSERT OR REPLACE INTO sde_activity_skills VALUES (?, ?, ?, ?)", materials[2])
cur.execute("UPDATE sde_blueprints SET max_production_limit = 60 WHERE blueprint_type_id = 110")
cur.execute("INSERT INTO items (type_id, name) VALUES (112, 'Relic Blueprint')")
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Dodixie IX', 30002659, 0)", (HOME,))
cur.executemany("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [(1, ANN, 110, HOME, -1, 5, 10, -1), (2, ANN, 112, HOME, -1, 0, 0, -1)])
times([])
assert ic.blueprints_without_times() == [110, 111], "his, and what it is invented into; not one without a recipe"
ran = []
import app_routes.sde_import_routes as routes
sde_import.import_times = lambda ids: ran.append(ids) or 0


def started():
    ran.clear()
    routes.start_times_import_if_needed()
    time.sleep(0.2)
    return list(ran)

assert started() == [[110, 111]], "an older database gets them when the app starts"
times([(110, MAKE, 2700), (111, MAKE, 9750)])
assert started() == []
times([(110, MAKE, 2700)])
assert started() == [[111]], "and a blueprint that came later"
routes._sde_data_present = lambda: False
assert started() == [], "with no recipes the whole import is on its way"
routes._sde_data_present = lambda: True


def broken(ids):
    raise RuntimeError("EVE Ref is down")
sde_import.import_times = broken
started()
print("   once, at startup, and a failure stops nothing")

print("=" * 72)
print("3. The Build Plan")
print("=" * 72)
ic.get_job_slot_status = lambda who: {"manufacturing_slots_free": 3, "science_slots_free": 3}
ic.get_invention_probability = lambda *a, **k: {"chance": 0.5, "final_runs": 10}
times([(110, MAKE, 2700), (111, MAKE, 9750), (110, COPY, 2160), (110, INVENT, 51000)])


def steps(type_id, units):
    cur.execute("DELETE FROM build_plan_items")
    conn.commit()
    build_plan.add_item(type_id, units)
    return {s["activity_id"]: s for s in build_plan.get_plan()[0]["steps"]}

one = steps(10, 150)[MAKE]
assert one["job_count"]["run_split"] == [60, 60, 30] and near(one["seconds"], 60 * 2700 * .9 * .8 * .88 * .96), "the longest of three, on a TE 10 original"
assert one["suggested"]["name"] == "Ann" and one["suggested"]["reason"].startswith("32% faster from skills"), one["suggested"]["reason"]
chain = steps(11, 25)
assert near(chain[COPY]["seconds"], 6 * 2160 * .75 * .88) and near(chain[INVENT]["seconds"], 6 * 51000 * .88), (chain[COPY], chain[INVENT])
assert near(chain[MAKE]["seconds"], 10 * 9750 * .96 * .8 * .88 * .96), "ten runs on each copy that comes out, at TE 4"
cur.executemany("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs) "
                "VALUES (?, ?, 111, ?, -2, 2, ?, ?)", [(3, ANN, HOME, 14, 20), (4, ANN, HOME, 6, 5)])
conn.commit()
assert near(steps(11, 25)[MAKE]["seconds"], 20 * 9750 * .94 * .8 * .88 * .96), "either copy may be the one with twenty runs: the slower one"
times([(110, MAKE, 2700)])
assert "seconds" not in steps(11, 25)[MAKE], "no time, no claim"
flaskapp.app.config["TESTING"] = True
flaskapp._sde_data_present = lambda: True
flaskapp.get_or_refresh_character_data = flaskapp.refresh_in_background = lambda *a, **k: None
client = flaskapp.app.test_client()
flat = lambda url: " ".join(client.get(url).get_data(as_text=True).split())
assert "time for this blueprint isn&#39;t here yet" in flat("/plan")
steps(10, 150)
assert "<td>1 day 3 h</td>" in flat("/plan"), "27.4 hours"
cur.execute("DELETE FROM character_blueprints WHERE type_id = 111")
steps(11, 25)
html = flat("/plan")
assert "on the copies you invent first" in html and "no free copy to run this on" not in html, "nothing is wrong: they come out of the step above"
print("   how long each step takes whoever is suggested for it")

print("=" * 72)
print("4. The job tabs")
print("=" * 72)
ic.price_materials = lambda reqs, hub, **k: ([{**r, "market_unit_cost": 1.0, "line_cost": 1.0, "qty_from_cost_basis": 0, "qty_from_untracked_assets": 0,
                                               "qty_from_market": r["quantity"], "market_unavailable": False} for r in reqs], 1.0)
ic.market_browser.get_item_order_book = lambda *a, **k: {"sell_orders": [], "buy_orders": []}
times([(110, MAKE, 2700), (110, INVENT, 51000), (110, ME, 315), (110, TE, 315)])
job = lambda **k: ic.get_build_vs_buy(1, 10, "Dodixie", for_character_id=k.get("who"))
assert near(job()["seconds"], 27000 * .9 * .8 * .88 * .96), "the blueprint's owner builds it"
assert near(ic.get_research_job(1, 10, ME, "Dodixie")["seconds"], 3 * (256000 - 3360) * .75 * .88), "from the 5 it has"
assert near(ic.get_research_job(1, 10, TE, "Dodixie")["seconds"], 3 * (256000 - 3360) * .75 * .88), "TE 10 is level 5"
assert near(ic.get_invention_job(1, 4, "Dodixie")["seconds"], 4 * 51000 * .88)
page = lambda activity, more="": flat(f"/production?activity={activity}&hub=Dodixie&blueprint_item_id=1{more}")
tile = lambda how_long: f"<small>Takes</small><strong>{how_long}</strong>"
assert tile("4 h 34 min") in page("manufacturing", "&runs=10") and tile("5 days 19 h") in page("me", "&target_level=10"), "about 139 hours"
times([])
html = page("manufacturing", "&runs=10")
assert "<small>Takes</small>" not in html and "doesn't have this blueprint's time yet" in html, "it says so instead of showing nothing"
print("   a tile on each")

print("\nALL CASES PASSED")
