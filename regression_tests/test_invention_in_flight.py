"""
The plan counts invention already underway.

The maintainer, 2026-10-25: his Build Plan line for Small Capacitor Control
Circuit II told him to copy the T1 blueprint and run invention
attempts, while an invention job for exactly that blueprint was already
running and delivering the next morning.

The cause: `_in_flight` looks only at MANUFACTURING jobs for the
finished product. Work underway one step up the chain -- the invention
that produces the copies the plan is asking him to invent -- was counted
nowhere, so the plan kept proposing it.

WHY ATTEMPTS AND NOT COPIES

expand_steps sizes the invention step in ATTEMPTS ("~6 attempts at 34%
for 2 usable copies"), and a running invention job reports attempts. So
the subtraction is attempts minus attempts.

Converting running attempts into expected successful COPIES first --
the obvious-looking alternative -- would run the success probability a
second time and assume how many runs each invented copy carries. Two
extra guesses layered onto a correction, each able to be wrong in the
direction that matters.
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
T1_BP, T2_BP = 31371, 31377      # his real ids, for readability
T2_ITEM = 31376
TRIT = 34

conn = db.get_connection()
cur = conn.cursor()
for type_id, name in [(T1_BP, "Small Capacitor Control Circuit I Blueprint"),
                      (T2_BP, "Small Capacitor Control Circuit II Blueprint"),
                      (T2_ITEM, "Small Capacitor Control Circuit II"),
                      (TRIT, "Tritanium")]:
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (STATION,))
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
            "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
cur.execute("INSERT INTO sde_blueprint_products "
            "(blueprint_type_id, activity_id, product_type_id, quantity) "
            "VALUES (?, 1, ?, 1)", (T2_BP, T2_ITEM))
cur.execute("INSERT INTO sde_blueprint_materials "
            "(blueprint_type_id, activity_id, material_type_id, quantity) "
            "VALUES (?, 1, ?, 500)", (T2_BP, TRIT))
cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
            "product_type_id, quantity, probability) VALUES (?, 8, ?, 10, 0.34)",
            (T1_BP, T2_BP))
# He owns the T1 original he invents from, and NO T2 copy -- every one
# was consumed by the manufacturing jobs that used it.
cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
            "location_id, quantity, material_efficiency, time_efficiency, runs) "
            "VALUES (6001, ?, ?, ?, -1, 0, 0, -1)", (CHAR, T1_BP, STATION))
conn.commit()
conn.close()

import build_plan

ACTIVITIES = {build_plan.COPYING: "copy", build_plan.INVENTION: "invent",
              build_plan.MANUFACTURING: "manufacture"}


def steps_for(units):
    conn = db.get_connection()
    cur = conn.cursor()
    out = build_plan.expand_steps(cur, T2_ITEM, units)
    conn.close()
    return {ACTIVITIES[s["activity_id"]]: s for s in out}


print("=" * 72)
print("1. With nothing running, it asks for the whole chain")
print("=" * 72)

before = steps_for(12)
assert "copy" in before and "invent" in before, before
baseline_attempts = before["invent"]["runs"]
assert baseline_attempts > 0, before
print(f"   copy {before['copy']['runs']}, invent {baseline_attempts} attempts, "
      f"manufacture {before['manufacture']['runs']}")

print("=" * 72)
print("2. Attempts already running come off what to start")
print("=" * 72)

conn = db.get_connection()
conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
             "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
             "start_date, end_date, facility_id, cost) "
             "VALUES (676824065, ?, 8, ?, 6001, ?, 12, 'active', "
             "'2026-10-25T14:03:45Z', '2026-10-26T11:10:57Z', ?, 100.0)",
             (CHAR, T1_BP, T2_BP, STATION))
conn.commit()
conn.close()

after = steps_for(12)
assert after["invent"]["runs"] == 0, (
    "12 attempts are already running and only ~6 were wanted, so there is nothing "
    "to start", after["invent"])
assert "copy" not in after, (
    "no attempts left to start means no T1 copies to make for them either",
    sorted(after))
assert after["invent"]["running_attempts"] == 12, after["invent"]
assert after["invent"]["running_until"] == "2026-10-26T11:10:57Z", after["invent"]
assert "already running" in after["invent"]["detail"], after["invent"]["detail"]
assert "manufacture" in after, (
    "the manufacturing step still stands -- the copies are coming, the units are not")
print(f"   {after['invent']['detail']}")

# The step is KEPT at zero rather than dropped: a vanished invention
# step reads exactly like one that was never considered, which is the
# ambiguity that cost an afternoon.
assert after["invent"]["activity_id"] == build_plan.INVENTION
print("   the step stays, saying why, instead of silently disappearing")

print("=" * 72)
print("3. A shortfall beyond what's running still shows")
print("=" * 72)

big = steps_for(120)
assert big["invent"]["runs"] > 0, (
    "120 units needs far more than 12 attempts' worth; the rest has to be asked for",
    big["invent"])
assert big["invent"]["running_attempts"] == 12, big["invent"]
assert "12 already running" in big["invent"]["detail"], big["invent"]["detail"]
assert "copy" in big, "attempts still to start need T1 copies to run them on"
# Subtracting must not overshoot: what it asks for plus what is running
# has to be at least what it would have asked for cold.
cold_big_attempts = None
conn = db.get_connection()
conn.execute("UPDATE character_industry_jobs SET status = 'delivered' WHERE job_id = 676824065")
conn.commit()
conn.close()
cold_big_attempts = steps_for(120)["invent"]["runs"]
conn = db.get_connection()
conn.execute("UPDATE character_industry_jobs SET status = 'active' WHERE job_id = 676824065")
conn.commit()
conn.close()
assert big["invent"]["runs"] + 12 >= cold_big_attempts, (
    "subtracting the running attempts must not remove MORE than is running",
    big["invent"]["runs"], cold_big_attempts)
print(f"   120 units: {big['invent']['detail']}")
print(f"   (cold it would ask {cold_big_attempts}; "
      f"{big['invent']['runs']} + 12 running covers it)")

print("=" * 72)
print("4. Only jobs that are really still coming count")
print("=" * 72)

for status, should_count in (("delivered", False), ("cancelled", False),
                             ("paused", True), ("ready", True), ("active", True)):
    conn = db.get_connection()
    conn.execute("UPDATE character_industry_jobs SET status = ? WHERE job_id = 676824065",
                 (status,))
    conn.commit()
    conn.close()
    result = steps_for(12)["invent"]
    counted = result.get("running_attempts", 0) == 12
    assert counted == should_count, (status, result)
    print(f"   status={status:<10} counted={counted}")

# 'ready' is the one worth saying out loud: the job has finished but the
# copies are still attached to it until collected, so they really are
# still coming and must not be re-invented.
print("   ('ready' counts -- finished but not collected is still on its way)")

print("=" * 72)
print("5. A manufacturing job on the same blueprint is not invention")
print("=" * 72)

conn = db.get_connection()
conn.execute("UPDATE character_industry_jobs SET status = 'delivered' WHERE job_id = 676824065")
conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
             "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
             "start_date, end_date, facility_id, cost) "
             "VALUES (999001, ?, 1, ?, 6001, ?, 50, 'active', "
             "'2026-10-25T14:03:45Z', '2026-10-26T11:10:57Z', ?, 100.0)",
             (CHAR, T1_BP, T2_BP, STATION))
conn.commit()
conn.close()

manufacturing_only = steps_for(12)["invent"]
assert manufacturing_only.get("running_attempts", 0) == 0, (
    "a manufacturing job on the T1 blueprint produces no invented copies; counting "
    "its runs as attempts would cancel invention that genuinely has to happen",
    manufacturing_only)
assert manufacturing_only["runs"] > 0, manufacturing_only
print(f"   a 50-run manufacturing job counts 0 attempts: {manufacturing_only['detail']}")

print()
print("ALL CASES PASSED")
