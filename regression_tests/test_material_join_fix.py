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

import industry_calculator as ic

conn = db.get_connection()
# type_id 300 has a real 'items' row (name synced); type_id 301 does NOT --
# simulates a material this character has never bought/held/sold, so
# store_items() was never called for it, even though it's a genuine SDE
# material requirement.
conn.execute("INSERT INTO items (type_id, name) VALUES (300, 'Tritanium')")
conn.execute("""
    INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity)
    VALUES (100, ?, 300, 10)
""", (ic.MANUFACTURING_ACTIVITY_ID,))
conn.execute("""
    INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity)
    VALUES (100, ?, 301, 5)
""", (ic.MANUFACTURING_ACTIVITY_ID,))
conn.execute("""
    INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity)
    VALUES (100, ?, 300, 2)
""", (ic.INVENTION_ACTIVITY_ID,))
conn.execute("""
    INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity)
    VALUES (100, ?, 301, 1)
""", (ic.INVENTION_ACTIVITY_ID,))
conn.commit()
conn.close()

# --- get_material_requirements ---
reqs = ic.get_material_requirements(100, runs=1, material_efficiency=0)
type_ids = {r["type_id"] for r in reqs}
assert 300 in type_ids, "material with a synced name should be present (sanity)"
assert 301 in type_ids, f"BUG STILL PRESENT: material 301 (no items row) was silently dropped -- got {type_ids}"
r301 = next(r for r in reqs if r["type_id"] == 301)
assert r301["name"] == "type_id 301", f"expected fallback name 'type_id 301', got {r301['name']!r}"
assert r301["quantity"] == 5
print(f"OK: get_material_requirements includes the unsynced material (301) with fallback name {r301['name']!r}")

# --- get_invention_materials ---
inv_materials = ic.get_invention_materials(100, attempts=3)
inv_type_ids = {m["type_id"] for m in inv_materials}
assert 300 in inv_type_ids
assert 301 in inv_type_ids, f"BUG STILL PRESENT: invention material 301 (no items row) was silently dropped -- got {inv_type_ids}"
m301 = next(m for m in inv_materials if m["type_id"] == 301)
assert m301["name"] == "type_id 301"
assert m301["quantity"] == 3  # base_quantity=1 * attempts=3
print(f"OK: get_invention_materials includes the unsynced material (301) with fallback name {m301['name']!r}")

# --- price_materials must still correctly cost the now-included material
# (falls back to market_unavailable since there's no market data at all in
# this scratch DB -- confirms it flows through cleanly rather than
# crashing on the fallback name). ---
report_stub = sys.modules.get("report")
ic.report._get_reconciled_holdings_by_type = lambda *a, **k: ({}, None)
ic.market_browser.get_item_order_book = lambda type_id, hub_name: {"best_sell": None}
line_items, total_cost = ic.price_materials(reqs, "Jita")
priced_type_ids = {li["type_id"] for li in line_items}
assert 301 in priced_type_ids, "price_materials should still receive and process the previously-dropped material"
li301 = next(li for li in line_items if li["type_id"] == 301)
assert li301["market_unavailable"] is True
print("OK: price_materials processes the now-included material and correctly flags it market_unavailable (no crash)")

print("ALL CASES PASSED")
