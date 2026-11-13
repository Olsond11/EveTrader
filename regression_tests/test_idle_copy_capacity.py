"""
Twenty-one invented copies sitting idle behind a target of four.

The maintainer, 2026-10-26: "Medium Core Defense Field Extender II already has 25
t2 blueprints created. The plan is only asking me manufacture 4."

Nothing was wrong with the 4 -- that was his target, and the copies are
capacity rather than intent. What was missing is that the app had no way
to SAY twenty-one invented copies were sitting behind it. Each one cost
an invention attempt, so they are paid-for stock doing nothing.

BOTH HALVES OR NEITHER. His copies are single-run, so using them is one
install each: twenty-one idle copies is twenty-one more trips to the
industry window. A note that showed only the idle ISK would be nagging
him toward work he may have declined on purpose -- which is why the cost
is asserted here as hard as the opportunity.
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
BP, ITEM, TRIT = 2501, 2502, 34

conn = db.get_connection()
cur = conn.cursor()
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (STATION,))
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
            "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
for type_id, name in [(BP, "Medium Core Defense Field Extender II Blueprint"),
                      (ITEM, "Medium Core Defense Field Extender II"),
                      (TRIT, "Tritanium")]:
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
            "product_type_id, quantity) VALUES (?, 1, ?, 1)", (BP, ITEM))
cur.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
            "material_type_id, quantity) VALUES (?, 1, ?, 100)", (BP, TRIT))
cur.execute("INSERT INTO sde_blueprints (blueprint_type_id, max_production_limit) "
            "VALUES (?, 300)", (BP,))
# 25 invented copies, SINGLE RUN each (the maintainer, 2026-10-26: "T2 copies are
# just single run for these"). 25 copies is 25 units of capacity, not
# 250 -- and 25 installs.
for n in range(25):
    cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
                "location_id, quantity, material_efficiency, time_efficiency, runs) "
                "VALUES (?, ?, ?, ?, -2, 2, 4, 1)", (8200 + n, CHAR, BP, STATION))
cur.execute("INSERT INTO build_plan_items (product_type_id, target_quantity, created_at) "
            "VALUES (?, 4, ?)", (ITEM, time.time()))
conn.commit()
conn.close()

import build_plan


def line():
    return build_plan.get_plan()[0]


print("=" * 72)
print("1. The target is the target -- the copies don't change it")
print("=" * 72)

item = line()
step = next(s for s in item["steps"] if s["activity_id"] == build_plan.MANUFACTURING)
assert item["target_quantity"] == 4 and item["remaining"] == 4, item
assert step["runs"] == 4, (
    "owning 25 copies must not inflate what he asked for. The copies are "
    "capacity; the target is intent", step)
print(f"   target 4 -> {step['runs']} runs, {step['job_count_detail']}")

print("=" * 72)
print("2. ...but the 21 idle copies are now said out loud, with their cost")
print("=" * 72)

idle = item["idle_copies"]
assert idle is not None, "25 copies, 4 wanted -- there is something to say here"
assert idle["copies"] == 25, idle
assert idle["surplus_runs"] == 21, (
    "25 single-run copies is 25 units of capacity, 21 of them past this target",
    idle)
assert idle["surplus_jobs"] == 21, (
    "and a job can't span two copies, so using them is 21 separate installs. "
    "Reporting the idle stock without the bill would be nagging him toward work "
    "he may have declined on purpose", idle)
print(f"   {idle['copies']} copies, {idle['surplus_runs']} runs beyond target, "
      f"{idle['surplus_jobs']} installs to use them")

print("=" * 72)
print("3. Raise the target and the surplus shrinks to match")
print("=" * 72)

build_plan.update_item(item["id"], target_quantity=25)
full = line()
assert full["remaining"] == 25, full
assert full["idle_copies"] is None, (
    "every copy is spoken for now, so there is nothing idle to report -- a note "
    "that stayed would be telling him to use copies he has just committed",
    full["idle_copies"])
full_step = next(s for s in full["steps"] if s["activity_id"] == build_plan.MANUFACTURING)
assert full_step["runs"] == 25, full_step
assert full_step["job_count"]["jobs"] == 25, (
    "and the real cost of that target is 25 installs, one per copy",
    full_step["job_count"])
print(f"   target 25 -> {full_step['job_count_detail']}, no idle note")

build_plan.update_item(item["id"], target_quantity=4)

print("=" * 72)
print("4. An original has no idle capacity to report")
print("=" * 72)

# A BPO is always available -- it isn't stock sitting unused, and
# "unlimited copies idle" is not a sentence worth printing.
conn = db.get_connection()
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
             "location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (8300, ?, ?, ?, -1, 2, 4, -1)", (CHAR, BP, STATION))
conn.commit()
conn.close()
assert line()["idle_copies"] is None, line()["idle_copies"]
print("   BPO in hand -> nothing reported")

conn = db.get_connection()
conn.execute("DELETE FROM character_blueprints WHERE item_id = 8300")
conn.commit()
conn.close()

print("=" * 72)
print("5. Copies in a job aren't idle -- they're busy")
print("=" * 72)

conn = db.get_connection()
for n in range(20):
    conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
                 "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
                 "start_date, end_date, facility_id, cost) "
                 "VALUES (?, ?, 1, ?, ?, ?, 1, 'active', "
                 "'2026-10-26T10:00:00Z', '2026-10-27T10:00:00Z', ?, 1.0)",
                 (96000 + n, CHAR, BP, 8200 + n, ITEM, STATION))
conn.commit()
conn.close()

busy = line()
# 20 units are in flight, so the target of 4 is already covered and
# nothing remains to start -- but five copies are still sitting free.
assert busy["in_flight"] == 20, busy
busy_idle = busy["idle_copies"]
assert busy_idle is not None and busy_idle["copies"] == 5, (
    "the 20 copies in jobs are working, not idle. Counting them would invent a "
    "surplus out of work already underway", busy_idle)
assert busy_idle["surplus_jobs"] == 5, busy_idle
print(f"   20 copies busy -> {busy_idle['copies']} free, "
      f"{busy_idle['surplus_jobs']} installs to use them")

print("=" * 72)
print("6. It reaches the page")
print("=" * 72)

import app as flaskapp               # before app_routes: they import `app`
import app_routes.build_plan_routes  # noqa: F401
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()
flat = " ".join(client.get("/plan").get_data(as_text=True).split())
assert "5 copies in hand" in flat, flat[flat.find("Medium Core"):][:400]
assert "5 more installs to use them" in flat, flat[flat.find("copies in hand"):][:300]
print("   the plan line says it")

print()
print("ALL CASES PASSED")
