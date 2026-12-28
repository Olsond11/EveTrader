"""
Finding slow orders worth standing -- step 3 of the maintainer's sketch, 2026-10-30.

"Discovery for slow orders: filters on spread after fees, mid-band daily
volume, few competing orders and price stability; rank by return per day,
show capital required."

THE CASE THE FEATURE EXISTS FOR is case 2, and it is the same shape as
step 2's: the item with the fattest spread is NOT the best candidate, and
if the ranking doesn't invert there then this is the Margin Trades table
with extra columns.

The other cases are about what gets thrown out. A screener is mostly its
rejections, and each filter here is given an item that trips it and only
it -- otherwise a filter can quietly stop working and the test still
passes because something else caught the same row.
"""
import statistics
import tempfile
import time
from datetime import datetime, timedelta, timezone

import test_support
test_support.install_stubs()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA, FORGE = 60003760, 10000002

# One item per outcome, so a failure names the filter that broke.
GOOD_SLOW = 9101      # thin spread, brisk turnover -- should WIN
FAT_SLOW = 9102       # fat spread, glacial turnover -- should LOSE
DEEP_BOOK = 9103      # forty orders a side -- and that is FINE
TOO_THIN = 9104       # nothing trades
TOO_BUSY = 9105       # the undercut war
JUMPY = 9106          # price all over the place
NO_HISTORY = 9107     # never synced
ABANDONED = 9109      # a spread so wide nobody is making a market in it
OVERSIZED = 9108      # too thin to absorb the budget in time

NAMES = {GOOD_SLOW: "Brisk Widget", FAT_SLOW: "Glacial Widget",
         DEEP_BOOK: "Deep Book Widget", TOO_THIN: "Dead Widget",
         ABANDONED: "Abandoned Widget",
         TOO_BUSY: "Bot Battleground", JUMPY: "Jumpy Widget",
         NO_HISTORY: "Unknown Widget", OVERSIZED: "Oversized Widget"}

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
for type_id, name in NAMES.items():
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))


def write_history(type_id, volume, prices=None, days=30):
    for day in range(days):
        date = (datetime.now(timezone.utc) - timedelta(days=day + 1)).strftime("%Y-%m-%d")
        price = 100.0 if prices is None else prices[day % len(prices)]
        conn.execute(
            "INSERT INTO market_history (region_id, type_id, date, average_price, "
            "highest_price, lowest_price, order_count, volume) VALUES (?,?,?,?,?,?,?,?)",
            (FORGE, type_id, date, price, price * 1.05, price * 0.95, 20, volume))
    conn.execute("INSERT INTO market_history_sync (region_id, type_id, fetched_at) "
                 "VALUES (?,?,?)", (FORGE, type_id, time.time()))


# Volumes chosen so the two survivors differ in CYCLE LENGTH, which is
# the thing return-per-day is supposed to weigh. Same price, same order
# size, so nothing but turnover and margin separates them.
write_history(GOOD_SLOW, 4000)
write_history(FAT_SLOW, 230)
write_history(DEEP_BOOK, 3000)
write_history(TOO_THIN, 2)
write_history(TOO_BUSY, 90_000)
# 180/day: a perfectly good spread on an item that simply cannot absorb
# this budget inside the fill window. It exists to prove the screen says
# so rather than shrinking the order until the item looks fine.
write_history(OVERSIZED, 180)
# A price that swings about 30% a day, every day: steady volume, useless
# spread -- whatever edge the book shows will have moved by the time the
# order fills.
write_history(JUMPY, 4000, prices=[100.0, 130.0, 100.0, 70.0, 100.0, 135.0, 95.0])
conn.commit()
conn.close()

import standing_orders
import station_trading


def book(buy_price, sell_price, order_count=3):
    return {"buy": [{"price": buy_price, "location_id": JITA}] * order_count,
            "sell": [{"price": sell_price, "location_id": JITA}] * order_count}


# Spreads chosen so FAT_SLOW looks much better than GOOD_SLOW on margin
# percent and much worse on return per day. That gap IS the feature.
STATION_CACHE = {
    GOOD_SLOW: book(100.0, 120.0),      # ~5% after fees, 4,000 units/day
    FAT_SLOW: book(100.0, 160.0),       # ~41% after fees, 230 units/day
    DEEP_BOOK: book(100.0, 118.0, order_count=40),  # thinner spread, deepest book
    TOO_THIN: book(100.0, 120.0),
    TOO_BUSY: book(100.0, 120.0),
    JUMPY: book(100.0, 120.0),
    NO_HISTORY: book(100.0, 120.0),
    OVERSIZED: book(100.0, 125.0),
    ABANDONED: book(100.0, 900.0),
}

station_trading._verify_hub_station = lambda hub_name: None
station_trading.HUB_STATIONS = dict(station_trading.HUB_STATIONS, Jita=JITA)
station_trading.orders_at = lambda hub_name: STATION_CACHE
station_trading._add_item_names = lambda rows: [
    r.update({"name": NAMES[r["type_id"]]}) for r in rows]

import arbitrage_calculator
arbitrage_calculator.get_effective_fee_components = lambda location_id=None: (0.075, 0.025, "test")

print("=" * 72)
print("1. Price stability knows the difference between calm and unmeasured")
print("=" * 72)

steady = [{"average": 100.0} for _ in range(30)]
vol, measured = standing_orders.price_stability(steady)
assert measured and vol == 0.0, (vol, measured)
print(f"   30 flat days   -> {vol:.1f}% and MEASURED")

vol, measured = standing_orders.price_stability([{"average": 100.0}] * 3)
assert not measured and vol is None, (vol, measured)
print("   3 days         -> unknown, NOT 'stable'")

# The trap this guards: market_volatility returns 0.0 for both, and 0.0
# sails through any "is it calm enough" test.
import market_volatility
assert market_volatility._recent_volatility_pct([{"average": 100.0}] * 3) == 0.0, (
    "if this ever stops returning 0.0 for too-little-data, the guard above "
    "can be simplified -- until then it is load-bearing")
print("   (the underlying function reports both as 0.0 -- hence the flag)")

print("=" * 72)
print("2. The fat spread is the WORSE candidate")
print("=" * 72)

# The budget is "how much ISK would I park in ONE item", not a whole
# wallet -- it is what sets the order size, and therefore the cycle.
out = standing_orders.find_standing_candidates(
    "Jita", isk_budget=100_000, share=0.2, sync_history=False)
by_name = {r["name"]: r for r in out["results"]}
assert "Brisk Widget" in by_name and "Glacial Widget" in by_name, by_name.keys()
brisk, glacial = by_name["Brisk Widget"], by_name["Glacial Widget"]

assert glacial["margin_pct"] > brisk["margin_pct"], (
    "the fixture is pointless unless the glacial item looks better on margin",
    glacial["margin_pct"], brisk["margin_pct"])
assert brisk["return_per_day"] > glacial["return_per_day"], (
    "return per day has to invert the margin ranking -- otherwise this screen "
    "is Margin Trades with extra columns", brisk, glacial)
assert out["results"][0]["name"] == "Brisk Widget", (
    "and the table has to be SORTED on it", [r["name"] for r in out["results"]])
print(f"   glacial: {glacial['margin_pct']*100:5.1f}% margin, "
      f"{glacial['cycle_days']:5.1f}d cycle -> {glacial['return_per_day']*100:.3f}%/day")
print(f"   brisk  : {brisk['margin_pct']*100:5.1f}% margin, "
      f"{brisk['cycle_days']:5.1f}d cycle -> {brisk['return_per_day']*100:.3f}%/day")
print(f"   ranked first: {out['results'][0]['name']}")

print("=" * 72)
print("3. The cycle counts BOTH fills")
print("=" * 72)

one_side = standing_orders.fill_days(brisk["max_units"], brisk["avg_daily_volume"], share=0.2)
assert abs(brisk["cycle_days"] - one_side * 2) < 0.001, (
    "the buy has to fill before the sell can -- charging one fill halves every "
    "cycle and doubles every return", brisk["cycle_days"], one_side)
print(f"   {brisk['max_units']} units at {brisk['avg_daily_volume']:.0f}/day: "
      f"{one_side:.1f}d one side, {brisk['cycle_days']:.1f}d round trip")

print("=" * 72)
print("4. Each filter rejects its own item, and says so")
print("=" * 72)

kept = set(by_name)
for name in ("Dead Widget", "Bot Battleground", "Jumpy Widget",
             "Unknown Widget", "Abandoned Widget"):
    assert name not in kept, (name, "should not have survived", kept)
for key in ("implausible", "too_thin", "too_busy", "too_jumpy", "not_checked"):
    assert out["rejected"].get(key), (
        f"{key} has to be COUNTED, not just dropped -- a screener that only "
        f"shows survivors can't tell 'nothing qualifies' from 'filters too "
        f"tight'", out["rejected"])
    print(f"   {key:<18} {out['rejected'][key]}")

# The crowded item is rejected for FREE, before any history is read --
# an ESI call spent to reject something the order book already disproved
# is a wasted call.
# The abandoned book is rejected for FREE, before any history is read --
# an ESI call spent to reject something the order book already disproves
# is a wasted call.
assert out["candidates_total"] == len(STATION_CACHE), out["candidates_total"]
assert out["in_band_total"] == len(STATION_CACHE) - 1, (
    "the abandoned book should have been dropped before the pool was cut",
    out["in_band_total"])
assert out["pool_checked"] == len(STATION_CACHE) - 1, out["pool_checked"]
print(f"   {out['candidates_total']} spreads, {out['in_band_total']} plausible, "
      f"{out['pool_checked']} measured (the abandoned book cost no lookup)")

print("=" * 72)
print("4b. A deep book is not a disqualifier, and is what the pool prefers")
print("=" * 72)

# The maintainer, 2026-10-30, after the first live Jita run threw out 4,850 of
# 5,000 spreads on an order-count cap: "They did increase fees awhile
# back to help avoid it as much... I will be adjusting orders as needed,
# manually." At a hub, forty orders a side is what a traded item looks
# like.
assert "Deep Book Widget" in by_name, (
    "rejecting an item for having a deep book deletes every liquid item at a "
    "hub and keeps the forgotten ones -- which is exactly what the first "
    "version did on real data", kept)
print(f"   40 orders a side survives: "
      f"{by_name['Deep Book Widget']['return_per_day'] * 100:.2f}%/day")

# And when the pool has to be cut, depth is what decides. Ranking by
# total profit at full budget sends every ESI call to the cheapest items
# with the silliest margins, which is how 146 of 150 lookups came back
# "too thin".
narrow = standing_orders.find_standing_candidates(
    "Jita", isk_budget=100_000, share=0.2, sync_history=False, pool_size=1)
assert narrow["pool_checked"] == 1, narrow["pool_checked"]
assert narrow["results"] and narrow["results"][0]["name"] == "Deep Book Widget", (
    "the single lookup has to go to the deepest book on the list, not to "
    "whichever item's margin times budget is the biggest number",
    [r["name"] for r in narrow["results"]], narrow["rejected"])
print("   with room for one lookup, it spends it on the deepest book")

print("=" * 72)
print("4c. An item that can't absorb the budget is rejected, not shrunk")
print("=" * 72)

assert "Oversized Widget" not in by_name, (
    "a good spread on an item too thin to take this much ISK must NOT be "
    "quietly resized until it fits -- that turns 'this item can't take your "
    "money' into a flattering row", by_name.get("Oversized Widget"))
assert out["rejected"]["too_slow"], out["rejected"]
oversized_cycle = standing_orders._round_trip_days(999, 180, share=0.2)
assert oversized_cycle > standing_orders.SLOW_MAX_FILL_DAYS, oversized_cycle
print(f"   999 units at 180/day would take {oversized_cycle:.0f}d "
      f"-> rejected, counted as too slow")

# And the cycles of the rows that DID survive have to actually differ.
# If they were all the same, return-per-day would be margin divided by a
# constant and this screen would be the margin table in a hat.
cycles = {r["name"]: round(r["cycle_days"], 1) for r in out["results"]}
assert len(set(cycles.values())) == len(cycles), (
    "identical cycles across every row means the order size is tracking "
    "volume, which cancels out and collapses the ranking back to margin",
    cycles)
print(f"   surviving cycles all differ: {cycles}")

print("=" * 72)
print("5. Capital required is the buy side, times the units")
print("=" * 72)

assert abs(brisk["total_capital_required"]
           - brisk["my_buy_price"] * brisk["max_units"]) < 0.01, brisk
assert brisk["total_capital_required"] <= 100_000, (
    "and it must respect the budget", brisk["total_capital_required"])
print(f"   {brisk['max_units']} units x {brisk['my_buy_price']:,.2f} = "
      f"{brisk['total_capital_required']:,.0f} ISK")

print("=" * 72)
print("6. The spread arithmetic has exactly one copy")
print("=" * 72)

source = open(station_trading.__file__, encoding="utf-8").read()
assert source.count("net_profit_per_unit = my_sell_price - my_buy_price") == 1, (
    "two copies of the fee formula is how the shopping list and the plan's "
    "material list drifted apart -- if this fires, one of them was pasted")
assert "spread_candidates(" in source
print("   scan_margin_trades and the standing screen share spread_candidates()")

print("=" * 72)
print("7. It reaches the Station Trading page")
print("=" * 72)

import app as flaskapp
import app_routes.station_trading_routes  # noqa: F401
flaskapp.app.config["TESTING"] = True
flaskapp.LAST_STATION_SCAN_PARAMS["hub_name"] = "Jita"
results = {
    "margin": {"results": [], "total_found": 0, "fee_rate_source": "skills"},
    "flips": {"results": [], "total_found": 0},
    "haul": {"results": [], "total_found": 0},
    "standing": out,
}
with flaskapp.STATION_SCAN_JOB._lock:
    flaskapp.STATION_SCAN_JOB._result = results

client = flaskapp.app.test_client()
flat = " ".join(client.get("/station-trading").get_data(as_text=True).split())

assert 'data-pane="standing"' in flat and 'id="pane-standing"' in flat, flat[:400]
assert "Return/day" in flat
assert "Brisk Widget" in flat
row = flat[flat.index("Brisk Widget"):][:900]
assert f'{brisk["return_per_day"] * 100:.2f}%' in row, row
assert "Look for these too" in flat and 'name="include_standing"' in flat, "the off switch has to be reachable"
# The rejection tally: the half of a screener that tells you whether to
# loosen the filters.
assert "Left out:" in flat and "with a gap too wide to be real" in flat, flat[flat.find("Left out"):][:300]
print("   table, ranking column, off switch and rejection tally all render")

print()
print("ALL CASES PASSED")
