"""
What the capital actually earned -- step 5, 2026-10-30.

Every return-per-day figure built in steps 2 to 4 is a projection, and
it rests on four estimates: market share, fill time, reprice rate,
cycle length. None of them had any feedback loop at all. This closes it
from the flips table, where nothing is assumed because it already
happened.

CASE 1 IS THE ONE THAT MATTERS. The realized return is total net profit
over total ISK-days -- a ratio of sums. It is NOT the average of each
flip's own rate, and the difference is not academic: a 200 ISK profit
held for half a day is a gigantic daily percentage on almost no money,
and a mean would let it drown out a month-long hold of a hundred times
the capital. The fixture is built so the two methods give wildly
different answers, and the test fails if the wrong one is used.
"""
import tempfile

import test_support
test_support.install_stubs()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA = 60003760
BIG, TINY, INSTANT, MIXED = 5101, 5102, 5103, 5104

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
for type_id, name in [(BIG, "Slow Big Widget"), (TINY, "Fast Tiny Widget"),
                      (INSTANT, "Same Minute Widget"), (MIXED, "Mixed Widget")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))

_txn = [0]


def trade(type_id, quantity, unit_price, date, is_buy):
    _txn[0] += 1
    conn.execute(
        "INSERT INTO transactions (transaction_id, date, type_id, quantity, "
        "unit_price, is_buy, location_id) VALUES (?,?,?,?,?,?,?)",
        (_txn[0], date, type_id, quantity, unit_price, 1 if is_buy else 0, JITA))
    return _txn[0]


def flip(type_id, quantity, buy_price, sell_price, bought, sold):
    buy_id = trade(type_id, quantity, buy_price, bought, True)
    sell_id = trade(type_id, quantity, sell_price, sold, False)
    net = (sell_price - buy_price) * quantity
    conn.execute(
        "INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, "
        "quantity, gross_profit, fees_total, net_profit, closed_date) "
        "VALUES (?,?,?,?,?,0.0,?,?)",
        (type_id, buy_id, sell_id, quantity, net, net, sold))


# BIG: 1,000,000 ISK committed for 100 days, earning 100,000.
#   ISK-days 100,000,000; return 0.001/day = 0.100%/day
flip(BIG, 1000, 1000.0, 1100.0, "2026-01-01T00:00:00Z", "2026-04-11T00:00:00Z")

# TINY: 100 ISK committed for half a day, earning 200.
#   ISK-days 50; its OWN rate is 400%/day -- four thousand times BIG's.
#   A mean of per-flip rates would be dominated by this one entirely.
flip(TINY, 1, 100.0, 300.0, "2026-02-01T00:00:00Z", "2026-02-01T12:00:00Z")

# INSTANT: bought and sold inside the same minute.
flip(INSTANT, 50, 500.0, 520.0, "2026-03-01T09:00:00Z", "2026-03-01T09:00:00Z")

# MIXED is the one that catches a numerator including instant profit:
# one slow flip (1,000,000 ISK for 10 days, earning 10,000) and one
# same-minute flip earning five times as much on no capital-time at all.
#   honest rate   10,000 / 10,000,000 = 0.100%/day
#   with instant  60,000 / 10,000,000 = 0.600%/day -- six times flattered
flip(MIXED, 1000, 1000.0, 1010.0, "2026-05-01T00:00:00Z", "2026-05-11T00:00:00Z")
flip(MIXED, 100, 1000.0, 1500.0, "2026-05-02T09:00:00Z", "2026-05-02T09:00:00Z")
conn.commit()
conn.close()

import report
import standing_orders

print("=" * 72)
print("1. Ratio of sums, not mean of ratios")
print("=" * 72)

rows = standing_orders.realized_return_by_type()
by_name = {r["name"]: r for r in rows}
total = standing_orders.realized_portfolio_return(rows)

big, tiny = by_name["Slow Big Widget"], by_name["Fast Tiny Widget"]
assert abs(big["isk_days"] - 100_000_000) < 1, big
assert abs(tiny["isk_days"] - 50) < 0.1, tiny

mean_of_rates = (big["return_per_day"] + tiny["return_per_day"]) / 2
assert total["return_per_day"] < mean_of_rates / 100, (
    "averaging the two per-flip rates hands the answer to a trade that "
    "committed 100 ISK for half a day. The portfolio figure has to be "
    "total profit over total ISK-days",
    total["return_per_day"], mean_of_rates)
# Every rated flip's profit over every rated flip's ISK-days: BIG,
# TINY and MIXED's slow leg. The instant flips contribute to neither.
expected = (100_000 + 200 + 10_000) / (100_000_000 + 50 + 10_000_000)
assert abs(total["return_per_day"] - expected) < 1e-9, (
    total["return_per_day"], expected)
print(f"   big   : {big['return_per_day'] * 100:8.3f}%/day on "
      f"{big['isk_days']:,.0f} ISK-days")
print(f"   tiny  : {tiny['return_per_day'] * 100:8.3f}%/day on "
      f"{tiny['isk_days']:,.0f} ISK-days")
print(f"   mean of those two would claim {mean_of_rates * 100:,.1f}%/day")
print(f"   the honest portfolio figure is {total['return_per_day'] * 100:.3f}%/day")

print("=" * 72)
print("2. A same-minute flip is counted, not divided by zero")
print("=" * 72)

instant = by_name["Same Minute Widget"]
assert instant["flips"] == 1 and instant["instant_flips"] == 1, instant
assert instant["isk_days"] == 0, instant
assert instant["return_per_day"] is None, (
    "an item whose every trade was instant has no slow-order return -- which "
    "is a different claim from 'it returned nothing', and very different "
    "from the thousands-of-percent a near-zero denominator would produce",
    instant)
assert total["instant_flips"] == 2, total
print("   counted as an instant flip, rate reported as not measurable")

# An item with BOTH kinds is where a sloppy numerator actually shows.
mixed = by_name["Mixed Widget"]
assert mixed["flips"] == 2 and mixed["instant_flips"] == 1, mixed
assert abs(mixed["isk_days"] - 10_000_000) < 1, mixed
naive = mixed["net_profit"] / mixed["isk_days"]
assert abs(mixed["return_per_day"] - 0.001) < 1e-6, (
    "the rate must use only the profit earned over measured ISK-days",
    mixed["return_per_day"])
assert naive > mixed["return_per_day"] * 5, (
    "leaving the instant flip's profit in the numerator while its zero "
    "ISK-days stay out of the denominator inflates the rate by exactly the "
    "money made fastest", naive, mixed["return_per_day"])
print(f"   mixed item: {mixed['return_per_day'] * 100:.3f}%/day, not the "
      f"{naive * 100:.3f}%/day a shared numerator would claim")

print("=" * 72)
print("3. Hold time is real elapsed time, both ends")
print("=" * 72)

assert abs(big["avg_hold_days"] - 100.0) < 0.1, big["avg_hold_days"]
assert abs(tiny["avg_hold_days"] - 0.5) < 0.01, tiny["avg_hold_days"]
print(f"   big held {big['avg_hold_days']:.0f}d, tiny held "
      f"{tiny['avg_hold_days']:.1f}d -- from the buy and sell transactions")

print("=" * 72)
print("4. Net profit is the fee-attributed figure, not the raw flips row")
print("=" * 72)

calls = []
real_getter = report.get_net_profit_by_type
def spy(since=None):
    calls.append(since)
    return real_getter(since=since)
report.get_net_profit_by_type = spy
standing_orders.realized_return_by_type(since="2026-01-01T00:00:00Z")
assert calls == ["2026-01-01T00:00:00Z"], (
    "the window has to be passed through, or this table and Profit by Item "
    "end up describing different periods", calls)
report.get_net_profit_by_type = real_getter

# And the shared path really is shared: both views come off the same rows.
by_item = {name: net for name, _q, _g, _t, _f, net in report.get_profit_by_item()}
assert abs(by_item["Slow Big Widget"] - big["net_profit"]) < 0.01, (
    "the two tables on the page must agree about an item's net profit",
    by_item["Slow Big Widget"], big["net_profit"])
print("   same net profit as Profit by Item, same window")

print("=" * 72)
print("5. The window actually filters")
print("=" * 72)

# The window is on closed_date -- when the profit was realized -- so a
# flip that was BOUGHT in January but sold in April belongs to April.
late = standing_orders.realized_return_by_type(since="2026-03-01T00:00:00Z")
late_names = {r["name"] for r in late}
assert "Fast Tiny Widget" not in late_names, (
    "a flip closed on 1 February is outside a March-onward window", late_names)
assert "Slow Big Widget" in late_names, (
    "and one closed in April is inside it, even though its buy was in "
    "January -- the profit was realized when it sold", late_names)
print(f"   since 2026-03-01 -> {sorted(late_names)}")

print("=" * 72)
print("6. It renders on the Report page")
print("=" * 72)

import station_trading as st
st.peek_full_hub_caches = lambda: None
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0,
                                   "ttl_seconds": 300}
import app as flaskapp
import app_routes.report_and_holdings  # noqa: F401
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
import app_routes.character_data as cd
cd.get_or_refresh_character_data = lambda *a, **k: None
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()
flat = " ".join(client.get("/").get_data(as_text=True).split())

assert "Realized Return per Day" in flat, flat[:400]
# The denominator has to be a COLUMN, not just a word in the explainer:
# a return figure whose divisor isn't shown can't be checked.
assert "100,000,000" in flat, (
    "the ISK-days column has to render its values", 
    flat[flat.find("Realized Return"):][:900])
assert "Slow Big Widget" in flat
assert "%/day" in flat, flat[flat.find("Realized Return"):][:900]
# A row whose Net Profit and ISK-days don't reconcile to its own
# Return/day has to say why on the row, or the table looks like it
# cannot do arithmetic.
assert "excluded from Return/day" in flat, (
    "a row with instant flips shows a net profit the rate column did not "
    "use -- that split has to be stated where it can be seen",
    flat[flat.find("Mixed Widget"):][:600])
assert "instant" in flat, (
    "the instant flips have to be visible, or an item vanishing from the "
    "rate column looks like a bug", flat[flat.find("Realized Return"):][:1200])
print("   the table, the ISK-days denominator and the instant count all render")

print()
print("ALL CASES PASSED")
