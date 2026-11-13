"""
Repricing costs money, and the return figures have to say so.

The maintainer, 2026-10-30: "The cost of reposting orders will add up pretty
quick. I will be adjusting orders as needed, manually."

Everything the standing-order work computed before this assumed you post
an order once and wait. You don't. An order on a contested item gets
repriced repeatedly over a cycle that can run forty days, EVE charges a
broker fee every time, and a return-per-day figure that ignores those
fees is not conservative -- it is wrong in the direction that makes
every order look better than it is.

THE RATE IS MEASURED. It comes out of his own order_change_log rather
than a plausible-sounding constant, which matters because a guessed
reprice count would be indistinguishable from a real one on screen.

Case 2 is the one that keeps the rest honest: with too little log to
measure, the answer is "unknown" and the cost is excluded and SAID to
be excluded -- never defaulted to zero, which would quietly improve
every figure on the page on exactly the items we know least about.
"""
import tempfile
import time
from datetime import datetime, timedelta, timezone

import test_support
test_support.install_stubs()
# No ESI from the suite -- see test_support.block_location_lookups.
test_support.block_location_lookups()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA, FORGE = 60003760, 10000002
BUSY, CALM = 7001, 7002

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
for type_id, name in [(BUSY, "Constantly Undercut Widget"), (CALM, "Quiet Widget")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))


def log_price_change(type_id, order_id, days_ago):
    stamp = (datetime.now(timezone.utc) - timedelta(days=days_ago)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        "INSERT INTO order_change_log (order_id, type_id, detected_at, old_price, "
        "new_price) VALUES (?,?,?,?,?)", (order_id, type_id, stamp, 101.0, 100.0))


# BUSY: 2 orders, 40 price changes each, over a 20-day window.
#   (40 + 40) / 2 orders / 20 days = 2.0 reprices per order per day.
for order_id in (8001, 8002):
    for i in range(40):
        log_price_change(BUSY, order_id, 20 - (i * 20 / 39))
# CALM: 1 order, 10 changes over the same 20 days -> 0.5/day.
for i in range(10):
    log_price_change(CALM, 8003, 20 - (i * 20 / 9))
conn.commit()
conn.close()

import standing_orders
import arbitrage_calculator

arbitrage_calculator.get_relist_discount = lambda character_id=None: (0.5, "test")
arbitrage_calculator.get_broker_fee_rate_for = lambda location_id=None, skill_broker_rate=None: {
    "rate": 0.02, "source": "test", "owner_rate": None, "surcharge": 0.0}

print("=" * 72)
print("1. The rate comes out of the log, per order per day")
print("=" * 72)

rate, source = standing_orders.reprice_rate(BUSY)
assert source == "item", source
assert abs(rate - 2.0) < 0.05, (
    "80 changes across 2 orders over 20 days is 2.0 per order per day -- "
    "dividing by orders matters, or holding one order looks as expensive as "
    "holding five", rate)
print(f"   {source:<8} 80 changes / 2 orders / 20 days -> {rate:.2f} per order per day")

calm_rate, calm_source = standing_orders.reprice_rate(CALM)
assert abs(calm_rate - 0.5) < 0.05, calm_rate
print(f"   {calm_source:<8} 10 changes / 1 order  / 20 days -> {calm_rate:.2f}")

assert calm_rate < rate, "the quiet item has to come out cheaper to hold"

print("=" * 72)
print("2. An item with no log of its own falls back, and says so")
print("=" * 72)

unknown_rate, unknown_source = standing_orders.reprice_rate(999999)
assert unknown_source == "overall", (
    "an item he has never repriced should fall back to his overall rate, not "
    "report zero -- zero is the one answer that is certainly wrong",
    unknown_rate, unknown_source)
assert unknown_rate and unknown_rate > 0, unknown_rate
print(f"   unknown item -> {unknown_source} rate {unknown_rate:.2f}/day")

print("=" * 72)
print("3. Too little history is UNKNOWN, never zero")
print("=" * 72)

empty = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
empty.close()
real_path = db.DB_PATH
db.DB_PATH = empty.name
db.run_schema_migrations()
rate_none, source_none = standing_orders.reprice_rate(BUSY)
assert rate_none is None and source_none is None, (rate_none, source_none)
assert standing_orders.reprice_drag(1_000_000, 30, type_id=BUSY) is None, (
    "with no rate there is no drag figure -- and the caller must get None so "
    "it can SAY the cost is excluded, rather than a 0.0 it would silently add")
print("   no change log -> rate None, drag None (not 0.0)")

# A log too short to mean anything is the same answer.
short = db.get_connection()
short.execute("INSERT INTO items (type_id, name) VALUES (?, ?)",
              (BUSY, "Constantly Undercut Widget"))
for i in range(5):
    stamp = (datetime.now(timezone.utc) - timedelta(days=2 - (i * 0.4))).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    short.execute("INSERT INTO order_change_log (order_id, type_id, detected_at, "
                  "old_price, new_price) VALUES (?,?,?,?,?)", (9, BUSY, stamp, 2.0, 1.0))
short.commit()
short.close()
assert standing_orders.reprice_rate(BUSY) == (None, None), (
    f"under {standing_orders.MIN_REPRICE_HISTORY_DAYS} days of log there is no "
    "rate to claim", standing_orders.reprice_rate(BUSY))
print(f"   {standing_orders.MIN_REPRICE_HISTORY_DAYS:.0f}-day floor respected: "
      "2 days of log is still unknown")
db.DB_PATH = real_path

print("=" * 72)
print("4. The fee is EVE's relist formula, not a second copy of it")
print("=" * 72)

drag = standing_orders.reprice_drag(1_000_000, 30, type_id=BUSY, location_id=JITA)
expected_each = arbitrage_calculator.relist_fee(1_000_000, 1_000_000, 0.02, 0.5)
assert abs(drag["fee_each"] - expected_each) < 0.001, (drag, expected_each)
assert abs(drag["expected"] - 2.0 * 30) < 1.0, (
    "2 reprices a day over 30 days is 60 of them", drag)
assert abs(drag["total"] - expected_each * drag["expected"]) < 0.01, drag
print(f"   {drag['expected']:.0f} reprices x {drag['fee_each']:,.0f} ISK = "
      f"{drag['total']:,.0f} ISK over 30 days")

print("=" * 72)
print("5. It comes off the return, and it is not a rounding error")
print("=" * 72)

# 30 days of history so the fill time is knowable.
hist = db.get_connection()
for day in range(30):
    date = (datetime.now(timezone.utc) - timedelta(days=day + 1)).strftime("%Y-%m-%d")
    for type_id in (BUSY, CALM):
        hist.execute(
            "INSERT INTO market_history (region_id, type_id, date, average_price, "
            "highest_price, lowest_price, order_count, volume) VALUES (?,?,?,?,?,?,?,?)",
            (FORGE, type_id, date, 1000.0, 1050.0, 950.0, 20, 500))
for type_id in (BUSY, CALM):
    hist.execute("INSERT INTO market_history_sync (region_id, type_id, fetched_at) "
                 "VALUES (?,?,?)", (FORGE, type_id, time.time()))
hist.commit()
hist.close()

status = {"type_id": BUSY, "region_id": FORGE, "location_id": JITA,
          "is_buy_order": False, "my_price": 1200.0, "volume_remain": 500}
with_drag = standing_orders.order_economics(
    status, cost_basis_by_type={BUSY: 1000.0}, share=0.2)

assert with_drag["reprice_drag"] is not None, with_drag
assert with_drag["margin_after_reprices"] < with_drag["margin_per_unit"], (
    "the fee has to come off the margin", with_drag)

# What the figure would have been without the correction -- the number
# the page showed before today.
naive = standing_orders.return_per_day(
    with_drag["margin_per_unit"], 500, with_drag["capital_locked"],
    with_drag["fill_days"])
assert with_drag["return_per_day"] < naive, (with_drag["return_per_day"], naive)
shortfall = (naive - with_drag["return_per_day"]) / naive
assert shortfall > 0.05, (
    "if accounting for repricing moves the number by less than 5% on an item "
    "repriced twice a day, something is not being charged", shortfall)
print(f"   before: {naive * 100:.3f}%/day")
print(f"   after : {with_drag['return_per_day'] * 100:.3f}%/day "
      f"({shortfall * 100:.0f}% lower, {with_drag['reprice_drag']['expected']:.0f} reprices)")

# And the quiet item, same trade, must be cheaper to hold.
calm_status = dict(status, type_id=CALM)
calm_econ = standing_orders.order_economics(
    calm_status, cost_basis_by_type={CALM: 1000.0}, share=0.2)
assert calm_econ["return_per_day"] > with_drag["return_per_day"], (
    "the item he reprices four times as often has to come out worse on an "
    "otherwise identical trade -- that is the entire point of measuring it",
    calm_econ["return_per_day"], with_drag["return_per_day"])
print(f"   same trade on the quiet item: {calm_econ['return_per_day'] * 100:.3f}%/day")

print("=" * 72)
print("6. The page says the reprices are in there")
print("=" * 72)

conn = db.get_connection()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, "
             "added_at) VALUES (1001, 'Pilot Alpha', 1, 1, ?)", (time.time(),))
now_stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
conn.execute(
    "INSERT INTO character_orders (order_id, type_id, is_buy_order, price, "
    "volume_remain, issued, duration, location_id, region_id) "
    "VALUES (9401, ?, 0, 1200.0, 500, ?, 90, ?, ?)", (BUSY, now_stamp, JITA, FORGE))
conn.commit()
conn.close()

import undercut_check
import report
undercut_check.get_order_book_for_check = lambda region_id, type_id: None
report.get_cost_basis_by_type = lambda: {BUSY: 1000.0}

import station_trading as st
st.peek_full_hub_caches = lambda: None
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0,
                                   "ttl_seconds": 300}
import app as flaskapp
import app_routes.settings_and_orders  # noqa: F401
import app_routes.character_data as cd
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
cd.get_or_refresh_character_data = lambda *a, **k: None
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()
flat = " ".join(client.get("/orders").get_data(as_text=True).split())

assert "reprice" in flat, flat[flat.find("Constantly"):][:600]
assert "after ~" in flat, (
    "the reprice count has to be ON the row, not only in a tooltip -- a "
    "return figure that silently includes a deduction is how a number stops "
    "being checkable", flat[flat.find("Constantly"):][:600])
print("   My Orders shows the reprice count beside the return")

print()
print("ALL CASES PASSED")
