import sys
import types
import tempfile
import time

# --- stub external deps not installed in this sandbox ---

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import industry_calculator as ic

conn = db.get_connection()
now = time.time()

# Two characters -- only 1001 should ever show up in results for a
# scoped-to-1001 call, even though 1002 owns a blueprint at the SAME
# station with plenty of materials of its own. This is the core
# character-scoping assertion (mirrors the multi-character bug fixed
# earlier this session -- a feature this NEW must not reintroduce it).
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (now,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1002, 'the maintainer Alt', 0, 1, ?)", (now,))

STATION_A = 60003760  # Jita
STATION_B = 60008494  # Amarr
conn.execute("INSERT INTO stations (location_id, name, system_id) VALUES (?, 'Jita IV - Moon 4', 30000142)", (STATION_A,))
conn.execute("INSERT INTO stations (location_id, name, system_id) VALUES (?, 'Amarr VIII', 30002187)", (STATION_B,))

# Items: a BPO blueprint (type 100) whose product is type 200, needing
# 10x material 300 and 5x material 301 per run (ME 0 for simplicity).
conn.execute("INSERT INTO items (type_id, name) VALUES (100, 'Widget Blueprint')")
conn.execute("INSERT INTO items (type_id, name) VALUES (200, 'Widget')")
conn.execute("INSERT INTO items (type_id, name) VALUES (300, 'Tritanium')")
conn.execute("INSERT INTO items (type_id, name) VALUES (301, 'Pyerite')")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity) VALUES (100, 1, 200, 1)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 300, 10)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 301, 5)")

# A second blueprint (type 101, product 201) that's a BPC with only 2
# runs left, needing 1x material 302 per run -- character 1001 has
# effectively unlimited material 302, so the BLUEPRINT's own run count
# should be the binding constraint, not materials.
conn.execute("INSERT INTO items (type_id, name) VALUES (101, 'Gadget Blueprint (Copy)')")
conn.execute("INSERT INTO items (type_id, name) VALUES (201, 'Gadget')")
conn.execute("INSERT INTO items (type_id, name) VALUES (302, 'Mexallon')")
conn.execute("INSERT INTO items (type_id, name) VALUES (3293, 'Container')")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity) VALUES (101, 1, 201, 1)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (101, 1, 302, 1)")

# character_blueprints: 1001 owns both (BPO widget + 2-run BPC gadget) at
# STATION_A; 1002 also owns a widget blueprint at STATION_A (to prove
# character scoping) plus 1001 separately owns ANOTHER widget blueprint
# at STATION_B (to prove station scoping).
conn.execute("""
    INSERT INTO character_blueprints
    (item_id, character_id, type_id, location_id, quantity, runs, material_efficiency, time_efficiency)
    VALUES (1, 1001, 100, ?, -1, -1, 0, 0)
""", (STATION_A,))
conn.execute("""
    INSERT INTO character_blueprints
    (item_id, character_id, type_id, location_id, quantity, runs, material_efficiency, time_efficiency)
    VALUES (2, 1001, 101, ?, -2, 2, 0, 0)
""", (STATION_A,))
conn.execute("""
    INSERT INTO character_blueprints
    (item_id, character_id, type_id, location_id, quantity, runs, material_efficiency, time_efficiency)
    VALUES (3, 1002, 100, ?, -1, -1, 0, 0)
""", (STATION_A,))
conn.execute("""
    INSERT INTO character_blueprints
    (item_id, character_id, type_id, location_id, quantity, runs, material_efficiency, time_efficiency)
    VALUES (4, 1001, 100, ?, -1, -1, 0, 0)
""", (STATION_B,))

# character_assets: 1001 has 35x Tritanium (300) and 5x Pyerite (301) at
# STATION_A directly in their hangar (location_type "station") -- enough
# for 3 full runs of the widget (limited by Pyerite: 5 // 5 = 1... wait,
# recompute: need 10 Tritanium + 5 Pyerite per run. 35 // 10 = 3,
# 5 // 5 = 1 -- Pyerite is the binding constraint at exactly 1 run).
# Also 1001 has 500x Mexallon (302) NESTED INSIDE A CONTAINER that's
# itself sitting at STATION_A -- proves the containment walk-up works,
# not just direct station items.
conn.execute("""
    INSERT INTO character_assets
    (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_blueprint_copy, is_singleton)
    VALUES (10, 1001, 300, ?, 'Hangar', 'station', 35, 0, 0)
""", (STATION_A,))
conn.execute("""
    INSERT INTO character_assets
    (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_blueprint_copy, is_singleton)
    VALUES (11, 1001, 301, ?, 'Hangar', 'station', 5, 0, 0)
""", (STATION_A,))
# A container asset sitting directly in the station hangar...
conn.execute("""
    INSERT INTO character_assets
    (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_blueprint_copy, is_singleton)
    VALUES (12, 1001, 3293, ?, 'Hangar', 'station', 1, 0, 1)
""", (STATION_A,))
# ...and 500 Mexallon nested INSIDE that container (location_id = the
# container's own item_id 12, location_type = "item").
conn.execute("""
    INSERT INTO character_assets
    (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_blueprint_copy, is_singleton)
    VALUES (13, 1001, 302, 12, 'Locked', 'item', 500, 0, 0)
""")

# 1002 (the OTHER character) has a huge pile of Tritanium/Pyerite at the
# SAME station -- if character scoping is broken, 1001's results would
# show way more than 1 run buildable for the widget.
conn.execute("""
    INSERT INTO character_assets
    (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_blueprint_copy, is_singleton)
    VALUES (20, 1002, 300, ?, 'Hangar', 'station', 100000, 0, 0)
""", (STATION_A,))
conn.execute("""
    INSERT INTO character_assets
    (item_id, character_id, type_id, location_id, location_flag, location_type, quantity, is_blueprint_copy, is_singleton)
    VALUES (21, 1002, 301, ?, 'Hangar', 'station', 100000, 0, 0)
""", (STATION_A,))

conn.commit()
conn.close()

# --- 1. Character scoping: 1001's results must NOT be inflated by 1002's huge stockpile ---
results_1001 = ic.get_buildable_now(1001, STATION_A)
widget = next(r for r in results_1001 if r["type_id"] == 100)
assert widget["max_runs"] == 1, f"expected 1001's widget max_runs=1 (Pyerite-limited: 5//5), got {widget['max_runs']} -- possible character-scoping leak from 1002's stockpile"
assert widget["limited_by"] == "materials", f"expected materials-limited, got {widget}"
print("Character scoping OK: 1001's results reflect only 1001's own assets, not 1002's stockpile at the same station")

# --- 2. Station scoping: 1001 also owns a widget BPO at STATION_B, but has NO materials there ---
results_1001_b = ic.get_buildable_now(1001, STATION_B)
widget_b = next(r for r in results_1001_b if r["type_id"] == 100)
assert widget_b["max_runs"] == 0, f"expected 0 runs at STATION_B (no materials synced there), got {widget_b['max_runs']}"
print("Station scoping OK: same character's blueprint at a DIFFERENT station sees zero materials, not STATION_A's stock")

# --- 3. Containment walk-up: nested Mexallon inside a container must still count toward the gadget BPC ---
gadget = next(r for r in results_1001 if r["type_id"] == 101)
assert gadget["max_runs"] == 2, f"expected gadget max_runs capped at BPC's 2 remaining runs (materials allow far more via nested container), got {gadget}"
assert gadget["limited_by"] == "blueprint_runs", f"expected blueprint_runs-limited (materials are plentiful), got {gadget}"
assert gadget["shortfall_for_next_run"] == [], f"expected no shortfall shown when limited by the copy's own runs, got {gadget['shortfall_for_next_run']}"
print("Containment walk-up OK: materials nested inside a container at the station are correctly counted")
print("BPC run-cap OK: blueprint copy's own remaining runs correctly caps max_runs even when materials allow more, and shortfall is suppressed in that case")

# --- 4. Shortfall-for-next-run: the widget (materials-limited at 1 run) should show what's needed for run 2 ---
short_by_type = {s["type_id"]: s["short_qty"] for s in widget["shortfall_for_next_run"]}
# Run 2 needs 20 Tritanium (have 35, fine) + 10 Pyerite (have 5, short 5).
assert short_by_type.get(301) == 5, f"expected Pyerite shortfall of 5 for one more run, got {short_by_type}"
assert 300 not in short_by_type, f"Tritanium has enough for run 2 (35 >= 20), should not appear in shortfall, got {short_by_type}"
print("Shortfall-for-next-run OK: only the actually-short material is listed, with the correct quantity")

# --- 5. Unknown character/location combination returns [] rather than erroring ---
assert ic.get_buildable_now(999999, STATION_A) == [], "unknown character_id should return an empty list, not error"
assert ic.get_buildable_now(1001, 999999) == [], "a station with no owned blueprints should return an empty list"
print("Empty-result edge cases OK")

print("ALL CASES PASSED")
