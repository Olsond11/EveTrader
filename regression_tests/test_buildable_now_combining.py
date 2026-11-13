import sys
import types
import tempfile
import time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import industry_calculator as ic

STATION_A = 60003760
now = time.time()

conn = db.get_connection()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (now,))
conn.execute("INSERT INTO stations (location_id, name, system_id) VALUES (?, 'Jita IV - Moon 4', 30000142)", (STATION_A,))

conn.execute("INSERT INTO items (type_id, name) VALUES (100, 'Widget Blueprint')")
conn.execute("INSERT INTO items (type_id, name) VALUES (200, 'Widget')")
conn.execute("INSERT INTO items (type_id, name) VALUES (300, 'Tritanium')")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity) VALUES (100, 1, 200, 1)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 300, 10)")

# TWO separate BPC copies of the SAME blueprint type (100), same ME (5),
# at the SAME station -- copy A has 3 runs left, copy B has 4 runs left.
# If materials-limited runs were (incorrectly) computed independently
# per copy and then summed, each copy would see floor(55/10)=5 runs
# available from materials alone, capped individually at 3 and 4 --
# summing those capped numbers (3+4=7) or the raw material caps (5+5=10)
# would both overstate what's actually buildable. The correct combined
# answer treats the 55 Tritanium as ONE shared pool: floor(55/10)=5
# materials-limited runs total, capped by the combined blueprint runs
# (3+4=7), giving max_runs = min(5, 7) = 5.
conn.execute("""
    INSERT INTO character_blueprints
    (item_id, character_id, type_id, location_id, quantity, runs, material_efficiency, time_efficiency)
    VALUES (1, 1001, 100, ?, -2, 3, 5, 0)
""", (STATION_A,))
conn.execute("""
    INSERT INTO character_blueprints
    (item_id, character_id, type_id, location_id, quantity, runs, material_efficiency, time_efficiency)
    VALUES (2, 1001, 100, ?, -2, 4, 5, 0)
""", (STATION_A,))
conn.execute("""
    INSERT INTO character_assets
    (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_blueprint_copy, is_singleton)
    VALUES (10, 1001, 300, ?, 'Hangar', 'station', 55, 0, 0)
""", (STATION_A,))
conn.commit()
conn.close()

results = ic.get_buildable_now(1001, STATION_A)
assert len(results) == 1, f"expected the two same-type/same-ME copies to combine into ONE row, got {len(results)} rows"
row = results[0]

assert row["combined_copies"] == 2, f"expected combined_copies=2, got {row['combined_copies']}"
assert set(row["item_ids"]) == {1, 2}, f"expected both copy item_ids present, got {row['item_ids']}"
assert row["blueprint_runs_remaining"] == 7, f"expected summed blueprint runs 3+4=7, got {row['blueprint_runs_remaining']}"
assert row["max_runs"] == 5, f"expected max_runs=5 (55 Tritanium // 10 per run, shared pool -- NOT 7 or 10), got {row['max_runs']}"
assert row["limited_by"] == "materials", f"expected materials-limited (5 < 7), got {row['limited_by']}"

short_by_type = {s["type_id"]: s["short_qty"] for s in row["shortfall_for_next_run"]}
# Run 6 at ME 5%: ceil(6 * 10 * 0.95) = ceil(57.0) = 57 Tritanium needed, have 55 -> short 2.
assert short_by_type.get(300) == 2, f"expected ME-adjusted shortfall of 2 for one more run (6th), got {short_by_type}"

print("OK: two copies of the identical blueprint (same type + ME) at one station combine into a single row")
print("OK: materials-limited runs computed ONCE against the shared holdings pool, not double-counted per copy")
print("OK: blueprint-side runs cap is the sum across all combined copies")
print("OK: shortfall-for-next-run reflects the combined group's true position, not a single copy's")

# --- Sanity: a DIFFERENT ME on a third copy must NOT be folded into the same group ---
conn = db.get_connection()
conn.execute("""
    INSERT INTO character_blueprints
    (item_id, character_id, type_id, location_id, quantity, runs, material_efficiency, time_efficiency)
    VALUES (3, 1001, 100, ?, -2, 10, 8, 0)
""", (STATION_A,))
conn.commit()
conn.close()

results2 = ic.get_buildable_now(1001, STATION_A)
assert len(results2) == 2, f"expected a 3rd copy at a DIFFERENT ME to stay a separate row, got {len(results2)} rows"
mes = sorted(r["material_efficiency"] for r in results2)
assert mes == [5, 8], f"expected two distinct ME groups (5 and 8), got {mes}"
print("OK: a copy with a different ME is kept as its own separate row, never blended into the other group")

print()
print("ALL CASES PASSED")
