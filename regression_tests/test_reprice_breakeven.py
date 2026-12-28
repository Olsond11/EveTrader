"""
The floor moves when you pay to modify an order.

The maintainer, 2026-10-21: "Is there a way for the breakeven point to adjust if I
modify the order and pay those fees after it has already been placed.
This is something that is done quite frequently."

Repricing charges another broker fee -- CCP's formula, identical in the
"Buy and Sell Orders" support article and the 2020 Broker Relations dev
blog, is

    Fee = max(0, BR x (P2 - P1)) + (1 - RD) x BR x P2

on the order's TOTAL value, minimum 100 ISK, with nothing refunded when
you cut a price. So every modification is another sunk cost sitting on
the same stock, and the price that stock has to clear goes UP each time.

Two things this pins:

  * The floor is measured, not modelled. Those fees land in the wallet
    journal and are already attributed per item and per side, so the
    floor reflects what was actually charged however many times an order
    has been modified.
  * A live order's broker fee is SPENT, not pending. Grossing up for a
    broker fee it will never pay again overstated the floor in one
    direction while ignoring the fees already paid understated it in the
    other.
"""
import tempfile
import time

import test_support
test_support.install_stubs()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA = 60003760
LISTED = 310          # produced, entirely in a sell order
HANGAR = 320          # bought, entirely in the hangar
CHAR = 1001

FEE_AT = "2026-10-01T12:00:00Z"      # posting the sell order
REPRICE_AT = "2026-10-05T09:30:00Z"  # modifying it later

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, is_structure) VALUES (?,?,0)",
             (JITA, "Jita IV - Moon 4 - Caldari Navy Assembly Plant"))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (?,?,1,1,?)", (CHAR, "the maintainer Prime", time.time()))
for type_id, name in ((LISTED, "Warrior II"), (HANGAR, "Caracal")):
    conn.execute("INSERT INTO items (type_id, name) VALUES (?,?)", (type_id, name))

# 100 units made at 1,000 each, all of it sitting in one sell order.
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, "
             "is_buy, location_id) VALUES (-501, ?, ?, 100, 1000.0, 1, ?)",
             (FEE_AT, LISTED, JITA))
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) "
             "VALUES (?, -501, 100, 1000.0, ?)", (LISTED, FEE_AT))
conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, "
             "region_id, volume_remain, issued) VALUES (7001, ?, 0, 1200.0, ?, 10000002, 100, ?)",
             (LISTED, JITA, REPRICE_AT))

# 10 units bought at 2,000, never listed -- the control.
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, "
             "is_buy, location_id) VALUES (2, ?, ?, 10, 2000.0, 1, ?)", (FEE_AT, HANGAR, JITA))
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) "
             "VALUES (?, 2, 10, 2000.0, ?)", (HANGAR, FEE_AT))
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, "
             "location_flag, location_type, quantity) VALUES (9001, ?, ?, ?, 'Hangar', "
             "'station', 10)", (CHAR, HANGAR, JITA))

# Posting the sell order: one broker fee, attributed by the exact
# timestamp match against the order's `issued` value.
conn.execute("INSERT INTO order_change_log (order_id, type_id, detected_at, old_price, new_price, "
             "old_issued, new_issued, is_buy_order) VALUES (7001, ?, ?, NULL, 1500.0, NULL, ?, 0)",
             (LISTED, FEE_AT, FEE_AT))
conn.execute("INSERT INTO journal_entries (journal_id, date, ref_type, amount) "
             "VALUES (1, ?, 'brokers_fee', -4500.0)", (FEE_AT,))
conn.commit()
conn.close()

import report
import arbitrage_calculator
import undercut_check

sales_tax, broker_rate, _src = report.listing_fee_components()

print("=" * 72)
print("1. CCP's relist formula, including the parts that surprise people")
print("=" * 72)

# Worked by hand on ORDER VALUE (price x units remaining), not unit
# price: BR 3%, RD 50%, an order worth 100,000 repriced to 120,000.
#   increase term  0.03 x (120,000 - 100,000) =   600.00
#   relist term    (1 - 0.50) x 0.03 x 120,000 = 1,800.00
# Deliberately well clear of the 100 ISK minimum, so this case tests
# the formula; the minimum gets its own case below.
raised = arbitrage_calculator.relist_fee(100_000.0, 120_000.0, 0.03, 0.50)
assert abs(raised - 2_400.00) < 1e-9, raised
print(f"   raising 100,000 -> 120,000 at 3%/50%: {raised:,.2f}")

# Cutting the price: the increase term zeroes, the relist term does not.
# This is the one people expect to be free, and it is not.
cut = arbitrage_calculator.relist_fee(100_000.0, 80_000.0, 0.03, 0.50)
assert abs(cut - 1_200.00) < 1e-9, cut
assert cut > 0, "cutting a price still costs a broker fee -- nothing is refunded"
print(f"   cutting  100,000 ->  80,000 at 3%/50%: {cut:,.2f} (not free)")

# A better Advanced Broker Relations level only discounts the second
# term; the increase term is never discounted.
trained = arbitrage_calculator.relist_fee(100_000.0, 120_000.0, 0.03, 0.80)
assert abs(trained - (600.00 + 0.2 * 0.03 * 120_000)) < 1e-9, trained
assert trained < raised
print(f"   same raise at an 80% relist discount: {trained:,.2f}")

floor = arbitrage_calculator.relist_fee(10.0, 10.0, 0.03, 0.80)
assert floor == arbitrage_calculator.MIN_BROKER_FEE_ISK, floor
print(f"   tiny order clamps to the {arbitrage_calculator.MIN_BROKER_FEE_ISK:,.0f} ISK minimum")

print("=" * 72)
print("2. The relist discount comes from the skill, and defaults DOWN")
print("=" * 72)

discount, source = arbitrage_calculator.get_relist_discount()
assert source == "default" and discount == arbitrage_calculator.RELIST_BASE_DISCOUNT, (
    discount, source)
print(f"   no skills synced -> {discount:.0%} ({source}), the untrained rate")

conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (?, 'Advanced Broker Relations')",
             (arbitrage_calculator.ADVANCED_BROKER_RELATIONS_SKILL_TYPE_ID,))
conn.execute("INSERT INTO character_skills (character_id, skill_type_id, trained_skill_level, "
             "skillpoints_in_skill) VALUES (?, ?, 4, 0)",
             (CHAR, arbitrage_calculator.ADVANCED_BROKER_RELATIONS_SKILL_TYPE_ID))
conn.commit()
conn.close()

discount, source = arbitrage_calculator.get_relist_discount()
assert source == "skills" and abs(discount - 0.74) < 1e-9, (discount, source)
print(f"   level 4 synced -> {discount:.0%} ({source})")

# An untrained-but-synced character is level 0, not unknown: that is a
# fact about them, not missing data.
conn = db.get_connection()
conn.execute("UPDATE character_skills SET trained_skill_level = 0 WHERE skill_type_id = ?",
             (arbitrage_calculator.ADVANCED_BROKER_RELATIONS_SKILL_TYPE_ID,))
conn.commit()
conn.close()
discount, source = arbitrage_calculator.get_relist_discount()
assert source == "skills" and discount == arbitrage_calculator.RELIST_BASE_DISCOUNT, (
    discount, source)
print(f"   synced but untrained -> {discount:.0%} ({source}), not treated as unknown")

print("=" * 72)
print("3. A live order's floor carries the fee it paid, not one it won't")
print("=" * 72)

listed_floors = report.get_breakeven_by_type(listed_only=True)
cost_with_fee = 1000.0 + (4500.0 / 100)          # 45 ISK/unit of posting fee
expected = cost_with_fee / (1 - sales_tax)        # sales tax only -- broker fee is spent
assert abs(listed_floors[LISTED] - expected) < 1e-6, (listed_floors[LISTED], expected)
print(f"   cost 1,000 + 45 fee, grossed up for {sales_tax:.2%} tax -> {listed_floors[LISTED]:,.2f}")

# The broker fee must NOT be in the gross-up: that money is already gone.
double_charged = cost_with_fee / (1 - sales_tax - broker_rate)
assert listed_floors[LISTED] < double_charged, (
    "a live order's floor still includes a broker fee it will never pay again"
)
print(f"   (charging the broker fee again would have said {double_charged:,.2f})")

print("=" * 72)
print("4. Modify the order, pay the fee, and the floor goes UP")
print("=" * 72)

before = report.get_breakeven_by_type(listed_only=True)[LISTED]

# He reprices: ESI resets `issued`, and the fee lands in the journal at
# that same instant, which is how it gets attributed.
conn = db.get_connection()
conn.execute("INSERT INTO order_change_log (order_id, type_id, detected_at, old_price, new_price, "
             "old_issued, new_issued, is_buy_order) VALUES (7001, ?, ?, 1500.0, 1200.0, ?, ?, 0)",
             (LISTED, REPRICE_AT, FEE_AT, REPRICE_AT))
conn.execute("INSERT INTO journal_entries (journal_id, date, ref_type, amount) "
             "VALUES (2, ?, 'brokers_fee', -1800.0)", (REPRICE_AT,))
conn.commit()
conn.close()

after = report.get_breakeven_by_type(listed_only=True)[LISTED]
assert after > before, (
    "THE WHOLE POINT: paying to modify the order has to raise what that stock "
    "must sell for", before, after
)
expected_after = (1000.0 + (4500.0 + 1800.0) / 100) / (1 - sales_tax)
assert abs(after - expected_after) < 1e-6, (after, expected_after)
print(f"   floor {before:,.2f} -> {after:,.2f} after an 1,800 ISK modification fee")
print(f"   (that is the 18 ISK/unit the reprice cost, grossed up)")

print("=" * 72)
print("5. Stock in a hangar still owes a listing fee; listed stock doesn't")
print("=" * 72)

blended = report.get_breakeven_by_type()
# Never listed -> the full tax + broker gross-up, since posting it will
# cost a fee he has not paid yet.
expected_hangar = 2000.0 / (1 - sales_tax - broker_rate)
assert abs(blended[HANGAR] - expected_hangar) < 1e-6, (blended[HANGAR], expected_hangar)
print(f"   never listed: {blended[HANGAR]:,.2f} (tax + broker on all 10 units)")

# Entirely listed -> identical to the listed-only view.
assert abs(blended[LISTED] - after) < 1e-6, (blended[LISTED], after)
print(f"   fully listed: {blended[LISTED]:,.2f}, same as the My Orders floor")

# Half listed -> between the two, not snapped to either end.
conn = db.get_connection()
conn.execute("UPDATE character_orders SET volume_remain = 50 WHERE order_id = 7001")
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, "
             "location_flag, location_type, quantity) VALUES (9002, ?, ?, ?, 'Hangar', "
             "'station', 50)", (CHAR, LISTED, JITA))
conn.commit()
conn.close()

half = report.get_breakeven_by_type()[LISTED]
tax_only = report.get_breakeven_by_type(listed_only=True)[LISTED]
averaged_cost = 1000.0 + 6300.0 / 100
all_listed = averaged_cost / (1 - sales_tax)
full = averaged_cost / (1 - sales_tax - broker_rate)
assert all_listed < half < full, (
    "half the stock still has to pay a listing fee and half does not, so the floor "
    "belongs between the two ends", all_listed, half, full
)
print(f"   half listed: {all_listed:,.2f} < {half:,.2f} < {full:,.2f}")
# The My Orders floor is about the 50 that ARE listed, and the fees were
# paid to list those: 6,300 / 50, not / 100. Spreading them over the
# hangar half too would set this floor too low (2026-12-22).
assert abs(tax_only - (1000.0 + 6300.0 / 50) / (1 - sales_tax)) < 1e-6, tax_only
print(f"   the listed 50 carry their own fees: {tax_only:,.2f}")

print("=" * 72)
print("6. The same ISK is not counted twice")
print("=" * 72)

# 40 of the 100 sold; the posting fee belongs to both sides, by quantity.
conn = db.get_connection()
conn.execute("UPDATE character_orders SET volume_remain = 100 WHERE order_id = 7001")
conn.execute("DELETE FROM character_assets WHERE item_id = 9002")
# flips references transactions on both sides, so the sell transaction
# has to exist before the flip that points at it.
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, "
             "is_buy, location_id) VALUES (9500, ?, ?, 40, 1500.0, 0, ?)",
             (REPRICE_AT, LISTED, JITA))
conn.execute("INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, quantity, "
             "gross_profit, fees_total, net_profit, closed_date) "
             "VALUES (?, -501, 9500, 40, 20000.0, 0.0, 20000.0, ?)", (LISTED, REPRICE_AT))
conn.commit()
conn.close()

sold_share, held_share = report.get_prorated_sell_fees()
total_fees = 4500.0 + 1800.0
assert abs(sold_share[LISTED] + held_share[LISTED] - total_fees) < 1e-6, (
    "the split has to add back up to what was actually charged",
    sold_share.get(LISTED), held_share.get(LISTED), total_fees,
)
# 40 sold against 100 still held = 40/140 of the fee.
assert abs(sold_share[LISTED] - total_fees * (40 / 140)) < 1e-6, sold_share[LISTED]
print(f"   {total_fees:,.0f} ISK of fees -> {sold_share[LISTED]:,.2f} realized, "
      f"{held_share[LISTED]:,.2f} riding on the stock still up")

profit_rows = {row[0]: row for row in report.get_profit_by_item()}
charged = profit_rows["Warrior II"][4]
assert charged < total_fees, (
    "get_profit_by_item used to charge 100% of the sell fees against the units that "
    "sold; with the floor now carrying its share too, that would count the same ISK "
    "in two places", charged, total_fees,
)
print(f"   Profit by Item charges {charged:,.2f}, not the whole {total_fees:,.0f}")

print("=" * 72)
print("7. The page says what a reprice would cost BEFORE you make it")
print("=" * 72)

statuses = [
    # Undercut: there is a cheaper competing order, so a reprice is on
    # the table.
    {"type_id": LISTED, "is_buy_order": False, "my_price": 1200.0, "best_price": 1150.0,
     "is_best": False, "volume_remain": 100, "location_id": JITA},
    # Already best -- nothing to preview.
    {"type_id": LISTED, "is_buy_order": False, "my_price": 1100.0, "best_price": 1150.0,
     "is_best": True, "volume_remain": 100, "location_id": JITA},
    # A bid gets nothing, same as breakeven.
    {"type_id": LISTED, "is_buy_order": True, "my_price": 900.0, "best_price": 950.0,
     "is_best": False, "volume_remain": 100, "location_id": JITA},
]
undercut_check._attach_breakeven(statuses)
undercut_check._attach_reprice_cost(statuses)
undercut, best, bid = statuses

assert undercut["reprice_to"] == 1149.0, (
    "1,150 has four figures, which is all EVE takes; the next price down is 1,149",
    undercut["reprice_to"])
assert undercut["reprice_fee"] > 0, undercut
assert undercut["reprice_breakeven"] > undercut["breakeven"], (
    "paying to undercut lifts the floor -- that is the point of showing it",
    undercut["breakeven"], undercut["reprice_breakeven"],
)
per_unit = undercut["reprice_fee"] / 100
assert abs((undercut["reprice_breakeven"] - undercut["breakeven"]) - per_unit) < 1e-6, undercut
print(f"   undercut to {undercut['reprice_to']:,.2f}: fee {undercut['reprice_fee']:,.2f}, "
      f"floor {undercut['breakeven']:,.2f} -> {undercut['reprice_breakeven']:,.2f}")

assert best["reprice_fee"] is None, "no preview for an order that is already best"
assert bid["reprice_fee"] is None, "no preview on a buy order"
print("   nothing shown for an order already best, or for a bid")

print()
print("ALL CASES PASSED")
