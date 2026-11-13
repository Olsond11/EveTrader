"""
The Build Plan step says how many INSTALLS it really is.

Phase 2 of JOB_COUNT_PLAN.md. Phase 1 built the arithmetic
(test_job_count.py); this is the half the maintainer can see. Until now the step
line quoted runs -- "120 run(s) x 1 = 120 units" -- as though runs were
free of the copies they have to run on, when twelve 1-run copies is
twelve trips to the industry window.

Two products, same target, same materials, same everything except the
SHAPE of the copies behind them. That is the whole point: if the two
lines read the same, the feature isn't there.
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

STATION, CHAR = 60003760, 1001
SPREAD, SINGLE, BPO_MADE = 800, 801, 802
NAMES = {SPREAD: "Spread Across Copies", SINGLE: "One Fat Copy",
         BPO_MADE: "Made From An Original"}

conn = db.get_connection()
cur = conn.cursor()
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (STATION,))
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
            "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
for type_id, name in NAMES.items():
    bp = type_id + 1000
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (bp, name + " Blueprint"))
    cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
                "product_type_id, quantity) VALUES (?, 1, ?, 1)", (bp, type_id))
    cur.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
                "material_type_id, quantity) VALUES (?, 1, 34, 100)", (bp,))
    cur.execute("INSERT INTO sde_blueprints (blueprint_type_id, max_production_limit) "
                "VALUES (?, 300)", (bp,))
cur.execute("INSERT INTO items (type_id, name) VALUES (34, 'Tritanium')")

# Twelve 1-run copies...
for n in range(12):
    cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
                "location_id, quantity, material_efficiency, time_efficiency, runs) "
                "VALUES (?, ?, ?, ?, -2, 10, 20, 1)",
                (6100 + n, CHAR, SPREAD + 1000, STATION))
# ...plus one fat copy of the SAME blueprint at a WORSE ME. The step's
# materials are priced at the best ME he owns, so this copy's runs are
# runs those materials don't cover -- counting them would promise a job
# he can't run on what he has been told to buy. Without this copy the
# fixture cannot tell ME-scoped counting from unscoped counting, and a
# revert that drops the scoping passes.
cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
            "location_id, quantity, material_efficiency, time_efficiency, runs) "
            "VALUES (6150, ?, ?, ?, -2, 0, 0, 99)", (CHAR, SPREAD + 1000, STATION))
# ...one 12-run copy...
cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
            "location_id, quantity, material_efficiency, time_efficiency, runs) "
            "VALUES (6200, ?, ?, ?, -2, 10, 20, 12)", (CHAR, SINGLE + 1000, STATION))
# ...and an original, which can be run over and over up to the cap.
cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
            "location_id, quantity, material_efficiency, time_efficiency, runs) "
            "VALUES (6300, ?, ?, ?, -1, 10, 20, -1)", (CHAR, BPO_MADE + 1000, STATION))

for type_id in NAMES:
    cur.execute("INSERT INTO build_plan_items (product_type_id, target_quantity, created_at) "
                "VALUES (?, 12, ?)", (type_id, time.time()))
conn.commit()
conn.close()

import build_plan

plan = {item["product_type_id"]: item for item in build_plan.get_plan()}


def manufacturing_step(type_id):
    return next(s for s in plan[type_id]["steps"]
                if s["activity_id"] == build_plan.MANUFACTURING)


print("=" * 72)
print("1. Same 12 runs, different number of installs")
print("=" * 72)

spread = manufacturing_step(SPREAD)
single = manufacturing_step(SINGLE)
assert spread["runs"] == single["runs"] == 12, (spread["runs"], single["runs"])
assert spread["job_count"]["jobs"] == 12, spread["job_count"]
assert single["job_count"]["jobs"] == 1, single["job_count"]
assert spread["job_count"]["free_copies"] == 12, (
    "the 99-run copy at ME 0 must not join the pool: this step's materials are "
    "quoted at ME 10, so its runs are runs they don't pay for. Counted, it "
    "would turn twelve installs into one",
    spread["job_count"])
assert spread["detail"] == single["detail"], (
    "the RUNS line is identical for both -- which is exactly why it needed "
    "something beside it", spread["detail"], single["detail"])
print(f"   both steps say: {spread['detail']}")
print(f"   spread across 12 copies -> {spread['job_count_detail']}")
print(f"   one 12-run copy         -> {single['job_count_detail']}")

print("=" * 72)
print("2. An original is one job, and says so without hedging")
print("=" * 72)

original = manufacturing_step(BPO_MADE)
assert original["job_count"]["jobs"] == 1, original["job_count"]
assert original["job_count"]["cap_known"] is True, (
    "the cap is imported in this fixture, so the count is exact", original["job_count"])
assert "at least" not in original["job_count_detail"], original["job_count_detail"]
print(f"   {original['job_count_detail']}")

print("=" * 72)
print("3. Copies busy in a job don't count toward it")
print("=" * 72)

# Put six of the twelve single-run copies into live jobs. He can still
# only run what is free.
conn = db.get_connection()
for n in range(6):
    conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
                 "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
                 "start_date, end_date, facility_id, cost) "
                 "VALUES (?, ?, 1, ?, ?, ?, 1, 'active', "
                 "'2026-10-26T10:00:00Z', '2026-10-27T10:00:00Z', ?, 1.0)",
                 (91000 + n, CHAR, SPREAD + 1000, 6100 + n, SPREAD, STATION))
conn.commit()
conn.close()

busy = manufacturing_step_after = None
plan2 = {item["product_type_id"]: item for item in build_plan.get_plan()}
busy = next(s for s in plan2[SPREAD]["steps"]
            if s["activity_id"] == build_plan.MANUFACTURING)
# Six copies are in jobs, so six runs are in flight and six remain to start.
assert busy["runs"] == 6, ("the plan already subtracts in-flight runs", busy["runs"])
assert busy["job_count"]["jobs"] == 6, busy["job_count"]
assert busy["job_count"]["free_copies"] == 6, (
    "the six copies sitting in jobs cannot start another one", busy["job_count"])
print(f"   6 copies busy -> {busy['job_count_detail']}")

print("=" * 72)
print("4. It reaches the page, and warns when he's short")
print("=" * 72)

# Ask for more than the copies can cover: 12 units from 6 free 1-run
# copies. The line has to say what it can't do.
conn = db.get_connection()
conn.execute("UPDATE build_plan_items SET target_quantity = 24 WHERE product_type_id = ?",
             (SPREAD,))
conn.commit()
conn.close()

import app as flaskapp               # before app_routes: they import `app`
import app_routes.build_plan_routes  # noqa: F401
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()
flat = " ".join(client.get("/plan").get_data(as_text=True).split())

# Asserted against the phrase the code itself produced, not a copy of
# it written out here: a test that hardcodes the wording fails the next
# time the wording improves, which says nothing about whether the number
# reached the page.
expected = next(s for s in build_plan.get_plan()
                if s["product_type_id"] == SPREAD)["steps"]
expected = next(s["job_count_detail"] for s in expected
                if s["activity_id"] == build_plan.MANUFACTURING)
assert expected in flat, (
    "the job count has to be ON the page -- a number computed and never "
    "rendered is the same as no feature", expected,
    flat[flat.find("Manufacture"):][:400])
assert "short of blueprints" in flat, (
    "asking for more runs than his free copies can carry has to say so, rather "
    "than quoting a job count for runs he has no blueprint for",
    flat[flat.find("Manufacture"):][:400])
print("   the page shows the job count and the shortfall")

short_step = next(s for s in build_plan.get_plan()
                  if s["product_type_id"] == SPREAD)["steps"]
short_step = next(s for s in short_step if s["activity_id"] == build_plan.MANUFACTURING)
assert short_step["job_count"]["short_by"] > 0, short_step["job_count"]
print(f"   {short_step['job_count_detail']}")

print()
print("ALL CASES PASSED")
