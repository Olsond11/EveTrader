"""
A sale and the fee that paid for it are dated differently -- 2026-11-02.

The maintainer: the same item, the same five units, reporting two different nets.

    24h  Dark Blood Multispectrum Energized Membrane  5   -        90,233,000.00
    7d   Dark Blood Multispectrum Energized Membrane  5  -8,167,515.79  82,065,484.21

Neither figure is a bug and neither date is wrong. Profit is dated when
the sale CLOSED (flips.closed_date); a broker fee is dated when the
order was POSTED or repriced (journal_entries.date), because that is
when EVE charges it -- and ESI gives broker fees no order reference at
all, so an exact timestamp match against an order's `issued` is the only
way to attribute them. A sell order listed more than a day before its
units sold therefore has its fee outside a 24-hour window and its sale
inside it.

There is no clean arithmetic fix: the fee belongs to a whole order that
may sell across many windows, which is why report.py already refuses to
prorate on a windowed view. So the fix is to SAY so, where it is seen --
and in particular to stop a dash in the Broker Fees column reading as
"this item cost nothing to list" when it means "no fee is attributed
inside this window".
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

JITA, ITEM = 60003760, 4901
now = datetime.now(timezone.utc)
SOLD_AT = (now - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
# The order was listed three days ago: inside a 7-day window, outside a
# 24-hour one. That gap IS the reported discrepancy.
LISTED_AT = (now - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
conn.execute("INSERT INTO items (type_id, name) VALUES (?, 'Dark Blood Membrane')",
             (ITEM,))
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
             "unit_price, is_buy, location_id) VALUES (1, ?, ?, 5, 1000000.0, 1, ?)",
             (LISTED_AT, ITEM, JITA))
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
             "unit_price, is_buy, location_id) VALUES (2, ?, ?, 5, 3000000.0, 0, ?)",
             (SOLD_AT, ITEM, JITA))
conn.execute("INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, "
             "quantity, gross_profit, fees_total, net_profit, closed_date) "
             "VALUES (?, 1, 2, 5, 10000000.0, 0.0, 10000000.0, ?)", (ITEM, SOLD_AT))
# The fee, dated when the SELL order was posted, and the order row whose
# `issued` matches it to the second -- the only link that exists.
conn.execute("INSERT INTO journal_entries (journal_id, date, ref_type, amount) "
             "VALUES (1, ?, 'brokers_fee', -8167515.79)", (LISTED_AT,))
conn.execute("INSERT INTO order_change_log (order_id, type_id, detected_at, "
             "old_price, new_price, new_issued, is_buy_order) "
             "VALUES (1, ?, ?, 3000000.0, 3000000.0, ?, 0)",
             (ITEM, LISTED_AT, LISTED_AT))
conn.commit()
conn.close()

import report

print("=" * 72)
print("1. The discrepancy is real and reproduces exactly")
print("=" * 72)

day = {name: fee for name, _q, _g, _t, fee, _n in report.get_profit_by_item(
    since=report.range_cutoff("24h"))}
week = {name: fee for name, _q, _g, _t, fee, _n in report.get_profit_by_item(
    since=report.range_cutoff("7d"))}

assert day["Dark Blood Membrane"] == 0, (
    "the fee was charged three days ago, so a 24-hour window cannot see it",
    day)
assert abs(week["Dark Blood Membrane"] - 8167515.79) < 0.01, (
    "the 7-day window contains both the fee and the sale", week)
print(f"   24h -> broker fee {day['Dark Blood Membrane']:,.2f} (dash on the page)")
print(f"   7d  -> broker fee {week['Dark Blood Membrane']:,.2f}")
print("   same five units, the shorter window flatters by the whole fee")

print("=" * 72)
print("2. The page says so, on the window where it happens")
print("=" * 72)

import station_trading as st
st.peek_full_hub_caches = lambda: None
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0,
                                   "ttl_seconds": 300}
import app as flaskapp
import app_routes.report_and_holdings  # noqa: F401
import app_routes.character_data as cd
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
cd.top_up_sales_figures = lambda: None      # asks EVE, in the background
cd.get_or_refresh_character_data = lambda *a, **k: None
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()

windowed = " ".join(client.get("/?profit_range=24h").get_data(as_text=True).split())
assert "different net in a different range" in windowed, (
    "the Profit by Item table is where this is noticed, so it is where the "
    "explanation has to be -- it was only ever in the Market fees tooltip",
    windowed[:400])
assert 'not "this item cost nothing to list"' in windowed, (
    "a dash in the Broker Fees column reads as 'free to list' and means "
    "'no fee attributed in this window'", windowed[:400])
# Text unique to the CELL tooltip, not the panel explanation -- the two
# said overlapping things, so asserting a shared phrase let the cell be
# removed with the test still passing.
assert "widen the range to see both halves" in windowed, (
    "the dash itself has to carry the explanation: someone reading one row "
    "is not necessarily reading the panel's preamble", windowed[:400])
print("   the windowed view explains both the gap and the dash")

all_time = " ".join(client.get("/?profit_range=all").get_data(as_text=True).split())
assert "different net in a different range" not in all_time, (
    "all time has no window, so the caveat does not apply and printing it "
    "there would be noise", all_time[:300])
print("   all time, where both halves always coincide, says nothing")

print()
print("ALL CASES PASSED")
