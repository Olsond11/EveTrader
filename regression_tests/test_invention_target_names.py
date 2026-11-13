"""
the maintainer, 2026-09-10: "Under potential inventions, it doesn't look like install
cost overrides are working" turned out to be two separate things once
actually traced through -- the override math itself was correct (a passing
existing test, test_invention_install_override.py, already proved that),
but the row's "Invents into" column was showing the raw fallback
"type_id 1320" instead of a real name, because this app only ever caches an
item's name (the local `items` table) when it's something a character
actually owns or trades -- a T2 blueprint nobody's invented yet was never
in that set, so ESI's /universe/names/ was simply never asked about it.

This test covers industry_calculator.invention_target_type_ids -- the new
helper that answers "which type_ids does this set of owned blueprints
invent INTO," so character_data.py's blueprint sync can fold those into
the SAME fetch_item_names batch it already does for the blueprints
themselves. See that function's own docstring and character_data.py's
blueprint sync block for the full wiring.
"""
import tempfile

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import industry_calculator as ic

conn = db.get_connection()
# 100 invents into 200 (a real invention recipe, no name cached for 200 --
# the exact "type_id NNNN" bug scenario).
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, ?, 200, 10, 0.34)", (ic.INVENTION_ACTIVITY_ID,))
# 300 has a MANUFACTURING product (400) but no invention recipe at all --
# must NOT show up as an invention target.
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (300, ?, 400, 1, NULL)", (ic.MANUFACTURING_ACTIVITY_ID,))
# 500 invents into 600 -- a second, distinct blueprint/target pair, to
# confirm batching multiple owned type_ids in one call works.
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (500, ?, 600, 10, 0.40)", (ic.INVENTION_ACTIVITY_ID,))
conn.commit()
conn.close()

print("=" * 70)
print("invention_target_type_ids -- empty input")
print("=" * 70)
assert ic.invention_target_type_ids(set()) == set()
assert ic.invention_target_type_ids([]) == set()
print("OK: empty input returns an empty set with no query")

print("=" * 70)
print("invention_target_type_ids -- single owned blueprint with a real invention recipe")
print("=" * 70)
result = ic.invention_target_type_ids({100})
assert result == {200}, result
print("OK:", result)

print("=" * 70)
print("invention_target_type_ids -- owned blueprint with NO invention recipe")
print("=" * 70)
result = ic.invention_target_type_ids({300})
assert result == set(), result
print("OK: a manufacturing-only blueprint contributes no invention target")

print("=" * 70)
print("invention_target_type_ids -- batched across multiple owned blueprints")
print("=" * 70)
result = ic.invention_target_type_ids({100, 300, 500, 999999})
assert result == {200, 600}, result
print("OK:", result, "-- includes both real targets, ignores the non-inventing and unknown blueprint_type_ids")

print()
print("ALL CASES PASSED")
