"""
Which material made the job cost that much -- 2026-11-02.

The maintainer sold eight Stasis Webifier II against a cost basis of 179,104,400.30
each, on what he says was the first batch he ever built. A stored lot
keeps only the final per-unit figure, so the only way to see what went
into it is to price the job again, line by line.

TWO FAULTS LOOK IDENTICAL IN THE TOTAL and need opposite fixes:

  * a whole-batch cost stored as a per-unit one -- the stored figure is
    almost exactly `units` times the real one;
  * one material priced absurdly -- the stored figure is some other
    multiple, and one line carries nearly all of it.

Case 3 is the one that earns this tool: it has to tell those apart
rather than just saying "too high".

It also must not reimplement the costing. It calls manufactured_lots'
own units-per-run and ME helpers and industry_calculator.price_materials
with the same arguments the real sync uses -- a recomputation that
agreed with the code only on the day it was written would be worse than
no diagnostic at all.
"""
import contextlib
import io
import tempfile
import time

import test_support
test_support.install_stubs()
test_support.block_location_lookups()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA, CHAR = 60003760, 1001
BP, PRODUCT, CHEAP_MAT, PRICEY_MAT = 3301, 3302, 3303, 3304

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, "
             "added_at) VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
for type_id, name in [(BP, "Widget II Blueprint"), (PRODUCT, "Widget II"),
                      (CHEAP_MAT, "Tritanium"), (PRICEY_MAT, "Morphite")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
             "product_type_id, quantity) VALUES (?, 1, ?, 1)", (BP, PRODUCT))
for mat, qty in ((CHEAP_MAT, 100), (PRICEY_MAT, 2)):
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
                 "material_type_id, quantity) VALUES (?, 1, ?, ?)", (BP, mat, qty))
# Ten runs, one unit each -- the maintainer's batch size.
conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
             "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
             "start_date, end_date, facility_id, cost) "
             "VALUES (4400, ?, 1, ?, 7777, ?, 10, 'delivered', "
             "'2026-10-01T00:00:00Z', '2026-10-02T00:00:00Z', ?, 50000.0)",
             (CHAR, BP, PRODUCT, JITA))
conn.commit()
conn.close()

import industry_calculator as ic
import diagnose_blueprint as diag

# Fixed prices so every figure below is checkable by hand: Tritanium at
# 10, Morphite at 5,000.
# Returned CHEAPEST-FIRST on purpose. If the breakdown does not sort,
# the costly line hides at the bottom -- and a diagnostic whose answer is
# below the fold is one you have to already suspect to use.
ic.price_materials = lambda requirements, hub_name, **kw: (
    [{"type_id": r["type_id"], "name": {3303: "Tritanium", 3304: "Morphite"}[r["type_id"]],
      "quantity": r["quantity"], "qty_from_cost_basis": 0,
      "qty_from_market": r["quantity"],
      "market_unit_cost": {3303: 10.0, 3304: 5000.0}[r["type_id"]],
      "line_cost": r["quantity"] * {3303: 10.0, 3304: 5000.0}[r["type_id"]]}
     for r in sorted(requirements,
                     key=lambda r: r["quantity"] * {3303: 10.0, 3304: 5000.0}[r["type_id"]])],
    sum(r["quantity"] * {3303: 10.0, 3304: 5000.0}[r["type_id"]] for r in requirements),
)
db.get_build_plan_price_hub = lambda: "Jita"


def run(job_id=4400):
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        diag.job_cost_breakdown(job_id)
    return buffer.getvalue()


print("=" * 72)
print("1. It prices the job through the real path, line by line")
print("=" * 72)

output = run()
flat = " ".join(output.split())
# 10 runs: 1,000 Tritanium at 10 = 10,000; 20 Morphite at 5,000 = 100,000.
# Plus 50,000 install, over 10 units -> 16,000 per unit.
assert "Morphite" in output and "Tritanium" in output, output
assert "100,000.00" in output, ("the dominant line has to be visible", output)
assert "16,000.00" in output, ("(110,000 + 50,000) / 10 units", output)
print("   materials 110,000 + install 50,000 over 10 units -> 16,000/unit")

# Biggest line first, so the culprit is at the top rather than hunted for.
assert output.index("Morphite") < output.index("Tritanium"), (
    "the costliest material has to lead -- that is the whole reading order",
    output)
print("   and the costliest material is listed first")

print("=" * 72)
print("2. A whole-batch cost stored per-unit is named as exactly that")
print("=" * 72)

bad = db.get_connection()
# 160,000 -- the whole batch -- written as the per-unit figure. Ten times
# the real 16,000, matching the ten units made.
bad.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
            "unit_price, is_buy, location_id) VALUES (-4400, "
            "'2026-10-02T00:00:00Z', ?, 10, 160000.0, 1, ?)", (PRODUCT, JITA))
bad.commit()
bad.close()

output = run()
flat = " ".join(output.split())
assert "10.0x the recomputed" in flat, flat[flat.find("Stored"):][:300]
assert "WHOLE-BATCH cost" in flat, (
    "a ratio equal to the unit count is the signature of a missing division, "
    "and saying so is the difference between a diagnosis and a complaint",
    flat[flat.find("Stored"):][:400])
print("   10x on a 10-unit job -> reported as a missing division")

print("=" * 72)
print("3. A mispriced material is NOT mistaken for a missing division")
print("=" * 72)

other = db.get_connection()
other.execute("UPDATE transactions SET unit_price = 900000.0 "
              "WHERE transaction_id = -4400")
other.commit()
other.close()

output = run()
flat = " ".join(output.split())
assert "56.2x the recomputed" in flat, flat[flat.find("Stored"):][:300]
assert "WHOLE-BATCH" not in flat, (
    "56x on a 10-unit job is not a missing division, and calling it one "
    "would send the fix to the wrong place", flat[flat.find("Stored"):][:400])
assert "one mispriced material" in flat, flat[flat.find("Stored"):][:400]
print("   56x on a 10-unit job -> pointed at the material list instead")

print("=" * 72)
print("4. A job that no longer exists says so rather than guessing")
print("=" * 72)

output = run(job_id=999999)
assert "No industry job 999999 is stored" in output, output
assert "outlives the job" in output, (
    "an old lot whose job has been pruned is the expected case here, not an "
    "error -- the maintainer's bad lot predates the window it surfaced in", output)
print("   a missing job is reported as the ordinary case it is")

print()
print("ALL CASES PASSED")
