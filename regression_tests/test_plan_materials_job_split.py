"""
The Build Plan's material figures must be costed PER JOB too
(follow-on from test_shopping_list_job_split).

_step_materials fed the whole run count to the ME formula as a single
job, exactly as get_shopping_list did. That understates any
manufacturing step whose runs will be split, and it does so twice over:

  1. the plan's own per-step materials and pricing, and
  2. committed_materials -- what OPEN plan lines are going to eat --
     which the opportunities shopping list subtracts as unavailable
     stock. Under-count that and the next shopping list credits the user
     with material already promised elsewhere, and comes up short for a
     completely different reason than the rounding itself.

Invention and copying are deliberately NOT split: they aren't ME-reduced,
so with modifier 1 the formula returns runs * base_quantity whatever the
split, and computing one would cost queries to reach the same answer.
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

JITA = 60003760
SYS = 30000142
CHAR = 1001
BP_TYPE = 100
PRODUCT = 300
MATERIAL = 400
BASE_PER_RUN = 3
ME = 10
CAP = 3
RUNS = 20

ONE_JOB_TOTAL = 54      # ceil(20 * 3 * 0.9)
SPLIT_TOTAL = 60        # 6 x ceil(3*3*0.9) + ceil(2*3*0.9)

conn = db.get_connection()
for tid, name in [(BP_TYPE, "Widget Blueprint"), (PRODUCT, "Widget"), (MATERIAL, "Widget Part")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (tid, name))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', ?, 0)", (JITA, SYS))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (?, 'Main', 1, 1, ?)", (CHAR, time.time()))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) "
             "VALUES (?, 1, ?, 1, NULL)", (BP_TYPE, PRODUCT))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) "
             "VALUES (?, 1, ?, ?)", (BP_TYPE, MATERIAL, BASE_PER_RUN))
conn.execute("INSERT INTO sde_blueprints (blueprint_type_id, max_production_limit) VALUES (?, ?)",
             (BP_TYPE, CAP))
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, "
             "quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (9001, ?, ?, ?, -2, ?, 0, 1000)", (CHAR, BP_TYPE, JITA, ME))
conn.commit()
conn.close()

import build_plan

print("=" * 72)
print("1. A manufacturing step is costed per job")
print("=" * 72)
conn = db.get_connection()
cur = conn.cursor()
step = {"blueprint_type_id": BP_TYPE, "runs": RUNS,
        "activity_id": build_plan.MANUFACTURING}
mats = build_plan._step_materials(cur, step)
conn.close()
assert mats, "the step produced no materials at all"
line = next(m for m in mats if m["type_id"] == MATERIAL)
print(f"   {line['name']}: {line['quantity']}")
assert line["quantity"] == SPLIT_TOTAL, (
    f"the plan says {line['quantity']}; installing {RUNS} runs at {CAP} per job "
    f"consumes {SPLIT_TOTAL}. {ONE_JOB_TOTAL} is the single-job figure.")


print("=" * 72)
print("2. committed_materials carries the same correction")
print("=" * 72)
# This is the number the opportunities shopping list subtracts as stock
# already spoken for. Understating it hands the user back material that
# an open plan line is going to eat.
build_plan.add_item(PRODUCT, RUNS)
committed = build_plan.committed_materials()
assert MATERIAL in committed, (
    f"the open plan line claims no {MATERIAL}: {committed}")
print(f"   committed {committed[MATERIAL]['name']}: {committed[MATERIAL]['quantity']}")
assert committed[MATERIAL]["quantity"] == SPLIT_TOTAL, (
    f"committed_materials says {committed[MATERIAL]['quantity']}, should be "
    f"{SPLIT_TOTAL}. At {ONE_JOB_TOTAL} the next shopping list credits "
    f"{SPLIT_TOTAL - ONE_JOB_TOTAL} units of stock that are already promised.")


print("=" * 72)
print("3. Non-manufacturing steps are unchanged")
print("=" * 72)
# ME doesn't apply here, so modifier is 1 and the total is runs * base
# whatever the split -- which means asserting the QUANTITY cannot tell
# the two branches apart. The real claim is that no job split is even
# computed for these, since it would cost queries to arrive at the same
# number, so that is what is checked: job_plan must not be called.
import industry_calculator.blueprints as _bp_spy

_calls = []
_real_job_plan = _bp_spy.job_plan
_bp_spy.job_plan = lambda *a, **k: (_calls.append(a[1:2]), _real_job_plan(*a, **k))[1]

conn = db.get_connection()
cur = conn.cursor()
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) "
             "VALUES (?, 8, ?, ?)", (BP_TYPE, MATERIAL, BASE_PER_RUN))
conn.commit()
invent = build_plan._step_materials(
    cur, {"blueprint_type_id": BP_TYPE, "runs": RUNS, "activity_id": 8})
conn.close()
inv_line = next((m for m in invent if m["type_id"] == MATERIAL), None)
assert inv_line is not None, invent
print(f"   invention: {inv_line['quantity']} (exactly {RUNS} x {BASE_PER_RUN})")
assert inv_line["quantity"] == RUNS * BASE_PER_RUN, (
    f"invention materials changed: {inv_line['quantity']} != {RUNS * BASE_PER_RUN}")
assert not _calls, (
    f"job_plan was called {len(_calls)} time(s) for a non-manufacturing step. "
    "It can only return the same number there, so those are wasted queries "
    "on every plan render.")
_bp_spy.job_plan = _real_job_plan

print("")
print("ALL PLAN MATERIAL JOB SPLIT CASES PASSED")
