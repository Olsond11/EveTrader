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

import matching

SAME_DATE = "2026-08-24T12:00:00Z"
TYPE_ID = 34

conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (34, 'Tritanium')")
# Two buy transactions at the EXACT same timestamp, deliberately inserted
# with transaction_id 200 (unit_price 10.0) BEFORE transaction_id 100
# (unit_price 5.0) -- rowid/insertion order is the OPPOSITE of
# transaction_id order, so a tie-break using anything other than
# transaction_id (rowid, insertion order, or an unspecified SQLite plan
# choice) is exercised for real here, not just assumed.
conn.execute(
    "INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
    (200, SAME_DATE, TYPE_ID, 10, 10.0, 1, 60003760),
)
conn.execute(
    "INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
    (100, SAME_DATE, TYPE_ID, 10, 5.0, 1, 60003760),
)
# A sell for only 10 units -- exactly enough to consume ONE of the two
# lots fully, so which lot gets picked is unambiguous from the output.
conn.execute(
    "INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
    (300, "2026-08-24T13:00:00Z", TYPE_ID, 10, 20.0, 0, 60003760),
)
conn.commit()
conn.close()

matching.run_matching()

conn = db.get_connection()
flips = conn.execute(
    "SELECT buy_transaction_id, quantity, gross_profit FROM flips WHERE type_id = ?", (TYPE_ID,)
).fetchall()
conn.close()

assert len(flips) == 1, f"expected exactly 1 flip (one lot fully consumed), got {flips}"
buy_transaction_id, quantity, gross_profit = flips[0]

# transaction_id 100 (unit_price 5.0, the LOWER/earlier-looking id) must be
# the one consumed first under (date, transaction_id) ordering -- NOT
# transaction_id 200, which was inserted into `lots` FIRST (rowid order)
# despite having a numerically higher transaction_id.
assert buy_transaction_id == 100, (
    f"BUG STILL PRESENT (or a different tie-break won): expected the lot from "
    f"transaction_id=100 (unit_price=5.0) to be consumed first under the "
    f"(date, transaction_id) tie-break, but transaction_id={buy_transaction_id} was consumed instead"
)
expected_gross_profit = 10 * (20.0 - 5.0)  # sold at 20, bought at 5.0 (txn 100's lot)
assert gross_profit == expected_gross_profit, (
    f"expected gross_profit={expected_gross_profit} (consuming the 5.0 lot), got {gross_profit} "
    f"(consuming the wrong lot would give {10 * (20.0 - 10.0)} instead)"
)
print(f"OK: with a same-timestamp tie, the lot from the LOWER transaction_id (100, price=5.0) "
      f"was consumed first, exactly as (date, transaction_id) ordering requires -- "
      f"gross_profit={gross_profit} matches")

print("ALL CASES PASSED")
