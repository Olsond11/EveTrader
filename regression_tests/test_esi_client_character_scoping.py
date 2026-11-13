"""
Directly verifies the fix for the correctness bug flagged in
MULTI_CHARACTER_PLAN.md: each store_* sync function's stale-prune must be
scoped to the character being synced, or one character's sync wipes
every other character's rows. Syncs two characters back-to-back and
checks both survive.
"""
import sys, types, tempfile

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA_STATION = 60003760
conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, ?, 0)", (JITA_STATION, "Jita IV - Moon 4", 30000142))
for type_id, name in [(3327, "Mass Production"), (100, "Widget I Blueprint"), (300, "Widget")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, 0)")
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1002, 'the maintainer Alt', 0, 1, 0)")
conn.commit()
conn.close()

import esi_client as ec

print("=" * 70)
print("store_character_skills -- two characters, both survive each other's syncs")
print("=" * 70)
ec.store_character_skills(1001, {"skills": [{"skill_id": 3327, "trained_skill_level": 5, "skillpoints_in_skill": 256000, "active_skill_level": 5}]})
ec.store_character_skills(1002, {"skills": [{"skill_id": 3327, "trained_skill_level": 3, "skillpoints_in_skill": 90000, "active_skill_level": 3}]})
conn = db.get_connection()
cur = conn.cursor()
cur.execute("SELECT character_id, trained_skill_level FROM character_skills ORDER BY character_id")
rows = cur.fetchall()
conn.close()
assert rows == [(1001, 5), (1002, 3)], rows
print(f"OK: both characters' skill rows intact after both synced -- {rows}")

print("=" * 70)
print("re-syncing character 1001 (empty this time -- skill list changed) must NOT touch 1002's row")
print("=" * 70)
ec.store_character_skills(1001, {"skills": []})
conn = db.get_connection()
cur = conn.cursor()
cur.execute("SELECT character_id, trained_skill_level FROM character_skills ORDER BY character_id")
rows = cur.fetchall()
conn.close()
assert rows == [(1002, 3)], rows
print(f"OK: 1001's now-stale skill row was correctly pruned, 1002's untouched -- {rows}")

print("=" * 70)
print("store_character_blueprints -- two characters, both survive each other's syncs")
print("=" * 70)
ec.store_character_blueprints(1001, [{"item_id": 9001, "type_id": 100, "location_id": JITA_STATION, "quantity": -1, "material_efficiency": 10, "time_efficiency": 20, "runs": -1}])
ec.store_character_blueprints(1002, [{"item_id": 9002, "type_id": 100, "location_id": JITA_STATION, "quantity": -2, "material_efficiency": 0, "time_efficiency": 0, "runs": 5}])
conn = db.get_connection()
cur = conn.cursor()
cur.execute("SELECT item_id, character_id FROM character_blueprints ORDER BY item_id")
rows = cur.fetchall()
conn.close()
assert rows == [(9001, 1001), (9002, 1002)], rows
print(f"OK: both characters' blueprints intact -- {rows}")

print("=" * 70)
print("store_character_industry_jobs -- two characters, both survive each other's syncs")
print("=" * 70)
job1 = {"job_id": 555001, "activity_id": 1, "blueprint_type_id": 100, "blueprint_id": 9001, "product_type_id": 300, "runs": 5, "status": "delivered", "start_date": "x", "end_date": "y", "facility_id": JITA_STATION, "cost": 1000.0}
job2 = {"job_id": 555002, "activity_id": 1, "blueprint_type_id": 100, "blueprint_id": 9002, "product_type_id": 300, "runs": 2, "status": "active", "start_date": "x", "end_date": "y", "facility_id": JITA_STATION, "cost": 400.0}
ec.store_character_industry_jobs(1001, [job1])
ec.store_character_industry_jobs(1002, [job2])
conn = db.get_connection()
cur = conn.cursor()
cur.execute("SELECT job_id, character_id FROM character_industry_jobs ORDER BY job_id")
rows = cur.fetchall()
conn.close()
assert rows == [(555001, 1001), (555002, 1002)], rows
print(f"OK: both characters' jobs intact -- {rows}")

print("=" * 70)
print("store_character_assets -- two characters, both survive each other's syncs (the worst prior bug: full-table DELETE)")
print("=" * 70)
ec.store_character_assets(1001, [{"item_id": 7001, "type_id": 300, "location_id": JITA_STATION, "location_flag": "Hangar", "location_type": "station", "quantity": 50}])
ec.store_character_assets(1002, [{"item_id": 7002, "type_id": 300, "location_id": JITA_STATION, "location_flag": "Hangar", "location_type": "station", "quantity": 20}])
conn = db.get_connection()
cur = conn.cursor()
cur.execute("SELECT item_id, character_id FROM character_assets ORDER BY item_id")
rows = cur.fetchall()
conn.close()
assert rows == [(7001, 1001), (7002, 1002)], rows
print(f"OK: both characters' assets intact after both synced -- {rows}")

# Now re-sync 1001's assets with a DIFFERENT snapshot (simulating a real
# refresh cycle) -- must still leave 1002 alone.
ec.store_character_assets(1001, [{"item_id": 7003, "type_id": 300, "location_id": JITA_STATION, "location_flag": "Hangar", "location_type": "station", "quantity": 99}])
conn = db.get_connection()
cur = conn.cursor()
cur.execute("SELECT item_id, character_id, quantity FROM character_assets ORDER BY item_id")
rows = cur.fetchall()
conn.close()
assert rows == [(7002, 1002, 20), (7003, 1001, 99)], rows
print(f"OK: re-syncing 1001's assets replaced only 1001's rows, 1002 untouched -- {rows}")

print("=" * 70)
print("store_character_assets -- an item_id that changed owners (moved from one synced character to another) must re-parent, not crash")
print("=" * 70)
# Regression test for the bug the maintainer hit 2026-09-05: item 7002 is currently
# parented to 1002 (from the sync above). If that same item now shows up
# in 1001's own /assets/ listing (sold/contracted/traded to the maintainer's other
# character, or simply re-resolved under a different character), a plain
# `INSERT INTO character_assets` blows up with `UNIQUE constraint failed:
# character_assets.item_id`, since 1001's own DELETE (scoped to
# character_id = 1001) never touches 7002's still-existing row under
# 1002. It must instead upsert -- re-parenting the row to 1001, exactly
# like store_character_blueprints/store_character_industry_jobs already
# do for the identical "item_id is globally unique, not per-character"
# reason (see Schema.sql).
ec.store_character_assets(1001, [
    {"item_id": 7003, "type_id": 300, "location_id": JITA_STATION, "location_flag": "Hangar", "location_type": "station", "quantity": 99},
    {"item_id": 7002, "type_id": 300, "location_id": JITA_STATION, "location_flag": "Hangar", "location_type": "station", "quantity": 20},
])
conn = db.get_connection()
cur = conn.cursor()
cur.execute("SELECT item_id, character_id, quantity FROM character_assets ORDER BY item_id")
rows = cur.fetchall()
conn.close()
assert rows == [(7002, 1001, 20), (7003, 1001, 99)], rows
print(f"OK: item 7002 re-parented from 1002 to 1001 with no crash -- {rows}")

# 1002 re-syncing now (without 7002, since it moved away) must prune its
# own now-stale reference to 7002 without touching 1001's rows -- same
# DELETE-scoped-to-character_id behavior as every other case above.
ec.store_character_assets(1002, [])
conn = db.get_connection()
cur = conn.cursor()
cur.execute("SELECT item_id, character_id, quantity FROM character_assets ORDER BY item_id")
rows = cur.fetchall()
conn.close()
assert rows == [(7002, 1001, 20), (7003, 1001, 99)], rows
print(f"OK: 1002's re-sync (item gone) left no orphaned row and didn't touch 1001 -- {rows}")

print()
print("ALL CASES PASSED")
