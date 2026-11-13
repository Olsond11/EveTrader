"""
Don't tell him to copy a blueprint he already has 330 runs of.

The maintainer, 2026-10-26: "Planning is still off when it comes to copies. It is
suggesting I make 10 copies of the nanofiber internal structure, but I
already have 2 copies with a total of 330 runs."

expand_steps checked the T2 copies in his hangar (_owned_blueprint) and
sized the invention step against them -- and then sized the COPYING step
from the T2 copies it wanted, having never once looked at the T1 copies
the copying step exists to produce. A hangar with hundreds of usable
runs in it read exactly like an empty one.

TWO FIXES, PULLING OPPOSITE WAYS

  * Subtract what he holds. This is what he reported, and it makes the
    number smaller -- usually to nothing.
  * Count in the right unit, which makes it bigger. The step asked for
    `copies_short`: the number of T2 copies wanted. An invention attempt
    consumes one run of a T1 copy and only succeeds sometimes, so two
    usable copies at 34% needs about six attempts and therefore six
    copy runs. Asking for two leaves the run stalled four attempts in --
    the exact failure expand_steps' own docstring warned about while the
    code went on doing it.

Both have to land together or the number is wrong in one direction or
the other.

WHY RUNS AND NOT COPIES: an invention job's `runs` IS its attempt count
-- that is how _invention_in_flight has read it since it was written --
and those runs come off the T1 copy feeding it. So 2 copies x 165 runs
is 330 attempts, not 2.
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
T1_BP, T2_BP, T2_ITEM, TRIT = 2300, 2301, 2302, 34

conn = db.get_connection()
cur = conn.cursor()
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (STATION,))
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
            "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
for type_id, name in [(T1_BP, "Nanofiber Internal Structure I Blueprint"),
                      (T2_BP, "Nanofiber Internal Structure II Blueprint"),
                      (T2_ITEM, "Nanofiber Internal Structure II"),
                      (TRIT, "Tritanium")]:
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
            "product_type_id, quantity) VALUES (?, 1, ?, 1)", (T2_BP, T2_ITEM))
cur.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
            "material_type_id, quantity) VALUES (?, 1, ?, 500)", (T2_BP, TRIT))
cur.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
            "material_type_id, quantity) VALUES (?, 5, ?, 10)", (T1_BP, TRIT))
# Invention: a 34% chance of a 10-run T2 copy.
cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
            "product_type_id, quantity, probability) VALUES (?, 8, ?, 10, 0.34)",
            (T1_BP, T2_BP))
conn.commit()
conn.close()

import build_plan

ACTIVITIES = {build_plan.COPYING: "copy", build_plan.INVENTION: "invent",
              build_plan.MANUFACTURING: "manufacture"}


def steps_for(units=12):
    conn = db.get_connection()
    cur = conn.cursor()
    out = build_plan.expand_steps(cur, T2_ITEM, units)
    conn.close()
    return {ACTIVITIES[s["activity_id"]]: s for s in out}


def own_t1(item_id, runs, quantity=-2):
    conn = db.get_connection()
    conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
                 "location_id, quantity, material_efficiency, time_efficiency, runs) "
                 "VALUES (?, ?, ?, ?, ?, 0, 0, ?)",
                 (item_id, CHAR, T1_BP, STATION, quantity, runs))
    conn.commit()
    conn.close()


def forget_t1():
    conn = db.get_connection()
    conn.execute("DELETE FROM character_blueprints WHERE type_id = ?", (T1_BP,))
    conn.execute("DELETE FROM character_industry_jobs")
    conn.commit()
    conn.close()


print("=" * 72)
print("1. With no T1 copies, the copy step covers the ATTEMPTS")
print("=" * 72)

cold = steps_for(12)
attempts = cold["invent"]["runs"]
assert attempts > 0, cold["invent"]
assert "copy" in cold, cold
assert cold["copy"]["runs"] == attempts, (
    "one T1 copy run is consumed per attempt, so the copy step has to cover "
    "every attempt. Sizing it to the two T2 copies wanted leaves the run "
    "stalled four attempts in", cold["copy"], attempts)
print(f"   12 units -> {attempts} attempts, {cold['copy']['runs']} T1 copy runs")
print(f"   {cold['copy']['detail']}")

print("=" * 72)
print("2. The maintainer's case: two copies, 330 runs, nothing to copy")
print("=" * 72)

own_t1(7001, 165)
own_t1(7002, 165)
held = steps_for(12)
assert "copy" not in held, (
    "330 runs is 330 attempts. Asking him to make more copies of a blueprint he "
    "has hundreds of runs of is the bug he reported", held.get("copy"))
assert held["invent"]["runs"] == attempts, (
    "the invention step is unchanged -- the attempts still have to be run, they "
    "just don't need new copies first", held["invent"])
assert "already hold" in held["invent"]["detail"], (
    "and it has to SAY the copies are already in hand. A copy step that silently "
    "vanishes reads the same as one that was never considered",
    held["invent"]["detail"])
print(f"   {held['invent']['detail']}")

print("=" * 72)
print("3. Partial cover asks only for the shortfall")
print("=" * 72)

forget_t1()
own_t1(7003, 2)
partial = steps_for(12)
assert partial["copy"]["runs"] == attempts - 2, (
    "two runs in hand, so two fewer to make", partial["copy"], attempts)
assert "2 already in your hangar" in partial["copy"]["detail"], partial["copy"]["detail"]
print(f"   {partial['copy']['detail']}")

print("=" * 72)
print("4. An ORIGINAL supplies no attempts at all")
print("=" * 72)

# Invention needs a COPY -- which is the whole reason the copying step
# exists. Counting a BPO here would delete the step that makes the thing
# invention consumes, and the chain would never start.
forget_t1()
own_t1(7004, -1, quantity=-1)
with_bpo = steps_for(12)
assert "copy" in with_bpo, (
    "he owns the T1 original and no copy of it. Invention cannot be run from an "
    "original, so the copies still have to be made", with_bpo)
assert with_bpo["copy"]["runs"] == attempts, with_bpo["copy"]
assert "already in your hangar" not in with_bpo["copy"]["detail"], (
    "and it must not claim he has runs in hand when what he has is a BPO",
    with_bpo["copy"]["detail"])
print(f"   BPO only -> {with_bpo['copy']['detail']}")

print("=" * 72)
print("5. A copy locked in a job can't feed another one")
print("=" * 72)

forget_t1()
own_t1(7005, 330)
conn = db.get_connection()
conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
             "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
             "start_date, end_date, facility_id, cost) "
             "VALUES (95001, ?, 5, ?, 7005, ?, 1, 'active', "
             "'2026-10-26T10:00:00Z', '2026-10-27T10:00:00Z', ?, 1.0)",
             (CHAR, T1_BP, T1_BP, STATION))
conn.commit()
conn.close()

busy = steps_for(12)
assert "copy" in busy, (
    "his only T1 copy is sitting in a job, so its runs cannot be fed to an "
    "invention job as well -- the plan has to ask for more", busy)
assert busy["copy"]["runs"] == attempts, busy["copy"]
print(f"   only copy busy -> {busy['copy']['detail']}")

print()
print("ALL CASES PASSED")
