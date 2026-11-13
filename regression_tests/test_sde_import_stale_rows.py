import sys
import types
import tempfile

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import sde_import

# Seed a STALE row that a real import would no longer produce -- simulates
# a blueprint (type_id 999) whose recipe existed in an older SDE import but
# was removed from the game (or from EVE Ref's data) since. Also seed a
# row for blueprint 100 that will legitimately survive the re-import
# (still present in the "fresh" fetch below), to confirm surviving rows
# aren't collaterally wiped.
conn = db.get_connection()
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (999, 1, 34, 100)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 34, 999)")  # will be overwritten by fresh import below
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (999, 1, 200, 1, NULL)")
conn.execute("INSERT INTO sde_activity_skills (blueprint_type_id, activity_id, skill_type_id, level) VALUES (999, 1, 3380, 5)")
conn.commit()
conn.close()

def count_rows(table, blueprint_type_id):
    conn = db.get_connection()
    row = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE blueprint_type_id = ?", (blueprint_type_id,)).fetchone()
    conn.close()
    return row[0]

assert count_rows("sde_blueprint_materials", 999) == 1
assert count_rows("sde_blueprint_products", 999) == 1
assert count_rows("sde_activity_skills", 999) == 1
print("Sanity check OK: stale rows for blueprint 999 are seeded before import")

# Fresh "EVE Ref" data for this run: blueprint 100 only, with a DIFFERENT
# material quantity (10, not the seeded 999) -- confirms INSERT OR REPLACE
# still correctly updates a surviving row. Blueprint 999 is absent
# entirely, simulating its recipe having been removed from the game.
FRESH_BLUEPRINTS = [
    (100, {
        "activities": {
            "manufacturing": {
                "materials": {"34": {"type_id": 34, "quantity": 10}},
                "products": {"200": {"type_id": 200, "quantity": 1}},
            }
        }
    }),
]

async def fake_fetch_all_blueprints(on_progress=None):
    if on_progress:
        on_progress(1, 1)
    return FRESH_BLUEPRINTS

sde_import._fetch_all_blueprints = fake_fetch_all_blueprints
sde_import._backfill_item_names = lambda type_ids: None  # skip ESI name backfill entirely for this test

sde_import.import_sde()

# --- The stale blueprint-999 rows must be GONE from all three tables. ---
assert count_rows("sde_blueprint_materials", 999) == 0, "BUG STILL PRESENT: stale material row for removed blueprint 999 survived re-import"
assert count_rows("sde_blueprint_products", 999) == 0, "BUG STILL PRESENT: stale product row for removed blueprint 999 survived re-import"
assert count_rows("sde_activity_skills", 999) == 0, "BUG STILL PRESENT: stale skill row for removed blueprint 999 survived re-import"
print("OK: stale rows for a blueprint no longer in the fresh data are correctly deleted")

# --- Blueprint 100's row must reflect the FRESH data (quantity=10), not
# the old seeded value (999) -- confirms the delete+reinsert didn't just
# nuke everything, and surviving/updated rows are correct. ---
conn = db.get_connection()
row = conn.execute(
    "SELECT quantity FROM sde_blueprint_materials WHERE blueprint_type_id = 100 AND material_type_id = 34"
).fetchone()
conn.close()
assert row is not None, "expected blueprint 100's material row to survive the re-import"
assert row[0] == 10, f"expected fresh quantity=10, got {row[0]} (stale value never got overwritten, or row was lost)"
print(f"OK: blueprint 100's material row reflects the fresh import (quantity={row[0]}, not the stale 999)")

print("ALL CASES PASSED")
