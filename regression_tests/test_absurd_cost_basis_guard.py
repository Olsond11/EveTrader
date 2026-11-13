"""
A cost basis that is obviously wrong must never be stored -- 2026-11-02.

The maintainer's Overview reported -1,277,679,115 gross over 24 hours. One job did
all of it: ten Stasis Webifier II recorded at 179,104,400.30 a unit
against a recomputed 647,284.30, eight of which then sold at 847,800
each.

The arithmetic in manufactured_lots was never wrong. An INPUT was: on a
first-ever build nothing is held, so every material falls back to the
market, and that fallback takes an order book at face value.

WHY A SKIP AND NOT A CORRECTION. sync_manufactured_lots never re-prices
a job that already has a synthetic transaction, so whatever it writes is
permanent and flows into lots, Holdings, breakeven and realized profit.
A missing cost basis retries next cycle; a wrong one is forever. That
asymmetry is the whole design, and case 2 is where it is pinned.

The yardstick is CCP's own adjusted price, which comes from a disk cache
and no order book -- so it cannot be fooled by whatever fooled the
pricing. And the ratio is deliberately generous: building at a loss is
an ordinary thing to do and has to stay recordable (case 3).
"""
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
BP, PRODUCT, MAT = 3401, 3402, 3403

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, "
             "added_at) VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
for type_id, name in [(BP, "Widget II Blueprint"), (PRODUCT, "Widget II"),
                      (MAT, "Morphite")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
             "product_type_id, quantity) VALUES (?, 1, ?, 1)", (BP, PRODUCT))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
             "material_type_id, quantity) VALUES (?, 1, ?, 10)", (BP, MAT))
conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
             "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
             "start_date, end_date, facility_id, cost) "
             "VALUES (677586723, ?, 1, ?, 7777, ?, 10, 'delivered', "
             "'2026-10-31T00:00:00Z', '2026-11-01T00:00:00Z', ?, 278548.0)",
             (CHAR, BP, PRODUCT, JITA))
conn.commit()
conn.close()

import industry_calculator as ic
import manufactured_lots as ml

# The product is worth about 850k, as a Stasis Webifier II is.
ADJUSTED = {PRODUCT: 850_000.0, MAT: 20_000.0}
ic.get_adjusted_prices = lambda force_refresh=False: dict(ADJUSTED)

_material_unit = [20_000.0]
ic.price_materials = lambda requirements, hub_name, **kw: (
    [{"type_id": MAT, "name": "Morphite", "quantity": r["quantity"],
      "qty_from_market": r["quantity"],
      "market_unit_cost": _material_unit[0],
      "line_cost": r["quantity"] * _material_unit[0]} for r in requirements],
    sum(r["quantity"] * _material_unit[0] for r in requirements),
)
ic.get_material_requirements = lambda bp, runs, me: [
    {"type_id": MAT, "quantity": 10 * runs}]


def synthetic_rows():
    conn = db.get_connection()
    rows = conn.execute(
        "SELECT transaction_id, unit_price, quantity FROM transactions "
        "WHERE transaction_id < 0").fetchall()
    conn.close()
    return rows


print("=" * 72)
print("1. A sane build is recorded as normal")
print("=" * 72)

_material_unit[0] = 20_000.0          # 100 Morphite -> 2,000,000
result = ml.sync_manufactured_lots("Jita")
rows = synthetic_rows()
assert result["created"] == 1, result
assert len(rows) == 1, rows
# (10 x 10 x 20,000 + 278,548) / 10 units
expected = (100 * 20_000.0 + 278_548.0) / 10
assert abs(rows[0][1] - expected) < 0.01, (rows[0], expected)
assert result["skipped_absurd_cost"] == 0, result
print(f"   stored {rows[0][1]:,.2f}/unit against an adjusted "
      f"{ADJUSTED[PRODUCT]:,.0f} -- recorded")

print("=" * 72)
print("2. The real case is refused, and refused REVERSIBLY")
print("=" * 72)

wipe = db.get_connection()
wipe.execute("DELETE FROM transactions WHERE transaction_id < 0")
wipe.commit()
wipe.close()

# What actually happened: a material taken from a broken order book.
_material_unit[0] = 1_790_765_455.0 / 100
result = ml.sync_manufactured_lots("Jita")
assert result["created"] == 0, result
assert result["skipped_absurd_cost"] == 1, result
assert synthetic_rows() == [], (
    "nothing may be written -- this function never re-prices a job that "
    "already has a synthetic transaction, so a row stored here is permanent",
    synthetic_rows())
print(f"   {1_790_765_455.0 / 10:,.0f}/unit against an adjusted "
      f"{ADJUSTED[PRODUCT]:,.0f} -- refused")

# And it must come back once the inputs are sane, or the fix is a
# different kind of data loss.
_material_unit[0] = 20_000.0
result = ml.sync_manufactured_lots("Jita")
assert result["created"] == 1, (
    "a skipped job has to be retried on a later sync -- a missing cost basis "
    "is only better than a wrong one if it eventually arrives", result)
assert abs(synthetic_rows()[0][1] - expected) < 0.01, synthetic_rows()
print("   ...and recorded correctly on the next sync, once prices were sane")

print("=" * 72)
print("3. Building at a loss stays recordable")
print("=" * 72)

wipe = db.get_connection()
wipe.execute("DELETE FROM transactions WHERE transaction_id < 0")
wipe.commit()
wipe.close()

# Ten times the item's value: a genuinely terrible build, and a real
# thing to do. If the gate catches this it is too tight to be useful.
_material_unit[0] = (ADJUSTED[PRODUCT] * 10 * 10) / 100
result = ml.sync_manufactured_lots("Jita")
assert result["created"] == 1, (
    "a build costing ten times what the item sells for is an expensive "
    "mistake, not a mispricing, and the app has to be able to tell you so",
    result)
print(f"   a 10x-cost build is still recorded (the gate sits at "
      f"{ml.MAX_COST_TO_ADJUSTED_RATIO}x)")

print("=" * 72)
print("4. No yardstick means no verdict")
print("=" * 72)

wipe = db.get_connection()
wipe.execute("DELETE FROM transactions WHERE transaction_id < 0")
wipe.commit()
wipe.close()

ic.get_adjusted_prices = lambda force_refresh=False: {}
_material_unit[0] = 1_790_765_455.0 / 100
result = ml.sync_manufactured_lots("Jita")
assert result["created"] == 1, (
    "with no adjusted price there is nothing to compare against, and "
    "refusing on a guess would silently stop recording cost basis for any "
    "item CCP has no reference price for", result)
print("   with no adjusted price the job is recorded, not silently dropped")

print("=" * 72)
print("5. The repair finds the row by the FAULT, not by a date")
print("=" * 72)

ic.get_adjusted_prices = lambda force_refresh=False: dict(ADJUSTED)
import repair_absurd_cost_basis as repair

conn = db.get_connection()
cur = conn.cursor()
affected = repair.find_affected(cur, ADJUSTED)
conn.close()
assert len(affected) == 1, affected
assert affected[0][0] == -677586723, affected
assert affected[0][7] > 200, ("out by ~210x", affected)
print(f"   job {-affected[0][0]} picked out, {affected[0][7]:,.0f}x its "
      f"adjusted price")

# Selecting on the fault rather than a date is what makes a second run
# harmless -- the 2026-10-03 repair needed a marker to avoid deleting
# the corrected rows it had just caused to be created.
conn = db.get_connection()
conn.execute("DELETE FROM transactions WHERE transaction_id = -677586723")
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
             "unit_price, is_buy, location_id) VALUES (-677586723, "
             "'2026-11-01T00:00:00Z', ?, 10, ?, 1, ?)", (PRODUCT, expected, JITA))
conn.commit()
cur = conn.cursor()
assert repair.find_affected(cur, ADJUSTED) == [], (
    "once a row is correct it must stop matching, or a second run deletes "
    "the fix -- which is exactly why the 2026-10-03 repair needed a marker")
conn.close()
print("   and the corrected row no longer matches, so re-running is harmless")

print("=" * 72)
print("6. The repair actually APPLIES, dependent rows and all")
print("=" * 72)

# The maintainer, 2026-11-02, running --apply on real data:
#   sqlite3.IntegrityError: FOREIGN KEY constraint failed
# lots, flips and unmatched_sales all reference transactions, and
# get_connection() enforces that, so the transaction cannot be deleted
# while anything points at it. The 2026-10-03 repair already handled
# this; I had read its approach and not its delete sequence. Case 5
# below only ever called find_affected, which is why nothing caught it.
#
# So this exercises the REAL apply path against a row that has exactly
# the dependents his did.
wipe = db.get_connection()
wipe.execute("DELETE FROM transactions WHERE transaction_id < 0")
wipe.commit()
wipe.close()

_material_unit[0] = 1_790_765_455.0 / 100
ic.get_adjusted_prices = lambda force_refresh=False: {}      # gate off, so it stores
ml.sync_manufactured_lots("Jita")
ic.get_adjusted_prices = lambda force_refresh=False: dict(ADJUSTED)

# A sale matched against it, so there is a lot AND a flip pointing at
# the synthetic buy -- the shape that broke on his machine.
dep = db.get_connection()
dep.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
            "unit_price, is_buy, location_id) VALUES (9100, "
            "'2026-11-01T06:00:00Z', ?, 1, 847800.0, 0, ?)", (PRODUCT, JITA))
dep.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, "
            "unit_price, date) VALUES (?, -677586723, 9, 179104400.30, "
            "'2026-11-01T01:23:21Z')", (PRODUCT,))
dep.execute("INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, "
            "quantity, gross_profit, fees_total, net_profit, closed_date) "
            "VALUES (?, -677586723, 9100, 1, -178256600.0, 0.0, -178256600.0, "
            "'2026-11-01T06:00:00Z')", (PRODUCT,))
dep.commit()
dep.close()

# run_matching runs for real against this scratch database -- the repair
# binds the name at import, so stubbing matching.run_matching would not
# take anyway, and letting it run is the stronger test: the rebuild is
# half of what makes the repair correct.
exit_code = repair.main(apply_changes=True)
assert exit_code == 0, exit_code

check = db.get_connection()
assert check.execute("SELECT COUNT(*) FROM transactions WHERE transaction_id = "
                     "-677586723").fetchone()[0] == 0, (
    "the synthetic row has to be gone -- this is the whole repair")
assert check.execute("SELECT COUNT(*) FROM lots WHERE transaction_id = "
                     "-677586723").fetchone()[0] == 0, (
    "and the lot built on it, or the FOREIGN KEY refuses the delete")
assert check.execute("SELECT COUNT(*) FROM flips WHERE buy_transaction_id = "
                     "-677586723").fetchone()[0] == 0, (
    "and the flip built on that lot")
# The real sale transaction is NOT derived data and must survive.
assert check.execute("SELECT COUNT(*) FROM transactions WHERE transaction_id = "
                     "9100").fetchone()[0] == 1, (
    "the sale itself is a record of something that happened -- only the "
    "synthetic cost-basis row and the derived rows come out")
check.close()
print("   synthetic row, its lot and its flip removed; the real sale kept")

# And running it again finds nothing, because the fault is gone.
conn = db.get_connection()
cur = conn.cursor()
assert repair.find_affected(cur, ADJUSTED) == [], "a second run must be a no-op"
conn.close()
print("   a second run has nothing to do")

print()
print("ALL CASES PASSED")
