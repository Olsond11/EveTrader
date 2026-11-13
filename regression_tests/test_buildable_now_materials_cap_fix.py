import sys, types, tempfile, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import industry_calculator as ic

# --- Unit test for the binary-search helper itself against a brute-force
# reference implementation, across the exact adversarial case that
# demonstrated the old `have // needed(1)` shortcut under-counting (base
# 7 @ ME 10%, 26 on hand: true max is 4 runs, the old naive shortcut said
# 3), plus a fuzz sweep to make sure the fix doesn't just special-case
# that one example. ---
import math

def brute_force_max_runs(base_quantity, modifier, have):
    n = 0
    while True:
        needed = max(n + 1, math.ceil(round((n + 1) * base_quantity * modifier, 2)))
        if needed > have:
            return n
        n += 1
        if n > have:  # needed(n) >= n always, so this is a safe hard stop
            return n - 1


assert ic._max_runs_for_material(7, 0.9, 26) == 4, "the exact case that exposed the original bug"
print("OK: base=7, ME=10%, have=26 -> 4 runs (was silently reported as 3 before the fix)")

import random
random.seed(42)
mismatches = []
for _ in range(20000):
    base_quantity = random.randint(1, 300)
    me = random.choice([0, 1, 2, 3, 4, 5, 6, 8, 10, 15, 20])
    modifier = 1 - me / 100
    have = random.randint(0, 2000)
    got = ic._max_runs_for_material(base_quantity, modifier, have)
    want = brute_force_max_runs(base_quantity, modifier, have)
    if got != want:
        mismatches.append((base_quantity, me, have, got, want))
assert not mismatches, f"mismatches vs brute force: {mismatches[:5]}"
print("OK: _max_runs_for_material matches a brute-force reference across 20,000 random cases")

assert ic._max_runs_for_material(0, 0.9, 100) is None
assert ic._max_runs_for_material(5, 0.9, 0) == 0
print("OK: edge cases (zero base_quantity, zero on hand) handled without crashing")

# --- End-to-end through get_buildable_now: seed the exact adversarial
# case as a real owned blueprint + real holdings, confirm the row now
# shows max_runs=4 (not the old buggy 3) and that "limited by materials"
# is never shown alongside an empty shortfall for the very next run --
# the self-contradictory UI state the bug produced. ---
now = time.time()
conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (100, 'Widget Blueprint')")
conn.execute("INSERT INTO items (type_id, name) VALUES (200, 'Widget')")
conn.execute("INSERT INTO items (type_id, name) VALUES (300, 'Component')")
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (now,))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (60003760, 'Jita IV - Moon 4', 30000142, 0)")
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (8001, 1001, 100, 60003760, -1, 10, 0, -1)
""")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 1, 200, 1, NULL)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 300, 7)")
conn.execute("""
    INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_blueprint_copy, is_singleton)
    VALUES (1, 1001, 300, 60003760, 'Hangar', 'station', 26, 0, 0)
""")
conn.commit()
conn.close()

results = ic.get_buildable_now(1001, 60003760, activity_id=ic.MANUFACTURING_ACTIVITY_ID)
assert len(results) == 1
row = results[0]
assert row["max_runs"] == 4, f"expected the fixed max_runs=4, got {row['max_runs']}"
assert row["limited_by"] == "materials"
# Consistency check: if the tool says you're limited by materials, it
# must NOT simultaneously claim nothing more is needed for one more run.
if row["limited_by"] == "materials":
    assert row["shortfall_for_next_run"], (
        "self-contradictory: 'limited by materials' but shortfall_for_next_run is empty"
    )
print("OK: get_buildable_now reports max_runs=4 end-to-end, with no self-contradictory shortfall")

print()
print("ALL MATERIALS-CAP FIX CASES PASSED")
