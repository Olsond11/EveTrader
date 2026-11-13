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

# Find a real decryptor key from the app's own DECRYPTORS table.
decryptor_key = next(iter(ic.DECRYPTORS.keys()))
print(f"Using decryptor_key={decryptor_key!r} -> {ic.DECRYPTORS[decryptor_key]['name']}")

conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (100, 'No-Recipe Blueprint')")
conn.execute("INSERT INTO items (type_id, name) VALUES (101, 'Real-Recipe Blueprint')")
conn.execute("INSERT INTO items (type_id, name) VALUES (300, 'Datacore - Test')")
conn.execute("INSERT INTO stations (location_id, name, system_id) VALUES (60003760, 'Jita IV - Moon 4', 30000142)")
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))
# Blueprint 100 has NO sde_blueprint_materials/products rows for invention
# at all -- simulates "recipe not imported".
conn.execute("""
    INSERT INTO character_blueprints
    (item_id, character_id, type_id, location_id, quantity, runs, material_efficiency, time_efficiency)
    VALUES (1, 1001, 100, 60003760, -2, 1, 0, 0)
""")
# Blueprint 101 DOES have a real invention recipe.
conn.execute("""
    INSERT INTO character_blueprints
    (item_id, character_id, type_id, location_id, quantity, runs, material_efficiency, time_efficiency)
    VALUES (2, 1001, 101, 60003760, -2, 1, 0, 0)
""")
conn.execute("""
    INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity)
    VALUES (101, ?, 300, 1)
""", (ic.INVENTION_ACTIVITY_ID,))
conn.commit()
conn.close()

# --- Bug scenario: no-recipe blueprint (item_id=1) + decryptor selected.
# Before the fix, get_invention_materials() would return a non-empty list
# (just the decryptor line) even though `rows` was empty, so
# get_invention_job's `if not materials: return None` guard never fired.
result_no_recipe = ic.get_invention_job(1, attempts=5, hub_name="Jita", decryptor_key=decryptor_key)
assert result_no_recipe is None, f"expected None for a blueprint with no invention recipe, got {result_no_recipe!r}"
print("OK: get_invention_job returns None for a no-recipe blueprint even WITH a decryptor selected")

# Sanity: same no-recipe blueprint with NO decryptor was already correctly
# returning None before this fix -- confirm that's still true.
result_no_recipe_no_decryptor = ic.get_invention_job(1, attempts=5, hub_name="Jita", decryptor_key=None)
assert result_no_recipe_no_decryptor is None
print("OK: get_invention_job still returns None for a no-recipe blueprint with no decryptor")

# --- Control: real-recipe blueprint (item_id=2) + decryptor selected must
# still work normally (the decryptor line must still be included when
# there IS a real recipe -- this fix must not break the normal case).
ic.price_materials = lambda requirements, hub_name, hub_caches=None, character_id=None: (
    [{"type_id": r["type_id"], "name": "x", "line_cost": 10.0} for r in requirements],
    sum(10.0 for r in requirements),
)
ic._get_blueprint_system_id = lambda location_id: 30000142
ic.check_activity_skills = lambda *a, **k: {"has_all_skills": True, "skills": []}
ic.esi_client.fetch_industry_cost_indices = lambda: []
ic.HUB_SYSTEM_IDS = {"Jita": 30000142}

materials_with_recipe = ic.get_invention_materials(101, 5, decryptor_key=decryptor_key)
type_ids = {m["type_id"] for m in materials_with_recipe}
assert 300 in type_ids, "real material should be present"
assert ic.DECRYPTORS[decryptor_key]["type_id"] in type_ids, "decryptor line should still be included when a real recipe exists"
print(f"OK: get_invention_materials still includes the decryptor line for a real-recipe blueprint ({len(materials_with_recipe)} lines)")

result_with_recipe = ic.get_invention_job(2, attempts=5, hub_name="Jita", decryptor_key=decryptor_key)
assert result_with_recipe is not None, "real-recipe blueprint + decryptor should NOT return None"
assert result_with_recipe["decryptor_key"] == decryptor_key
print("OK: get_invention_job still returns a real result for a real-recipe blueprint + decryptor")

print("ALL CASES PASSED")
