"""
Return per day on tied-up capital -- the number slow orders live by.

The maintainer, 2026-10-30, step 2 of his standing-order sketch: "Slow orders need
different metrics than flipping, because what matters is return per day
on tied-up capital rather than profit per trade... a 20% margin that
takes 30 days to fill can be worse than a 4% margin that cycles weekly."

Everything else on My Orders answers a question about ONE TRADE -- my
price, the competition, my breakeven. None of them know how long the ISK
has been standing still, so none of them can rank a slow book.

THE CASE THE WHOLE FEATURE EXISTS FOR is case 2: two orders where the
fatter margin is the worse order. If the ranking doesn't invert there,
the number is just profit wearing a different hat.

Prices are fixed by the fixture so every figure is checkable by hand.
"""
import re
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

JITA, FORGE, CHAR = 60003760, 10000002, 1001
FAT, THIN, QUIET = 8001, 8002, 8003

conn = db.get_connection()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
for type_id, name in [(FAT, "Fat Margin Widget"), (THIN, "Thin Margin Widget"),
                      (QUIET, "Barely Traded Widget")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))

# Daily history: FAT barely moves, THIN trades briskly, QUIET has none.
for day in range(30):
    date = (datetime.now(timezone.utc) - timedelta(days=day + 1)).strftime("%Y-%m-%d")
    for type_id, volume in ((FAT, 10), (THIN, 500)):
        conn.execute(
            "INSERT INTO market_history (region_id, type_id, date, average_price, "
            "highest_price, lowest_price, order_count, volume) "
            "VALUES (?, ?, ?, 100.0, 110.0, 90.0, 5, ?)", (FORGE, type_id, date, volume))
conn.execute("INSERT INTO market_history_sync (region_id, type_id, fetched_at) "
             "VALUES (?, ?, ?)", (FORGE, FAT, time.time()))
conn.execute("INSERT INTO market_history_sync (region_id, type_id, fetched_at) "
             "VALUES (?, ?, ?)", (FORGE, THIN, time.time()))
conn.commit()
conn.close()

import standing_orders

print("=" * 72)
print("1. The formula, by hand")
print("=" * 72)

# Buy at 100, sell at 120, 7.5% tax and 2.5% broker:
#   sell side 120 x (1 - 0.10) = 108
#   buy side  100 x (1 + 0.025) = 102.5
margin = standing_orders.net_margin_per_unit(
    100.0, 120.0, sales_tax=0.075, broker_fee=0.025)
assert abs(margin - 5.5) < 0.001, margin
print(f"   buy 100, sell 120 -> {margin:.2f}/unit after fees")

# The broker fee lands on BOTH sides, the sales tax only on the sale.
# Charging the tax twice, or the broker fee once, is the classic way to
# make a standing order look better than it is.
naive = 120.0 * (1 - 0.075 - 0.025) - 100.0
assert naive > margin, (
    "forgetting the broker fee on the buy side overstates the margin", naive, margin)
print(f"   (forgetting the buy-side broker fee would claim {naive:.2f})")

assert abs(standing_orders.fill_days(100, 50, share=0.2) - 10.25) < 0.001
print("   100 units, 50/day traded, 20% share -> 10 days, and a few hours for the first buyer")

# 10 ISK x 100 units = 1,000 on 10,000 of capital over 10 days = 1%/day.
assert abs(standing_orders.return_per_day(10.0, 100, 10_000.0, 10.0) - 0.01) < 1e-9
print("   1,000 earned on 10,000 over 10 days -> 1.00%/day")

print("=" * 72)
print("2. The fat margin is the WORSE order")
print("=" * 72)

# Both tie up the same capital and clear the same price. FAT earns 20%
# a unit but the item trades 10 a day; THIN earns 4% and trades 500.
share = 0.2
fat_margin = standing_orders.net_margin_per_unit(
    100.0, 125.0, sales_tax=0.0, broker_fee=0.0)        # +25/unit
thin_margin = standing_orders.net_margin_per_unit(
    100.0, 104.0, sales_tax=0.0, broker_fee=0.0)        # +4/unit
assert fat_margin > thin_margin * 5, (fat_margin, thin_margin)

fat_fill = standing_orders.fill_days(100, 10, share=share)      # 50 days
thin_fill = standing_orders.fill_days(100, 500, share=share)    # 1 day
fat_return = standing_orders.return_per_day(fat_margin, 100, 10_000.0, fat_fill)
thin_return = standing_orders.return_per_day(thin_margin, 100, 10_000.0, thin_fill)

print(f"   fat : +{fat_margin:.0f}/unit, fills in {fat_fill:.0f}d -> "
      f"{fat_return * 100:.2f}%/day")
print(f"   thin: +{thin_margin:.0f}/unit, fills in {thin_fill:.0f}d -> "
      f"{thin_return * 100:.2f}%/day")
assert thin_return > fat_return, (
    "this inversion IS the feature. Ranking on margin per trade puts the fat "
    "one first; ranking on what the capital earns per day puts it last, and "
    "the second is the one that pays", fat_return, thin_return)

print("=" * 72)
print("3. A real order, end to end")
print("=" * 72)

status = {"type_id": FAT, "region_id": FORGE, "location_id": JITA,
          "is_buy_order": False, "my_price": 125.0, "volume_remain": 100,
          "on_market_days": 12.0}
economics = standing_orders.order_economics(
    status, cost_basis_by_type={FAT: 100.0}, share=share)
assert abs(economics["daily_volume"] - 10.0) < 0.01, economics
assert abs(economics["fill_days"] - 50.25) < 0.01, economics
assert abs(economics["capital_locked"] - 10_000.0) < 0.01, (
    "a SELL order ties up what the stock COST, not what it is optimistically "
    "listed at -- listing high doesn't commit more ISK", economics)
assert economics["return_per_day"] is not None and economics["return_per_day"] > 0
print(f"   {economics['volume_remain']} units, {economics['daily_volume']:.0f}/day "
      f"traded -> fills in {economics['fill_days']:.0f}d, "
      f"{economics['return_per_day'] * 100:.2f}%/day on "
      f"{economics['capital_locked']:,.0f} ISK")

print("=" * 72)
print("4. Missing inputs are named, never filled in")
print("=" * 72)

no_history = standing_orders.order_economics(
    {"type_id": QUIET, "region_id": FORGE, "location_id": JITA,
     "is_buy_order": False, "my_price": 125.0, "volume_remain": 100},
    cost_basis_by_type={QUIET: 100.0}, share=share)
assert no_history["daily_volume"] is None and no_history["fill_days"] is None, no_history
assert no_history["return_per_day"] is None, (
    "an item nothing trades doesn't have a long fill time, it has an unknowable "
    "one. Substituting a big number would sort it as though it had been "
    "measured", no_history)
assert "no market history" in no_history["reason"], no_history["reason"]
print(f"   no history   -> \"{no_history['reason']}\"")

no_basis = standing_orders.order_economics(
    {"type_id": FAT, "region_id": FORGE, "location_id": JITA,
     "is_buy_order": False, "my_price": 125.0, "volume_remain": 100},
    cost_basis_by_type={}, share=share)
assert no_basis["margin_per_unit"] is None and no_basis["return_per_day"] is None
assert "cost basis" in no_basis["reason"], no_basis["reason"]
print(f"   no cost basis-> \"{no_basis['reason']}\"")

buy_side = standing_orders.order_economics(
    {"type_id": FAT, "region_id": FORGE, "location_id": JITA,
     "is_buy_order": True, "my_price": 100.0, "volume_remain": 100},
    cost_basis_by_type={}, share=share)
assert abs(buy_side["capital_locked"] - 10_000.0) < 0.01, (
    "a BUY order's capital is exact: the ISK committed to it", buy_side)
assert buy_side["return_per_day"] is None and "buy side" in buy_side["reason"], buy_side
print(f"   buy order    -> \"{buy_side['reason']}\"")

print("=" * 72)
print("5. The share setting is honoured and clamped")
print("=" * 72)

assert standing_orders.get_market_share() == standing_orders.DEFAULT_MARKET_SHARE == 0.20
standing_orders.set_market_share(0.5)
assert standing_orders.get_market_share() == 0.5
for bad in (0, -1, 2):
    standing_orders.set_market_share(bad)
    assert standing_orders.get_market_share() == standing_orders.DEFAULT_MARKET_SHARE, (
        "a share of zero divides by nothing and a share above 1 claims more than "
        "the whole market", bad, standing_orders.get_market_share())
standing_orders.set_market_share(0.2)

# Assuming the whole market is the flattering error -- it shortens every
# fill and inflates every return, worst on the thin items where an order
# really does sit for months.
optimistic = standing_orders.fill_days(100, 10, share=1.0)
conservative = standing_orders.fill_days(100, 10, share=0.2)
assert abs((conservative - 0.25) - (optimistic - 0.25) * 5) < 1e-9, (optimistic, conservative)
print(f"   100% share claims {optimistic:.0f}d; 20% share says {conservative:.0f}d")

print("=" * 72)
print("6. It reaches the My Orders page")
print("=" * 72)

conn = db.get_connection()
now_stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
conn.execute(
    "INSERT INTO character_orders (order_id, type_id, is_buy_order, price, "
    "volume_remain, issued, duration, location_id, region_id) "
    "VALUES (9301, ?, 0, 125.0, 100, ?, 90, ?, ?)",
    (FAT, now_stamp, JITA, FORGE))
# A buy order too: it can have no return per day, but it is holding real
# ISK for a real number of days and the page has to say so.
conn.execute(
    "INSERT INTO character_orders (order_id, type_id, is_buy_order, price, "
    "volume_remain, issued, duration, location_id, region_id) "
    "VALUES (9302, ?, 1, 90.0, 300, ?, 90, ?, ?)",
    (THIN, now_stamp, JITA, FORGE))
conn.commit()
conn.close()

import undercut_check
import report
undercut_check.get_order_book_for_check = lambda region_id, type_id: None
report.get_cost_basis_by_type = lambda: {FAT: 100.0}

import station_trading as st
st.peek_full_hub_caches = lambda: None
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0,
                                   "ttl_seconds": 300}
import app as flaskapp                  # before app_routes: they import `app`
import app_routes.settings_and_orders   # noqa: F401
import app_routes.character_data as cd
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
cd.top_up_sales_figures = lambda: None      # asks EVE, in the background
cd.get_or_refresh_character_data = lambda *a, **k: None
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()

flat = " ".join(client.get("/orders").get_data(as_text=True).split())
assert "Return/day" in flat, flat[:300]
assert "%/day" in flat, flat[flat.find("Fat Margin"):][:500]
assert "fills in ~50d" in flat, (
    "the fill estimate has to be beside the return -- a rate with no timescale "
    "is the thing this feature replaces", flat[flat.find("Fat Margin"):][:500])
assert "ISK tied up" in flat, flat[flat.find("Fat Margin"):][:500]
print("   the sell table shows return/day, fill time and capital tied up")

# The buy side. 300 units at 90 is 27,000 ISK committed; 500 traded a day
# at a 20% share clears it in ~3 days. Neither figure is a return, and
# both are the point: this is where the money is actually parked.
buy_row = flat[flat.find('data-side="buy"'):]
assert "Tied up" in buy_row, buy_row[:400]
assert "27,000 ISK" in buy_row, (
    "a buy order's capital is exact -- bid x volume -- and the page has to "
    "show it even though no return per day can be built from it", buy_row[:800])
assert "fills in ~3d" in buy_row, (
    "ISK committed with no timescale is half the answer", buy_row[:800])
print("   the buy table shows ISK committed and expected fill time")

# Past a year it only says so (2026-12-23). His own list read "142105d":
# an estimate from a share of what trades, printed as if it were counted.
words = flaskapp._format_days
assert [words(d, "short") for d in (0.4, 1, 90.4, 365, 366, 142105)] == ["<1d", "1d", "90d", "365d", ">1y", ">1y"]
assert [words(d, "about") for d in (0.4, 50, 9999)] == ["under a day", "~50d", "over a year"]
assert [words(d, "words") for d in (0.4, 1.2, 12, 9999)] == ["under a day", "1 day", "12 days", "over a year"]
assert [words(d) for d in (0.4, 12, 9999)] == ["under 1", "12", "over 365"]
conn = db.get_connection()
conn.execute("UPDATE character_orders SET volume_remain = 5000000")
conn.commit()
conn.close()
flat = " ".join(client.get("/orders").get_data(as_text=True).split())
assert ">&gt;1y</td>" in flat and "fills in over a year" in flat, flat[flat.find("Fat Margin"):][:900]
sorts = [float(n) for n in re.findall(r'<td class="muted spare" data-sort="([\d.]+)"', flat)]
assert len(set(sorts)) > 1 and min(sorts) > 365, ("still sorted by the real number", sorts)
print("   a fill time past a year says that, and still sorts by its own number")

print()
print("ALL CASES PASSED")
