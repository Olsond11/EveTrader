"""
A broker fee is shared by every unit it was paid for -- 2026-12-22.

The maintainer: "Can you do a bug sweep, specifically around how the overview is
calculating profit. I see one line as negative and that isn't true. But
I believe other items are having that same issue."

He had bought a small batch of an item and sold it at a profit, and had
also looted and sold about fifty times as many. Every ISK of broker fee
for listing all of it was charged to the small batch, because the fee was
divided by "sold with a known purchase + still held" and looted sales are
in neither. A profit was reported as a loss ten times its size.

He was right about the others. The time-range views did no division at
all: list 1,300, sell 3, and the 3 paid for all 1,300.

Every figure here is made up; the shapes are the reported ones.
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
import report

JITA, CHAR = 60003760, 1001
LOOTED, SLOW, HANGAR, USED_UP, CANCELLED, LATE = 101, 102, 103, 104, 105, 106
now = datetime.now(timezone.utc)


def at(**ago):
    return (now - timedelta(**ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, added_at) VALUES (?, 'Test Pilot', 1, 0)",
             (CHAR,))
for type_id, name in ((LOOTED, "Looted"), (SLOW, "Slow"), (HANGAR, "Hangar"),
                      (USED_UP, "Used Up"), (CANCELLED, "Cancelled"), (LATE, "Late")):
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))

ids = iter(range(1, 1000))


def trade(type_id, when, qty, price, is_buy):
    conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
                 "unit_price, is_buy, location_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (next(ids), when, type_id, qty, price, is_buy, JITA))


def fee(type_id, when, amount, is_buy=0):
    """An order posted at `when`, and the broker fee charged for it."""
    n = next(ids)
    conn.execute("INSERT INTO order_change_log (order_id, type_id, detected_at, new_price, "
                 "new_issued, is_buy_order) VALUES (?, ?, ?, 1.0, ?, ?)",
                 (n, type_id, when, when, is_buy))
    conn.execute("INSERT INTO journal_entries (journal_id, date, ref_type, amount) "
                 "VALUES (?, ?, 'brokers_fee', ?)", (n, when, -amount))


def open_order(type_id, issued, remaining):
    conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, "
                 "location_id, region_id, volume_remain, issued) "
                 "VALUES (?, ?, 0, 1.0, ?, 10000002, ?, ?)",
                 (next(ids), type_id, JITA, remaining, issued))


def in_hangar(type_id, qty):
    conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, "
                 "location_flag, location_type, quantity) VALUES (?, ?, ?, ?, 'Hangar', "
                 "'station', ?)", (next(ids), CHAR, type_id, JITA, qty))


# LOOTED: 4,900 sold with no purchase, then 100 bought and sold for +1,000
# ISK each. One 5,000,000 fee covers all 5,000 = 1,000 per unit.
fee(LOOTED, at(hours=20), 5_000_000.0)
trade(LOOTED, at(hours=19), 4900, 9000.0, 0)
trade(LOOTED, at(hours=18), 100, 6000.0, 1)
trade(LOOTED, at(hours=17), 100, 9000.0, 0)

# SLOW: 1,000 bought, all listed two days ago, 2 sold, 998 still up.
trade(SLOW, at(days=40), 1000, 5000.0, 1)
fee(SLOW, at(days=2), 1_000_000.0)
trade(SLOW, at(hours=16), 2, 9000.0, 0)
open_order(SLOW, at(days=2), 998)

# HANGAR: 100 bought, 40 listed and sold out, 60 never listed.
trade(HANGAR, at(days=10), 100, 1000.0, 1)
fee(HANGAR, at(days=9), 4000.0)
trade(HANGAR, at(days=8), 40, 2000.0, 0)
in_hangar(HANGAR, 60)

# USED UP: 1,000 bought on an order, 990 built with, 10 sold.
fee(USED_UP, at(days=11), 100_000.0, is_buy=1)
trade(USED_UP, at(days=10), 1000, 100.0, 1)
trade(USED_UP, at(days=7, hours=1), 10, 900.0, 0)

# CANCELLED: listed, nothing sold, pulled back into the hangar.
trade(CANCELLED, at(days=10), 50, 1000.0, 1)
fee(CANCELLED, at(days=6), 5000.0)
in_hangar(CANCELLED, 50)

# LATE: its sales tax was written one second after the sale. A second
# sale has tax on time, and an unrelated tax row sits two seconds away.
sold = now - timedelta(days=5)
stamp = lambda s: (sold + timedelta(seconds=s)).strftime("%Y-%m-%dT%H:%M:%SZ")
trade(LATE, at(days=10), 20, 100.0, 1)
trade(LATE, stamp(0), 10, 200.0, 0)
trade(LATE, stamp(60), 5, 200.0, 0)
trade(LATE, stamp(120), 5, 200.0, 0)
for journal_id, offset, amount in ((9001, 1, -80.0), (9002, 60, -40.0), (9003, 122, -999.0)):
    conn.execute("INSERT INTO journal_entries (journal_id, date, ref_type, amount) "
                 "VALUES (?, ?, 'transaction_tax', ?)", (journal_id, stamp(offset), amount))
conn.commit()
conn.close()

matching.run_matching()


def rows(key="all"):
    return {r[0]: r for r in report.get_profit_by_item(since=report.range_cutoff(key))}


def close(got, want):
    return abs(got - want) < 0.01


print("=" * 72)
print("1. The reported row: bought stock does not pay for looted stock")
print("=" * 72)
for key in ("24h", "7d", "all"):
    _n, qty, gross, _t, charged, net = rows(key)["Looted"]
    assert qty == 100 and close(gross, 300_000.0), (key, qty, gross)
    assert close(charged, 100_000.0), (
        "100 of the 5,000 units listed owe 100/5,000 of the fee", key, charged)
    assert close(net, 200_000.0), ("this is a profit and was shown as a loss", key, net)
    print(f"   {key:<4} fee {charged:>12,.2f}   net {net:>12,.2f}")

print("=" * 72)
print("2. In a time range, sold units do not pay for unsold ones")
print("=" * 72)
for key in ("7d", "all"):
    charged, net = rows(key)["Slow"][4:6]
    assert close(charged, 2000.0), (
        "2 of 1,000 listed owe 2/1,000 of the fee", key, charged)
    assert net > 0, (key, net)
    print(f"   {key:<4} fee {charged:>12,.2f}   net {net:>12,.2f}")
assert rows("24h")["Slow"][4] == 0, "posted two days ago, so no fee in the last 24h"
print("   24h  no fee in range, as before")

# An open order last touched BEFORE the range has no fee inside it, so
# its units must not dilute the fee of the one that does.
conn = db.get_connection()
open_order(LOOTED, at(days=60), 95_000)
conn.commit()
assert close(rows("7d")["Looted"][4], 100_000.0), (
    "an order with no fee in this range is sharing the range's fee", rows("7d")["Looted"][4])
conn.execute("DELETE FROM character_orders WHERE type_id = ?", (LOOTED,))
conn.commit()
conn.close()
print("   an older open order does not dilute the range's fee")

print("=" * 72)
print("3. Stock that was never listed carries none of the listing fee")
print("=" * 72)
assert close(rows()["Hangar"][4], 4000.0), (
    "all 4,000 was paid to list the 40 that sold", rows()["Hangar"][4])
sold_share, held_share = report.get_prorated_sell_fees()
assert HANGAR not in held_share, held_share
print("   the 40 sold carry all of it; the 60 in the hangar carry none")
assert close(held_share[CANCELLED], 5000.0), (
    "listed, unsold, cancelled: the money is spent on the stock still held", held_share)
print("   a cancelled order's fee stays with the stock it was spent on")

print("=" * 72)
print("4. A buy fee is shared with the units that were used up")
print("=" * 72)
assert close(rows()["Used Up"][4], 1000.0), (
    "10 of 1,000 bought owe 10/1,000 of the buy fee", rows()["Used Up"][4])
print(f"   fee {rows()['Used Up'][4]:,.2f} of 100,000.00")

print("=" * 72)
print("5. No fee is handed out twice")
print("=" * 72)
_all, _un, buy_fees, sell_fees = report.get_broker_fees_by_type_id()
for label, fees, (sold_part, held_part) in (
        ("buy", buy_fees, report.get_prorated_buy_fees()),
        ("sell", sell_fees, report.get_prorated_sell_fees())):
    for type_id, total in fees.items():
        given = sold_part.get(type_id, 0.0) + held_part.get(type_id, 0.0)
        assert given <= total + 0.01, (label, type_id, given, total)
    print(f"   {label}: sold + held never exceeds the fee, on {len(fees)} item(s)")

print("=" * 72)
print("6. Sales tax stamped one second late still reaches its sale")
print("=" * 72)
tax = rows()["Late"][3]
assert close(tax, 120.0), (
    "80 arrived a second late and 40 on time; 999 is two seconds from any "
    "sale and must not be guessed at", tax)
print(f"   tax {tax:,.2f}: the late one counted, the unrelated one left alone")

print("=" * 72)
print("7. Net after fees leaves out fees whose sales it doesn't count")
print("=" * 72)
# The maintainer, 2026-12-22, on leaving these out: "Make the changes".
# LOOTED's fee is 5,000,000 for 5,000 units, 4,900 of them loot.
conn = db.get_connection()
open_order(LOOTED, at(hours=20), 5000)      # and 5,000 more loot, still listed
conn.commit()
conn.close()
for key in ("24h", "7d", "all"):
    got = report.get_untracked_sell_fees(since=report.range_cutoff(key))
    assert close(got, 5_000_000.0 * 9900 / 10000), (
        "4,900 looted and sold plus 5,000 looted and listed, of 10,000", key, got)
print("   4,950,000 of 5,000,000 is for loot, sold or still listed")

import station_trading as st
st.peek_full_hub_caches = lambda: None
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0,
                                   "ttl_seconds": 300}
import app as flaskapp
import app_routes.report_and_holdings as page
import app_routes.character_data as cd
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
cd.top_up_sales_figures = lambda: None      # asks EVE, in the background
cd.get_or_refresh_character_data = lambda *a, **k: None
page.known_order_statuses = lambda *a, **k: []
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()

for key in ("24h", "7d", "all"):
    since = report.range_cutoff(key)
    items = report.get_profit_by_item(since=since)
    gross = sum(r[2] - r[3] for r in items)
    skipped = report.get_untracked_sell_fees(since=since)
    paid = report.get_total_broker_fees(since=since)
    net = gross - (paid - skipped)
    body = client.get(f"/?profit_range={key}").get_data(as_text=True)
    for label, figure in (("net", net), ("left out", skipped), ("all fees paid", paid),
                          ("not charged above", paid - skipped - sum(r[4] for r in items))):
        assert f"{figure:,.2f}" in body, (key, label, f"{figure:,.2f}")
    series = report.get_profit_timeseries(since=since)
    assert close(sum(b["net"] for b in series), net), (
        "the sparkline has to add up to its own card", key)
    print(f"   {key:<4} net {net:>12,.2f}, with {skipped:,.2f} left out and shown")

print()
print("ALL CASES PASSED")
