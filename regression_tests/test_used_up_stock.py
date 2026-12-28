"""
Stock that was used is not still for sale -- 2026-12-22.

The maintainer bought rigs in September and fitted them, bought more in December
and sold those at a profit. The Overview matched the December sale to
the dearer September purchase and showed a loss. Asked whether the app
should stop doing that: "Make the changes".

What has to stay true while fixing it: no sale loses its purchase, a
sale's profit does not move when something is used up LATER, and a gap
in the data is not mistaken for an empty hangar.
"""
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

import matching
import used_up_stock

JITA, CHAR = 60003760, 1001
RIG, BUSY, STEADY, LOOT, OTHER = 201, 202, 203, 204, 205
now = datetime.now(timezone.utc)
ids = iter(range(1, 100000))


def at(**ago):
    return (now - timedelta(**ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


def run(sql, args=()):
    conn = db.get_connection()
    out = conn.execute(sql, args).fetchall()
    conn.commit()
    conn.close()
    return out


def trade(type_id, when, qty, price, is_buy):
    n = next(ids)
    run("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, "
        "is_buy, location_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (n, when, type_id, qty, price, is_buy, JITA))
    return n


def on_hand(type_id, qty, flag="Hangar"):
    run("DELETE FROM character_assets WHERE type_id = ? AND location_flag = ?", (type_id, flag))
    if qty:
        run("INSERT INTO character_assets (item_id, character_id, type_id, location_id, "
            "location_flag, location_type, quantity) VALUES (?, ?, ?, ?, ?, 'station', ?)",
            (next(ids), CHAR, type_id, JITA, flag, qty))


def costs(type_id):
    """[(units, what they were bought for)] matched to each sale, in order."""
    return run("SELECT f.quantity, b.unit_price FROM flips f "
               "JOIN transactions b ON b.transaction_id = f.buy_transaction_id "
               "JOIN transactions s ON s.transaction_id = f.sell_transaction_id "
               "WHERE f.type_id = ? ORDER BY s.date, f.flip_id", (type_id,))


def left(type_id):
    return run("SELECT COALESCE(SUM(quantity_remaining), 0) FROM lots WHERE type_id = ?",
               (type_id,))[0][0]


def unmatched():
    return run("SELECT COALESCE(SUM(quantity), 0) FROM unmatched_sales")[0][0]


run("INSERT INTO stations (location_id, name, system_id, is_structure) "
    "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
run("INSERT INTO characters (character_id, name, is_primary, added_at) "
    "VALUES (?, 'Test Pilot', 1, 0)", (CHAR,))
for type_id, name in ((RIG, "Rig"), (BUSY, "Busy"), (STEADY, "Steady"),
                      (LOOT, "Loot"), (OTHER, "Other")):
    run("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))

print("=" * 72)
print("1. No assets synced yet: nothing is written off")
print("=" * 72)
trade(RIG, at(days=100), 9, 3200.0, 1)
trade(RIG, at(days=3), 5, 2300.0, 1)
trade(RIG, at(days=1), 5, 2700.0, 0)
matching.run_matching()
assert costs(RIG) == [(5, 3200.0)] and left(RIG) == 9, (costs(RIG), left(RIG))
assert not run("SELECT 1 FROM used_up_stock")
print("   an empty asset table means nobody looked, not that you own nothing")

print("=" * 72)
print("2. The reported row: fitted rigs are gone")
print("=" * 72)
on_hand(OTHER, 1)                 # assets have now been synced
on_hand(RIG, 3, flag="RigSlot0")  # three of the old nine, fitted

# BUSY: buys 100, sells 10, sells the other 90, buys 200 and uses them.
# 200 are missing, but none can have gone before the second sale: every
# unit there was sold. Writing any off early would orphan that sale.
trade(BUSY, at(days=50), 100, 10.0, 1)
trade(BUSY, at(days=40), 10, 20.0, 0)
trade(BUSY, at(days=30), 90, 20.0, 0)
trade(BUSY, at(days=20), 200, 12.0, 1)

# STEADY: everything it should have is still there.
trade(STEADY, at(days=50), 10, 100.0, 1)
trade(STEADY, at(days=40), 10, 150.0, 1)
trade(STEADY, at(days=30), 5, 200.0, 0)
on_hand(STEADY, 15)
matching.run_matching()

assert costs(RIG) == [(5, 2300.0)], (
    "the sale must be matched to the rigs that could still be sold", costs(RIG))
assert left(RIG) == 0, ("fitted rigs cannot be taken out and sold", left(RIG))
print("   5 sold at 2,700 now cost 2,300 each, not 3,200")

print("=" * 72)
print("3. No sale is left without a purchase")
print("=" * 72)
assert costs(BUSY) == [(10, 10.0), (90, 10.0)] and unmatched() == 0, (
    costs(BUSY), unmatched())
assert left(BUSY) == 0, left(BUSY)
assert costs(STEADY) == [(5, 100.0)] and left(STEADY) == 15, (costs(STEADY), left(STEADY))
print("   and an item with nothing missing is untouched")

print("=" * 72)
print("4. Using something up later does not change an earlier sale")
print("=" * 72)
on_hand(STEADY, 7)   # 8 more used, after the sale above
matching.run_matching()
assert costs(STEADY) == [(5, 100.0)], (
    "profit already realised has moved", costs(STEADY))
assert left(STEADY) == 7, left(STEADY)
# The five left at 100 and three of the ten at 150 went, so the next sale
# comes out of the 150s.
trade(STEADY, (now + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ"), 2, 200.0, 0)
on_hand(STEADY, 5)
matching.run_matching()
assert costs(STEADY) == [(5, 100.0), (2, 150.0)], costs(STEADY)
print("   old sale unchanged; the next one skips the used units")

before = (costs(RIG), costs(BUSY), costs(STEADY), run("SELECT * FROM used_up_stock"))
matching.run_matching()
assert before == (costs(RIG), costs(BUSY), costs(STEADY),
                  run("SELECT * FROM used_up_stock")), "a rebuild with no news changed something"
print("   rebuilding again changes nothing")

print("=" * 72)
print("5. Stock that comes back is given back, for a week")
print("=" * 72)
on_hand(STEADY, 0)   # in transit, or assets lagging behind the wallet
matching.run_matching()
assert left(STEADY) == 0, left(STEADY)
on_hand(STEADY, 5)
matching.run_matching()
assert left(STEADY) == 5 and costs(STEADY) == [(5, 100.0), (2, 150.0)], (
    left(STEADY), costs(STEADY))
print("   5 vanished and returned: back in the ledger")

trade(LOOT, at(days=60), 50, 10.0, 1)
matching.run_matching()
run("UPDATE used_up_stock SET noticed_at = ? WHERE type_id = ?", (at(days=8), LOOT))
on_hand(LOOT, 50)
matching.run_matching()
assert left(LOOT) == 0, (
    "50 used up over a week ago are not the same 50 that just turned up", left(LOOT))
print("   after a week a surplus is new loot, not old stock")

print("=" * 72)
print("6. Listed and contracted stock is still yours")
print("=" * 72)
trade(OTHER, at(days=10), 11, 10.0, 1)
run("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, "
    "region_id, volume_remain, issued) VALUES (1, ?, 0, 1.0, ?, 10000002, 6, ?)",
    (OTHER, JITA, at(days=9)))
run("INSERT INTO contracts (contract_id, issuer_id, status) VALUES (1, ?, 'outstanding')", (CHAR,))
run("INSERT INTO contract_items (record_id, contract_id, type_id, quantity, is_included) "
    "VALUES (1, 1, ?, 4, 1)", (OTHER,))
matching.run_matching()
assert left(OTHER) == 11, ("1 in the hangar, 6 listed, 4 in a contract", left(OTHER))
print("   1 in the hangar + 6 listed + 4 in a contract = all 11")

print()
print("ALL CASES PASSED")
