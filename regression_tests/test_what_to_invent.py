"""
What to start, the science slots (2026-12-24): which Tech 2 blueprints to
invent, what to start with, and what that comes to. The maintainer had 15 of 49 science
slots empty, and 67 things that would pay to invent that he had no copies of
and under a week of stock.

What a success costs and earns is made up here; test_potential_inventions has
that. Which first, thin, slow and over the limit are what_to_start's rules, and
test_what_to_start has those: here it is only that they are applied.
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
import what_to_invent as w
import what_to_start

ANN, BEN, CORP, HOME, SYSTEM = 1, 2, 98000001, 60011866, 30002659
COPY, INVENT = build_plan.COPYING, build_plan.INVENTION
HOUR, ADVANCED, PHYSICS = 3600, 3388, 11447
db.register_character(ANN, "Ann", is_primary=True)
db.register_character(BEN, "Ben", is_primary=False)
conn = db.get_connection()
conn.execute("INSERT INTO corporations (corporation_id, name, fetched_at) VALUES (?, 'Test Corp', 1)", (CORP,))
conn.execute("UPDATE characters SET corporation_id = ?", (CORP,))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Dodixie IX', ?, 0)", (HOME, SYSTEM))
conn.execute("INSERT INTO items (type_id, name) VALUES (3388, 'Advanced Industry'), (11447, 'Laser Physics')")
conn.execute("INSERT INTO character_skills (character_id, skill_type_id, active_skill_level, trained_skill_level, skillpoints_in_skill) "
             "VALUES (?, 3388, 5, 5, 256000)", (BEN,))
conn.commit()
db.set_corp_assets_enabled(True)
restock.set_target_cover_days(7)

slots, chances, reprice, rows = {}, {}, {}, []
ic.get_job_slot_status = lambda who: {"science_slots_free": slots[who], "science_slots_total": 5, "science_slots_used": 5 - slots[who],
                                      "manufacturing_slots_free": 0, "manufacturing_slots_total": 1, "manufacturing_slots_used": 1}
ic.get_invention_probability = lambda blueprint, who=None, **k: (
    {"chance": 0.75, "final_runs": 14} if k.get("decryptor_key") == "parity" else {"chance": chances.get(who, 0.5), "final_runs": 10})
# By item, which reprice_drag isn't told.
now_for, real_repricing = [None], what_to_start.repricing
what_to_start.repricing = lambda row, units: (now_for.__setitem__(0, row["product_type_id"]), real_repricing(row, units))[1]
so.reprice_drag = lambda value, days, location_id=None: {"total": reprice[now_for[0]] * value} if now_for[0] in reprice else None
fees = {}
ic.estimate_install_cost = lambda blueprint, runs, system, activity_id=1, **k: (
    {"total": fees[blueprint] * runs} if (blueprint in fees and (system, activity_id) == (SYSTEM, COPY)) else None)


def item(n, name, earns, a_day, copies=(), originals=1, t2_copies=(), per_run=1, invent=20.0, build=80.0, hours=None, mine=None, band=so.SELLABILITY_SELLS, decryptor=None):
    """
    Something he can invent. A success is ten runs, costs `invent` to get and `build` to build, and `earns`; he'd sell `a_day`.
    copies are the runs on each of his T1 copies, t2_copies those on T2 ones. hours are for copying a run and for an attempt.
    """
    t1, t2 = 1000 + n, 2000 + n
    conn.execute("INSERT OR IGNORE INTO items (type_id, name) VALUES (?, ?), (?, ?), (?, ?)",
                 (n, name, t1, f"{name} T1 Blueprint", t2, f"{name} Blueprint"))
    conn.executemany("INSERT OR IGNORE INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (?, ?, ?, ?, ?)",
                     [(t2, 1, n, per_run, None), (t1, 1, 500 + n, 1, None), (t1, INVENT, t2, 10, 0.5)])
    held = [(-1, -1, t1)] * originals + [(-2, runs, t1) for runs in copies] + [(-2, runs, t2) for runs in t2_copies]
    conn.executemany("INSERT INTO corporation_blueprints (item_id, corporation_id, type_id, location_id, location_flag, quantity, material_efficiency, "
                     "time_efficiency, runs) VALUES (?, ?, ?, ?, 'CorpSAG1', ?, 0, 0, ?)",
                     [(n * 100 + i, CORP, type_id, HOME, quantity, runs) for i, (quantity, runs, type_id) in enumerate(held)])
    if hours:
        conn.executemany("INSERT OR REPLACE INTO sde_activity_times (blueprint_type_id, activity_id, seconds) VALUES (?, ?, ?)",
                         [(t1, COPY, hours[0] * HOUR), (t1, INVENT, hours[1] * HOUR)])
    conn.commit()
    units, cost = 10 * per_run, invent + build
    rows.append({
        "source_item_id": n * 100, "source_blueprint_type_id": t1, "source_blueprint_name": f"{name} T1 Blueprint", "location_name": "Dodixie IX",
        "character_id": mine, "character_name": None, "system_id": SYSTEM, "t2_blueprint_type_id": t2, "product_type_id": n, "product_name": name,
        "chance": 0.5, "final_runs": 10, "invention_cost": invent, "manufacturing_material_cost": build - 5, "manufacturing_install_cost": 5.0,
        "built_parts": [], "short_parts": [], "total_units_produced": units, "units_per_run": per_run, "sell_fee_rate": 0.05, "at_normal": None, "daily_volume": a_day and a_day * 4, "share_note": "a quarter is usually yours", "sell_price": (cost + earns) / units, "asking_price": None,
        "total_build_cost": cost, "net_margin": earns - 0.5, "repricing": 0.5, "sellability": band, "yours_per_day": a_day, "thin_order_book": False,
        "final_me": 2, "decryptor": decryptor})


def start(**how):
    out = w.choose("Dodixie", character_id=ANN, **how)
    return out, {r["product_name"]: r for r in out["rows"]}


def clear():
    rows.clear()
    for table in ("corporation_blueprints", "character_assets", "build_plan_items", "corporation_industry_jobs", "sde_activity_skills", "sde_activity_times"):
        conn.execute(f"DELETE FROM {table}")
    conn.commit()
    for d in (chances, reprice, fees):
        d.clear()
    slots.update({ANN: 4, BEN: 0})


def job(number, activity, blueprint, runs, item_id, product):
    conn.execute("INSERT INTO corporation_industry_jobs (job_id, corporation_id, installer_id, activity_id, blueprint_id, blueprint_type_id, product_type_id, "
                 "runs, status, start_date, end_date, facility_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', '2026-12-20T00:00:00Z', '2099-01-01T00:00:00Z', ?)",
                 (number, CORP, ANN, activity, item_id, blueprint, product, runs, HOME))
    conn.commit()


ic.scan_potential_inventions = lambda *a, **k: None
assert w.choose("Dodixie") is None, "no prices: can't say"
ic.scan_potential_inventions = lambda *a, **k: list(rows)
near = lambda got, want: abs(got - want) < 1e-6

print("=" * 72)
print("1. How many attempts, and which job is first")
print("=" * 72)
clear()
item(1, "Has copies", 100.0, 5.0, copies=[30, 9])        # 35 a week: four copies at 10 runs, eight attempts at one in two
item(2, "Has none", 100.0, 5.0)
item(3, "Two runs left", 100.0, 5.0, copies=[2])
item(4, "Five runs left", 100.0, 5.0, copies=[5])
fees.update({1002: 1.5, 1003: 1.5, 1004: 1.5})
out, got = start()
row = got["Has copies"]
assert row["activity"] == INVENT and [j["runs"] for j in row["jobs"]] == [8] and row["attempts"] == 8, (row["activity"], row["jobs"])
assert (row["successes"], row["units"], row["lasts_days"]) == (4.0, 40.0, 8.0), "half of them, at ten runs each"
assert (row["invent_cost"], row["build_cost"], row["batch_earns"], row["copying_fee"]) == (80.0, 320.0, 400.0, 0.0)
row = got["Has none"]
assert row["activity"] == COPY and [j["runs"] for j in row["jobs"]] == [8] and row["attempts"] == 8, "one run for each attempt"
assert (row["copying_fee"], row["invent_cost"], row["batch_earns"]) == (12.0, 92.0, 388.0), "and what the copying costs"
row = got["Two runs left"]
assert row["activity"] == COPY and row["jobs"][0]["runs"] == 6 and row["attempts"] == 8, "two attempts now aren't worth the slot: copy the other six first"
row = got["Five runs left"]
assert row["activity"] == INVENT and row["attempts"] == 5 and row["attempts_wanted"] == 8, "but five of the eight are"
assert near(out["cost"], 80 + 92 + 89 + 50) and near(out["earns"], 400 + 388 + 391 + 250) and out["slots_used"] == 4, (out["cost"], out["earns"])
assert [got[n]["plan_units"] for n in ("Has copies", "Has none", "Five runs left")] == [35, 35, 20], "what was asked for, or what five attempts can be expected to bring"
fees.clear()
out, got = start()
assert got["Has none"]["copying_fee"] is None and got["Has none"]["invent_cost"] == 80.0, "an unknown fee isn't counted, and isn't free"
clear()
item(1, "Launcher", 100.0, 5.0, copies=[3, 3, 3])
out, got = start()
assert [j["runs"] for j in got["Launcher"]["jobs"]] == [3, 3, 2], "a job is on one copy"
slots.update({ANN: 2})
out, got = start()
assert [j["runs"] for j in got["Launcher"]["jobs"]] == [3, 3] and got["Launcher"]["attempts_wanted"] == 8 and got["Launcher"]["plan_units"] == 30
clear()
item(1, "Launcher", 140.0, 5.0, copies=[30], decryptor={"key": "parity", "name": "Parity Decryptor", "without": {"each": 1.0, "chance": 0.5, "runs": 10}})
rows[0].update(chance=0.75, final_runs=14, total_units_produced=14)
out, got = start()
row = got["Launcher"]
assert row["attempts"] == 4 and row["successes"] == 3.0 and row["units"] == 42.0 and row["plan_units"] == 35, "three copies of fourteen, at three in four"
print("   a week of sales, on the T1 copies he has, or by copying the original first")

print("=" * 72)
print("2. What he has already")
print("=" * 72)
clear()
item(1, "Launcher", 100.0, 5.0, copies=[30])
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_singleton) "
             "VALUES (1, ?, 1, ?, 'Hangar', 'station', 15, 0)", (ANN, HOME))
conn.commit()
out, got = start()
assert got["Launcher"]["attempts"] == 4 and got["Launcher"]["have"]["total"] == 15 and got["Launcher"]["lasts_days"] == 7.0, "twenty more"
conn.execute("UPDATE character_assets SET quantity = 35")
conn.commit()
out, got = start()
assert not got and out["stocked"] == ["Launcher"]
clear()
item(1, "Copies to build", 100.0, 5.0, copies=[30], t2_copies=[10, 10, 10, 10])
item(2, "Under way", 100.0, 5.0, copies=[30, 8])
job(1, INVENT, 1002, 8, 201, 2002)
item(3, "In research", 100.0, 5.0)
job(2, 4, 1003, 1, 300, 1003)
item(4, "Copy in a job", 100.0, 5.0, copies=[30], originals=0)
job(3, 1, 1004, 1, 400, 504)
item(5, "Planned", 100.0, 5.0)
item(6, "At a loss", -1.0, 5.0)
item(7, "Never looked up", 100.0, None, band=so.SELLABILITY_UNCHECKED)
item(8, "Slow", 100.0, 0.3)                              # ten at a time is 33 days
item(9, "Thin", 4.0, 5.0)
item(10, "Fine", 100.0, 0.4)                             # and 25
build_plan.add_item(5, 20)
out, got = start()
assert list(got) == ["Fine"], list(got)
assert {k: out[k] for k in ("ready", "running", "planned", "unchecked", "slow", "thin")} == {
    "ready": ["Copies to build"], "running": ["Under way"], "planned": ["Planned"], "unchecked": ["Never looked up"], "slow": ["Slow"], "thin": ["Thin"]}
assert sorted(out["busy"]) == ["Copy in a job", "In research"], out["busy"]
assert out["plan_jobs"] == 1, "its inventing can't start before the copying"
print("   stock, T2 copies, attempts under way, and what is on the plan come off or stay out")

print("=" * 72)
print("3. Which first, and who")
print("=" * 72)
clear()
item(1, "Long", 200.0, 5.0, copies=[30], hours=(1, 10))      # 700 for 8 x 10 h, and 3 to collect: 8.4 an hour
item(2, "Short", 100.0, 5.0, copies=[30], hours=(1, 1))      # 350 for 8 h and 3: 32
item(3, "Copy first", 200.0, 5.0, hours=(1, 1))              # 700 for 8 h, 8 h and 3 twice: 32 less the fee is not counted
item(4, "Unknown", 200.0, 5.0, copies=[30])                  # as long as the others on average: 26 h and 3, so 24
item(5, "Straight away", 150.0, 5.0, copies=[30], hours=(1, 1))    # 525 for 8 h and 3: 48
order = []
for free in (1, 2, 3, 4, 5):
    slots.update({ANN: free})
    order.append(set(start()[1]))
assert order[0] == {"Straight away"}, "the copying takes a slot too"
assert order[2] == {"Straight away", "Short", "Copy first"} and order[3] - order[2] == {"Unknown"} and order[4] - order[3] == {"Long"}, order
conn.execute("DELETE FROM corporation_blueprints WHERE type_id = 1005")
del rows[4]
slots.update({ANN: 4})
out, got = start()
assert got["Long"]["takes"] == 80 * HOUR and got["Unknown"]["takes"] is None and got["Short"]["invent_takes"] is None
assert (got["Copy first"]["takes"], got["Copy first"]["invent_takes"]) == (8 * HOUR, 8 * HOUR), "the copying now, the inventing after"
assert [r["batch_earns"] for r in out["rows"]] == sorted((r["batch_earns"] for r in out["rows"]), reverse=True), "shown by what they earn"
slots.update({ANN: 1, BEN: 4})
chances[ANN] = 0.6
out, got = start()
who = {n: r["jobs"][0]["who"] for n, r in got.items()}
assert sorted(who.values()) == ["Ann", "Ben", "Ben", "Ben"], who
ben = next(n for n in ("Long", "Short") if who[n] == "Ben")
assert near(got["Long"]["takes"], {"Ann": 1, "Ben": .85}[who["Long"]] * got["Long"]["attempts"] * 10 * HOUR), "Ben has Advanced Industry V"
conn.execute("INSERT INTO sde_activity_skills (blueprint_type_id, activity_id, skill_type_id, level) VALUES (1003, 8, 11447, 3), (1001, 8, 3388, 5)")
conn.commit()
out, got = start()
assert out["cannot"] == [("Copy first", "Laser Physics 3")] and got["Long"]["jobs"][0]["who"] == "Ben", "no use copying what nobody can invent"
slots.update({BEN: 0})
out, got = start()
assert "Long" in out["waiting"] and len(got) == 1
rows[0]["character_id"] = ANN
slots.update({ANN: 0, BEN: 4})
out, got = start()
assert out["cannot"][0][0] == "Copy first" and "Long" in [n for n, _why in out["cannot"]], "Ann's own blueprint, and she lacks the skill"
clear()
item(1, "Cheap", 100.0, 5.0, copies=[30])
item(2, "Dear", 900.0, 5.0, copies=[30], invent=500.0)
out, got = start(isk_limit=100)
assert list(got) == ["Cheap"] and out["too_dear"] == ["Dear"], "the limit is on inventing it, not on building it"
was = dict(slots)
slots.update({ANN: 0, BEN: 0})
out, got = start(isk_limit=1)
assert not got and [r["product_name"] for r in out["more"]] == ["Dear", "Cheap"] and not out["too_dear"], "and on what there is a slot for"
assert (out["cost"], out["earns"], out["slots_used"]) == (0.0, 0.0, 0) and near(out["more"][1]["batch_earns"], 400), (out["cost"], out["earns"])
slots.update(was)
reprice[1] = 0.25
out, got = start()
assert near(got["Cheap"]["batch_earns"], 400 - .25 * 800) and near(got["Cheap"]["repricing"], 200), "what repricing costs comes off"
reprice[1] = 0.49
out, got = start()
assert out["thin"] == ["Cheap"]
print("   by what an hour of a science slot earns, by whoever can")

clear()
item(1, "Launcher", 100.0, 5.0, copies=[30])
item(2, "Planned copy", 100.0, 5.0)
item(3, "Planned both", 100.0, 5.0, copies=[3])
item(4, "Planned invent", 100.0, 5.0, copies=[30])
for n in (2, 3, 4):
    build_plan.add_item(n, 20)
out, got = start()
assert out["plan_jobs"] == 4 and not got and out["waiting"] == ["Launcher"], "a copy, a copy and the three it has, an invention"
out, got = start(plan_first=False)
assert list(got) == ["Launcher"]
print("   after the Build Plan has had its slots")

print("=" * 72)
print("4. The page")
print("=" * 72)
import app_routes.production_routes as routes
import station_trading as st
flaskapp.app.config["TESTING"] = True
flaskapp._sde_data_present = lambda: True
flaskapp.get_or_refresh_character_data = flaskapp.refresh_in_background = lambda *a, **k: None
st.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 200, "ttl_seconds": 300, "age_seconds": 5}
client = flaskapp.app.test_client()
flat = lambda r: " ".join(r.get_data(as_text=True).split())
get = lambda url="": flat(client.get("/production?activity=start&side=invent&hub=Dodixie" + url))
html = get()
assert "Build Plan</a> has 4 jobs waiting for your 4 free slots.</strong> 1 more would be worth starting." in html
assert "side=invent&amp;every_slot=1\">use the Build Plan's slots too</a>" in html and 'aria-label="Put Launcher on the shopping list">' in html
assert '<strong id="start-later">0.00</strong>' in html, "nothing ticked, nothing to build"
html = get("&every_slot=1")
assert '<input type="hidden" name="every_slot" value="1"> <label>Price at' in html, "another hub, the same slots"
assert 'name="runs_100" value="8" data-suggested="8"' in html and "3 on your Build Plan</span>" in html and "keep them</a>" in html
clear()
item(1, "Launcher", 100.0, 5.0, copies=[2], hours=(1, 2))
item(2, "Another", 50.0, 5.0, copies=[30])
html = get()
assert 'Copy <span class="muted"><span data-units-each="1" data-less="2">6</span> runs</span>' in html, "eight attempts, less the two he has runs for"
assert '<span data-seconds-each="3600.0" data-less="2">6 h</span>' in html and "Then invent, which takes 16 h." in html
assert "What EVE charges for the copying isn't known" in html and "EVE&#39;s time" not in html
assert "doesn't have EVE's time for this blueprint yet" in html, "for the other one"
assert 'title="4.0 successes to expect of 8 attempts.">50%</td>' in html and 'aria-current="page">What to start</a>' in html
assert 'side=invent" title="For the science slots." class="active"' in html
build_side = flat(client.get("/production?activity=start&hub=Dodixie"))
assert 'hub=Dodixie" title="For the manufacturing slots." class="active"' in build_side and "Manufacturing slots free" in build_side or "Load market prices" in build_side
assert '1 over your limit</span>' in get("&spend=0.0001") and 'name="spend" value="0.0001"' in get("&spend=0.0001")
asked = {}


def shopping(ids, hub, **k):
    asked.update(ids=ids, **k)
    return {"hub_name": hub, "blueprints": [{"item_id": i, "name": "Launcher T1 Blueprint", "attempts": int(k["runs_by_item_id"][i])} for i in ids],
            "line_items": [], "total_cost": 0.0, "hub_comparison": None, "skipped_item_ids": []}

ic.get_invention_shopping_list = shopping
posted = {"tab": "start", "hub": "Dodixie", "spend": "9", "source_item_id": "100", "runs_100": "4", "plan_100": "1:35:8::Launcher: the big one"}
html = flat(client.post("/production/potential_inventions/shopping_list", data=posted))
assert asked["ids"] == [100] and asked["runs_by_item_id"] == {100: "4"} and "Launcher T1 Blueprint, 4 attempts" in html
assert 'class="active" aria-current="true">Invent</a>' in html and 'name="runs_100" value="4" data-suggested="8"' in html, "back on this tab, with what he typed"
assert html.count('aria-label="Put Launcher on the shopping list" checked') == 1 and 'aria-label="Put Another on the shopping list">' in html
found, ic.scan_potential_inventions = ic.scan_potential_inventions, lambda *a, **k: None
html = flat(client.post("/production/potential_inventions/shopping_list", data={"hub": "Dodixie", "source_item_id": "100"}))
assert 'aria-current="page">Potential inventions</a>' in html, "a list from the other tab stays there"
ic.scan_potential_inventions = found
rows[0]["decryptor"] = {"key": "parity", "name": "Parity Decryptor", "without": {"each": 1.0, "chance": 0.5, "runs": 10}}
html = get()
assert 'name="decryptor_100" value="parity"' in html and ':parity:Launcher"' in html and ">Parity</span>" in html
rows[0]["decryptor"] = None
html = flat(client.post("/production/start/plan", data=posted))
assert "Added to your build plan: Launcher: the big one x18." in html and "1 on your Build Plan</span>" in html, "half the attempts, half of the 35"
assert build_plan.open_plan_products()[1]["target_quantity"] == 18 and 'name="spend" id="spend" min="0" step="any" value="9"' in html
html = flat(client.post("/production/start/plan", data={**posted, "source_item_id": "200", "plan_200": "2:35:8:parity:Another"}))
assert "Added to your build plan: Another x35." in html
assert build_plan.open_plan_products()[2]["decryptor"] == "parity" and build_plan.open_plan_products()[1]["decryptor"] is None
for bad in ({}, {"source_item_id": "7"}, {"source_item_id": "7", "plan_7": "x:y:z::q"}, {"source_item_id": "7", "plan_7": "1:2:0::q"}):
    assert "Tick at least one row" in flat(client.post("/production/start/plan", data={"hub": "Nowhere", **bad})), bad
ic.scan_potential_inventions = lambda *a, **k: None
assert "Load market prices" in get()
print("   ticks, attempts, the shopping list and the Build Plan, on this tab")

print("\nALL CASES PASSED")
