"""
Breakeven, where you can actually see it.

The maintainer, 2026-10-21: "Is there a way to make the breakeven point more
visible for items I produce. It is currently a pain having to go through
everything produced or bought."

THE REASON IT WAS A PAIN, and it wasn't only the hunting: holdings are
reconciled against character_assets, and stock sitting in your own SELL
ORDER is not in character_assets at all. An item listed in full
reconciled to zero and dropped out of the Holdings table entirely --
breakeven included. The items most worth knowing a floor price for were
the ones guaranteed to be missing from the table he was scrolling.

So, three things:

  1. Stock on the market counts as held for Holdings -- it hasn't sold,
     the ISK is still in it. It must NOT count for material availability:
     an industry job can't consume something listed on the market, and
     counting it there would put back the "told I own material I can't
     use" bug from 2026-10-13.

  2. Produced items are distinguishable without a new column.
     manufactured_lots records a delivered job as a synthetic
     transaction with a NEGATIVE id, so the sign is the flag.

  3. The floor shows up on My Orders, next to the price, and an order
     priced under it is flagged -- that's where prices actually get set.
"""
import sys
import tempfile
import time

import test_support
test_support.install_stubs()
# Case 6 drives the real get_order_statuses, which resolves station names
# and system security for every order -- straight to ESI on a scratch
# database that has neither cached. Caught by wrapping requests itself:
# a socket-level scan sees nothing here, because the sandbox proxy
# listens on loopback and every outbound call looks local.
test_support.block_location_lookups()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import report

CHAR, JITA = 1001, 60003760
MADE, BOUGHT, LISTED = 300, 34, 310

conn = db.get_connection()
cur = conn.cursor()
for type_id, name in [(MADE, "Widget II"), (BOUGHT, "Tritanium"), (LISTED, "Charge")]:
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
            "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))

# MADE: built, not bought -- a NEGATIVE transaction id, 10 in the hangar.
cur.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, "
            "is_buy, location_id) VALUES (-500, '2026-10-01T00:00:00Z', ?, 10, 1000.0, 1, ?)",
            (MADE, JITA))
cur.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) "
            "VALUES (?, -500, 10, 1000.0, '2026-10-01T00:00:00Z')", (MADE,))
cur.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, "
            "location_flag, location_type, quantity) VALUES (1, ?, ?, ?, 'Hangar', 'station', 10)",
            (CHAR, MADE, JITA))

# BOUGHT: a plain wallet buy, 50 in the hangar.
cur.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, "
            "is_buy, location_id) VALUES (1, '2026-10-01T00:00:00Z', ?, 50, 5.0, 1, ?)",
            (BOUGHT, JITA))
cur.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) "
            "VALUES (?, 1, 50, 5.0, '2026-10-01T00:00:00Z')", (BOUGHT,))
cur.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, "
            "location_flag, location_type, quantity) VALUES (2, ?, ?, ?, 'Hangar', 'station', 50)",
            (CHAR, BOUGHT, JITA))

# LISTED: built, and every unit is sitting in a sell order -- nothing in
# character_assets at all. This is the case that used to vanish.
cur.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, "
            "is_buy, location_id) VALUES (-600, '2026-10-01T00:00:00Z', ?, 20, 800.0, 1, ?)",
            (LISTED, JITA))
cur.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) "
            "VALUES (?, -600, 20, 800.0, '2026-10-01T00:00:00Z')", (LISTED,))
cur.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, "
            "region_id, volume_remain, issued) VALUES (1, ?, 0, 900.0, ?, 10000002, 20, "
            "'2026-10-02T00:00:00Z')", (LISTED, JITA))
conn.commit()
conn.close()

print("=" * 72)
print("1. Stock on the market still counts as held")
print("=" * 72)

without_listed, _ = report._get_reconciled_holdings_by_type()
with_listed, _ = report._get_reconciled_holdings_by_type(include_listed=True)

assert LISTED not in without_listed, (
    "the default must stay asset-only -- material availability depends on it"
)
assert LISTED in with_listed, (
    "an item whose entire stock is in a sell order vanished from holdings. That's the bug: the "
    "items most worth a floor price are the ones guaranteed to be missing from the table."
)
assert with_listed[LISTED][1] == 20, with_listed[LISTED]
print(f"   default: {sorted(without_listed)} -- the listed item is absent")
print(f"   include_listed: {sorted(with_listed)} -- 20 units of it are back")

print("=" * 72)
print("2. ...but never for material availability")
print("=" * 72)

# price_materials asks the same function. An industry job cannot consume
# something listed on the market, so this call must not see it.
import industry_calculator as ic
import station_trading as st
st.peek_full_hub_caches = lambda: {}
import market_browser
market_browser.get_item_order_book = lambda type_id, hub_name: {"sell_orders": [], "buy_orders": []}

line_items, _total = ic.price_materials(
    [{"type_id": LISTED, "name": "Charge", "quantity": 20, "base_quantity": 20}], "Jita")
assert line_items[0]["qty_from_cost_basis"] == 0, (
    f"price_materials credited {line_items[0]['qty_from_cost_basis']} units of stock that is "
    f"listed on the market. A job can't consume an item that's up for sale -- this is the "
    f"2026-10-13 'told I own material I can't use' bug coming back through a different door."
)
print("   price_materials credits 0 of it -- a job can't consume a listed item")

print("=" * 72)
print("3. Produced items are distinguishable from bought ones")
print("=" * 72)

produced = report.get_produced_type_ids()
assert MADE in produced and LISTED in produced, produced
assert BOUGHT not in produced, (
    "Tritanium came from a wallet buy -- a positive transaction id -- and must not be flagged as "
    "something he makes"
)
print(f"   produced: {sorted(produced)}; bought-only stays out")

holdings, _value, _personal, _pv, _src, _rec = report.get_holdings_with_cost_basis()[:6]
by_name = {row[1]: row for row in holdings}
assert by_name["Widget II"][7] is True, by_name["Widget II"]
assert by_name["Tritanium"][7] is False, by_name["Tritanium"]
assert "Charge" in by_name, "the fully-listed item has to reach the Holdings table now"
print("   every Holdings row carries the flag the produced-only filter needs")

# ...and it says WHERE that stock is. An item held entirely in a sell
# order has no asset row at all, so the Location column fell through to
# "Unknown" -- which reads as missing data about stock whose location is
# in fact perfectly well known.
charge_location = by_name["Charge"][6]
assert "on the market" in charge_location, (
    f"a fully-listed holding should say it's on the market, got {charge_location!r}"
)
assert "Unknown" not in charge_location, charge_location
print(f"   the fully-listed row's location reads {charge_location!r}")

print("=" * 72)
print("4. Breakeven is a floor, and the orders page flags going under it")
print("=" * 72)

sales_tax_rate, broker_rate, _source = report.listing_fee_components()
breakeven = report.get_breakeven_by_type()
assert LISTED in breakeven, "no floor for the item he's actually selling"

# The broker fee is charged when you POST, not when the order fills, so
# for stock that is ALREADY listed only the sales tax is still ahead of
# the sale. This item's 20 units are all listed, so the gross-up is tax
# only -- grossing up for the broker fee too would charge it twice, once
# as the fee that was really paid and once as a fee that never comes.
expected = 800.0 / (1 - sales_tax_rate)
assert abs(breakeven[LISTED] - expected) < 1e-6, (
    "a fully-listed item should be grossed up for sales tax only",
    breakeven[LISTED], expected)
assert breakeven[LISTED] > 800.0, (
    "breakeven has to be ABOVE cost -- you keep price x (1 - fees), so covering 800 needs more "
    "than 800. Multiplying by (1 + fees) instead would land slightly too low, which is the "
    "dangerous direction."
)
print(f"   fully listed: cost 800 at {sales_tax_rate:.2%} tax -> floor {breakeven[LISTED]:,.2f}")

# ...and an item sitting in a hangar, with no order posted, still owes a
# broker fee when it is eventually listed, so ITS floor carries both.
assert BOUGHT in breakeven, BOUGHT
held_cost = 5.0
expected_held = held_cost / (1 - (sales_tax_rate + broker_rate))
assert abs(breakeven[BOUGHT] - expected_held) < 1e-6, (
    "unlisted stock still has the listing fee ahead of it, so tax + broker",
    breakeven[BOUGHT], expected_held)
assert breakeven[BOUGHT] > held_cost / (1 - sales_tax_rate), (
    "the unlisted floor has to sit ABOVE the tax-only one -- that gap IS the listing fee"
)
print(f"   unlisted:     cost {held_cost:,.2f} at "
      f"{sales_tax_rate + broker_rate:.2%} -> floor {breakeven[BOUGHT]:,.2f}")

import undercut_check
# The orders page asks for the listed-only floor, so the expectation
# here has to come from the same place the page does.
orders_breakeven = report.get_breakeven_by_type(listed_only=True)
assert abs(orders_breakeven[LISTED] - breakeven[LISTED]) < 1e-6, (
    "this item is entirely listed, so both views have to agree on it",
    orders_breakeven[LISTED], breakeven[LISTED])
under_price = round(breakeven[LISTED] - 50.0, 2)
over_price = round(breakeven[LISTED] + 50.0, 2)
assert under_price < breakeven[LISTED] < over_price, (under_price, breakeven[LISTED], over_price)
statuses = [
    {"type_id": LISTED, "is_buy_order": False, "my_price": under_price},
    {"type_id": LISTED, "is_buy_order": False, "my_price": over_price},
    {"type_id": LISTED, "is_buy_order": True, "my_price": 10.0},
]
undercut_check._attach_breakeven(statuses)

under, over, bid = statuses
assert under["under_breakeven"] and abs(
    under["breakeven_gap"] - (breakeven[LISTED] - under_price)) < 1e-6, under
assert not over["under_breakeven"], (
    f"{over_price:,.2f} clears a {breakeven[LISTED]:,.2f} floor and must not be flagged"
)
assert over["breakeven_gap"] is None, (
    "an order above the floor has no gap to report"
)
assert bid["breakeven"] is None, (
    "a BUY order gets no breakeven -- it's a floor for selling, and showing it against a bid "
    "invites reading it as a ceiling"
)
print(
    f"   {under_price:,.2f} flagged, {under['breakeven_gap']:,.2f} under; "
    f"{over_price:,.2f} clear; the bid shows nothing"
)

print("=" * 72)
print("5. Underwater orders come first, and the rest keep their order")
print("=" * 72)

# get_order_statuses sorts after attaching; replicate just that step on a
# known list so the ordering rule is pinned without needing ESI.
rows = [
    {"id": "clear-a", "is_buy_order": False, "under_breakeven": False},
    {"id": "under-1", "is_buy_order": False, "under_breakeven": True},
    {"id": "clear-b", "is_buy_order": False, "under_breakeven": False},
    {"id": "under-2", "is_buy_order": False, "under_breakeven": True},
    {"id": "bid", "is_buy_order": True, "under_breakeven": False},
]
rows.sort(key=lambda s: not s.get("under_breakeven"))
order = [r["id"] for r in rows]
assert order[:2] == ["under-1", "under-2"], order
assert order[2:] == ["clear-a", "clear-b", "bid"], (
    "the sort has to be STABLE -- reshuffling orders that are fine makes the page "
    "move under him every reload"
)
print(f"   {order}")

# And the real function applies that same rule.
import inspect
src = inspect.getsource(undercut_check.get_order_statuses)
assert "under_breakeven" in src and ".sort(" in src, (
    "get_order_statuses has to do the floating itself -- doing it in the template "
    "or the route leaves every other caller unsorted"
)
print("   get_order_statuses does the floating itself")

print("=" * 72)
print("6. ...and the list it sorts arrives in a FIXED order")
print("=" * 72)

# THE HALF CASE 5 COULD NOT SEE. A stable sort preserves the order it was
# handed, which is a virtue only if that order is itself fixed. It was
# not: get_order_statuses fans its lookups out across a thread pool, and
# collecting them with as_completed returned whichever finished first, so
# two orders that tie on under_breakeven swapped places between refreshes.
# Case 5 asserts stability against a FIXED list and so could never notice.
#
# Found 2026-12-17 by a browser test that clicked the second row and got
# the first -- on the page where the maintainer had just asked for a highlight so
# he could keep his place. Rows that reshuffle under you are the same
# complaint from the other end.
#
# Driven by making the SECOND order's lookup finish first, which is the
# case completion order gets wrong.
import undercut_check as uc_order

conn = db.get_connection()
# Priced WELL ABOVE its floor on purpose: an underwater order floats to
# the top by design (case 5), so a fixture where one of the two is under
# its breakeven would pass this case for the wrong reason -- the float,
# not the collection order. Both rows have to TIE for the tie-break to be
# what is under test.
conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, "
             "location_id, region_id, volume_remain, issued) VALUES (2, ?, 0, 5000.0, ?, "
             "10000002, 5, '2026-10-02T00:00:00Z')", (MADE, JITA))
conn.commit()
conn.close()

_real_book = uc_order.get_order_book_for_check


def _slow_for_the_first_order(region_id, type_id):
    # The order with the LOWER order_id resolves last.
    time.sleep(0.25 if type_id == LISTED else 0.0)
    return []


uc_order.get_order_book_for_check = _slow_for_the_first_order
try:
    rows_checked = uc_order.get_order_statuses(max_workers=4)
    ids = [s["order_id"] for s in rows_checked]
finally:
    uc_order.get_order_book_for_check = _real_book

assert not any(s["under_breakeven"] for s in rows_checked), (
    f"both rows must clear their floor for this case to test the tie-break, "
    f"not the underwater float: {[(s['order_id'], s['under_breakeven']) for s in rows_checked]}"
)
assert ids == sorted(ids), (
    f"rows came back as {ids}: the slower lookup has to keep its place. "
    "Collected in completion order, this list is whatever the thread pool "
    "happened to finish first, and the page reshuffles on every refresh."
)
print(f"   the slow row kept its place: {ids}")

# AND THE ORDER THE POOL PRESERVES IS ITSELF GUARANTEED. A source check,
# not a behavioural one, and deliberately so: sqlite returns rowid order
# for this query today, so dropping the ORDER BY changes nothing that any
# fixture here can observe -- I tried, and the revert passed. It is still
# worth holding, because "no ORDER BY" is not an order: a different query
# plan on that JOIN is free to hand back rows in another sequence, and
# with the pool now preserving this one, it is what the page's row
# stability ultimately rests on. Same reasoning as the getsource check
# above, and the same honest limitation.
assert "ORDER BY co.order_id" in src, (
    "the orders query needs an explicit ORDER BY. Nothing in this file can "
    "catch its absence today, which is exactly why it is asserted here rather "
    "than left to a fixture that cannot see it."
)
print("   and the query it reads says so explicitly")

print()
print("ALL CASES PASSED")
