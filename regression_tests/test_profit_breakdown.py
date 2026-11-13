"""
Taking a bad profit figure apart -- 2026-11-02.

The maintainer's Overview reported about -1.28 BILLION gross trading profit over
24 hours, with only 20.8M of broker fees against it and market fees at a
perfectly ordinary 7.8% of sales. Gross is before any fee, so the fees
could not be the cause: something had recorded stock as having cost far
more than it sold for.

A single total gives no way to tell a real loss from a costing fault,
and that is the whole reason this mode exists. It has to name the lot.

THE FIXTURE IS THE BUG. One manufactured lot priced at 500,000,000 a
unit for an item that sells for a million -- the shape you get when a
job's TOTAL cost is written as a per-unit figure, or charged against one
unit instead of the runs it produced. If the mode cannot find that, it
cannot do the only job it was written for.
"""
import contextlib
import io
import tempfile
from datetime import datetime, timedelta, timezone

import test_support
test_support.install_stubs()
test_support.block_location_lookups()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA = 60003760
FINE, BROKEN = 4201, 4202

recent = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
conn.execute("INSERT INTO items (type_id, name) VALUES (?, 'Ordinary Widget')", (FINE,))
conn.execute("INSERT INTO items (type_id, name) VALUES (?, 'Miscosted Widget')", (BROKEN,))

_txn = [0]


def trade(type_id, quantity, unit_price, is_buy):
    _txn[0] += 1
    conn.execute(
        "INSERT INTO transactions (transaction_id, date, type_id, quantity, "
        "unit_price, is_buy, location_id) VALUES (?,?,?,?,?,?,?)",
        (_txn[0], recent, type_id, quantity, unit_price, 1 if is_buy else 0, JITA))
    return _txn[0]


def flip(type_id, quantity, buy_price, sell_price):
    buy_id = trade(type_id, quantity, buy_price, True)
    sell_id = trade(type_id, quantity, sell_price, False)
    gross = (sell_price - buy_price) * quantity
    conn.execute(
        "INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, "
        "quantity, gross_profit, fees_total, net_profit, closed_date) "
        "VALUES (?,?,?,?,?,0.0,?,?)",
        (type_id, buy_id, sell_id, quantity, gross, gross, recent))


# A healthy line, so the mode has to pick the bad one out rather than
# just reporting whatever it finds.
flip(FINE, 100, 900_000.0, 1_000_000.0)
# The fault: cost basis five hundred times the sale price.
flip(BROKEN, 3, 500_000_000.0, 1_000_000.0)

# And the lot it came from, which is what actually has to be named.
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, "
             "unit_price, date) VALUES (?, 1, 100, 900000.0, ?)", (FINE, recent))
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, "
             "unit_price, date) VALUES (?, 3, 3, 500000000.0, ?)", (BROKEN, recent))
conn.commit()
conn.close()

import diagnose_blueprint as diag

print("=" * 72)
print("1. It reproduces the page's own figure")
print("=" * 72)

buffer = io.StringIO()
with contextlib.redirect_stdout(buffer):
    diag.profit_breakdown("24h")
output = buffer.getvalue()

# 100 x 100,000 gained, 3 x 499,000,000 lost.
expected_gross = (100 * 100_000) - (3 * 499_000_000)
assert f"{expected_gross:,.0f}" in output.replace("-", "-"), (
    "the breakdown has to total to the same number the Overview shows, or it "
    "is describing something else", expected_gross, output)
print(f"   totals to {expected_gross:,.0f}, matching the page")

print("=" * 72)
print("2. It names the miscosted lot, not just the losing item")
print("=" * 72)

assert "Miscosted Widget" in output, output
assert "500,000,000.00" in output, (
    "the cost PER UNIT is the evidence -- a lot priced five hundred times the "
    "sale price is a costing fault, and the number has to be on screen",
    output[output.find("Most expensive"):][:600])
assert "Most expensive lots" in output, output
print("   the 500,000,000/unit lot is listed by name and price")

print("=" * 72)
print("3. It shows both sides of the worst flips")
print("=" * 72)

assert "bought at" in output and "sold at" in output, output
worst_block = output[output.find("Worst individual flips"):]
assert "Miscosted Widget" in worst_block, worst_block[:500]
flat_output = " ".join(output.split())
assert "costing fault, not a trade" in flat_output, (
    "and it has to SAY which kind of problem this is -- that distinction is "
    "the entire question being asked", output)
print("   the worst flip shows cost basis beside sale price")

print("=" * 72)
print("3b. It says WHERE the cost basis came from")
print("=" * 72)

# The distinction that decides the fix: a negative transaction_id is
# this app's own synthetic "manufactured, not bought" row, so a wrong
# cost there is a costing bug. A positive one is ESI reporting what was
# actually paid, and no amount of recomputing will change it.
mfg = db.get_connection()
mfg.execute("INSERT INTO items (type_id, name) VALUES (4203, 'Built Widget')")
mfg.execute("INSERT INTO items (type_id, name) VALUES (9001, 'Built Widget Blueprint')")
mfg.execute("INSERT INTO characters (character_id, name, is_primary, is_active, "
            "added_at) VALUES (1, 'Builder', 1, 1, 0)")
mfg.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
            "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
            "start_date, end_date, facility_id, cost) "
            "VALUES (5150, 1, 1, 9001, 9002, 4203, 200, 'delivered', ?, ?, ?, 1000.0)",
            (recent, recent, JITA))
mfg.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
            "product_type_id, quantity) VALUES (9001, 1, 4203, 1)")
# The synthetic buy: transaction_id = -job_id, and a unit cost that is
# really the whole batch's.
mfg.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
            "unit_price, is_buy, location_id) VALUES (-5150, ?, 4203, 200, "
            "40000000.0, 1, ?)", (recent, JITA))
sell_id = 900
mfg.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
            "unit_price, is_buy, location_id) VALUES (?, ?, 4203, 1, 200000.0, 0, ?)",
            (sell_id, recent, JITA))
mfg.execute("INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, "
            "quantity, gross_profit, fees_total, net_profit, closed_date) "
            "VALUES (4203, -5150, ?, 1, -39800000.0, 0.0, -39800000.0, ?)",
            (sell_id, recent))
mfg.commit()
mfg.close()

buffer = io.StringIO()
with contextlib.redirect_stdout(buffer):
    diag.profit_breakdown("24h")
output = buffer.getvalue()
flat_output = " ".join(output.split())

assert "MANUFACTURED job 5150" in output, (
    "a negative transaction id means this app priced it, not ESI -- and that "
    "is the difference between a bug to fix and a loss to accept", output)
assert "market buy" in output, (
    "and a real purchase has to be labelled as one, or every bad cost basis "
    "looks like a costing bug", output)
assert "runs=200" in flat_output, output[output.find("The manufactured"):][:600]
assert "units produced=200" in flat_output, (
    "the unit count is what the division should have used -- printing it is "
    "what turns 'this is wrong' into 'here is the factor'",
    output[output.find("The manufactured"):][:600])
assert "200x too high" in flat_output, (
    "and the factor itself, since that is the whole diagnosis",
    output[output.find("The manufactured"):][:800])
print("   names the job, its runs, and the factor the lot is out by")

print("=" * 72)
print("4. A healthy book reads as healthy")
print("=" * 72)

clean = db.get_connection()
clean.execute("DELETE FROM flips WHERE type_id = ?", (BROKEN,))
clean.execute("DELETE FROM lots WHERE type_id = ?", (BROKEN,))
clean.execute("DELETE FROM flips WHERE type_id = 4203")
clean.commit()
clean.close()

buffer = io.StringIO()
with contextlib.redirect_stdout(buffer):
    diag.profit_breakdown("24h")
output = buffer.getvalue()
assert "Worst individual flips" not in output, (
    "with nothing losing money there is no 'worst flips' section to show -- "
    "printing one anyway would invent a problem", output)
assert "Ordinary Widget" in output
print("   no loss, so no worst-flips section is invented")

print()
print("ALL CASES PASSED")
