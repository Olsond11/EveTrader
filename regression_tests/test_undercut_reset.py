import sys
import types
import tempfile

# --- stub external deps not installed in this sandbox ---

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import undercut_check

# Seed one sell order at location 60003760, region 10000002.
conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (34, 'Tritanium')")
conn.execute("""
    INSERT INTO character_orders
    (order_id, type_id, is_buy_order, price, volume_remain, issued, location_id, region_id, last_alerted_price)
    VALUES (1, 34, 0, 100.0, 500, '2026-01-01T00:00:00Z', 60003760, 10000002, NULL)
""")
conn.commit()
conn.close()

# Control what get_order_book_for_check() returns, so this test exercises
# find_undercuts()'s own logic without hitting ESI or the shared hub cache.
_current_book = []
def fake_get_order_book_for_check(region_id, type_id):
    return _current_book
undercut_check.get_order_book_for_check = fake_get_order_book_for_check


def set_competing_sell_price(price):
    global _current_book
    _current_book = [{"order_id": 999, "location_id": 60003760, "is_buy_order": False, "price": price}]


def get_last_alerted_price():
    conn = db.get_connection()
    row = conn.execute("SELECT last_alerted_price FROM character_orders WHERE order_id = 1").fetchone()
    conn.close()
    return row[0]


# Step 1: competitor undercuts at 90.0 (below my 100.0 sell) -- should alert.
set_competing_sell_price(90.0)
undercuts = undercut_check.find_undercuts()
assert len(undercuts) == 1, f"expected 1 undercut, got {undercuts}"
assert get_last_alerted_price() == 90.0, f"expected last_alerted_price=90.0, got {get_last_alerted_price()}"
print("Step 1 OK: undercut detected and last_alerted_price recorded")

# Step 2: same undercut price again, no change -- should NOT re-alert
# (this was already correct before the fix).
undercuts = undercut_check.find_undercuts()
assert len(undercuts) == 0, f"expected no repeat alert for unchanged undercut, got {undercuts}"
print("Step 2 OK: unchanged undercut does not re-alert")

# Step 3: competitor's order disappears (I'm no longer undercut) -- this
# should RESET last_alerted_price back to NULL (the bug: previously it
# stayed at 90.0 forever).
set_competing_sell_price(None)
_current_book = []  # no competing orders at all
undercuts = undercut_check.find_undercuts()
assert len(undercuts) == 0, f"expected no undercut once competitor is gone, got {undercuts}"
assert get_last_alerted_price() is None, f"expected last_alerted_price reset to NULL, got {get_last_alerted_price()}"
print("Step 3 OK: last_alerted_price reset to NULL once no longer undercut")

# Step 4: competitor comes BACK at the exact same price as before (90.0).
# With the bug, this would be silently suppressed since last_alerted_price
# was never reset. With the fix, this must alert again.
set_competing_sell_price(90.0)
undercuts = undercut_check.find_undercuts()
assert len(undercuts) == 1, f"expected a FRESH alert for the same price after reset, got {undercuts}"
assert get_last_alerted_price() == 90.0
print("Step 4 OK: re-undercut at the same price after a reset alerts again")

print("ALL CASES PASSED")
