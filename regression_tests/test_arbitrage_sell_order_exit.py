"""
Sell-order exit, ISK budget and time-to-sell for the hub scanner
(the maintainer, 2026-10-05: "I would like to revisit the arbitrage page. This
doesn't seem to be as useful as I was hoping for" -- then, decisively,
"I haven't been hauling, because I have not found the arbitrage page very
useful").

WHY THE PAGE HAD NOTHING TO SHOW. The scanner modelled exactly one exit:
dump the cargo into whatever BUY orders already rest at the destination.
That is the worst price in that market. It means a route can only surface
when the gap BETWEEN two hubs exceeds the destination's own entire
bid-ask spread -- you buy at the ask and sell at the bid, and the spread
eats the trade. The haul people actually fly is the other one: buy at the
origin's ask, carry it, and LIST it at the destination, which is what
captures the regional premium. That exit didn't exist.

The first case below is the whole argument in one assertion: an identical
order book, profitable when listed, invisible when dumped.

Covers:
  - a route that only exists for a sell-order exit;
  - the listing price is a touch under the destination's best ask, and
    the quantity is NOT capped by the destination's buy-order depth
    (you're adding supply, not consuming it);
  - a broker fee is charged on a sell-order exit and NOT on an instant
    one, because only an order left on the book pays one;
  - an ISK budget sizes the trade down by WALKING the book, not by
    dividing by the cheapest price;
  - capital_required is reported, so the page can say what a trade costs;
  - a trade is SIZED to what the destination actually trades, and
    re-priced at that size rather than scaled down from a bigger one;
  - an item the destination trades none of is dropped, while a row whose
    volume lookup merely FAILED is left alone.
"""
import tempfile

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import arbitrage_calculator as ac

TYPE_ID = 34
VOLUME = 1.0
ac.get_item_volume = lambda type_id: VOLUME

JITA, DODIXIE = 60003760, 60011866
TAX, BROKER = 0.05, 0.02

# Origin asks 1,000. The destination BIDS 1,000 -- no instant trade there
# at all -- while its ASK sits at 1,400. That 40% regional premium is the
# entire reason anyone hauls, and dumping into the bid throws all of it away.
origin_sell = [{"price": 1000.0, "volume_remain": 500, "location_id": JITA}]
dest_buy = [{"price": 1000.0, "volume_remain": 500, "location_id": DODIXIE}]
dest_sell = [{"price": 1400.0, "volume_remain": 20, "location_id": DODIXIE}]

common = dict(cargo_m3=100, fee_rate=TAX, min_profit_margin=0.0, min_fill_value_isk=0.0)

print("=" * 72)
print("The route that only exists when you LIST it")
print("=" * 72)

instant = ac.calculate_arbitrage_from_cache(
    TYPE_ID, origin_sell, dest_buy, exit_mode=ac.EXIT_INSTANT, **common)
listed = ac.calculate_arbitrage_from_cache(
    TYPE_ID, origin_sell, dest_buy, dest_sell_orders=dest_sell,
    exit_mode=ac.EXIT_SELL_ORDER, broker_fee_rate=BROKER, **common)

assert instant is None, (
    f"expected NO instant route: buying at the origin's 1,000 ask and dumping into the destination's "
    f"1,000 bid loses money once sales tax lands. Got {instant}."
)
assert listed is not None, (
    "a 40% regional premium produced no route even with a sell-order exit -- this is the case the whole "
    "change exists for."
)
print(f"   instant exit: no route.  sell-order exit: {listed['max_units']} units, "
      f"net {listed['net_profit']:,.2f} ({listed['profit_margin'] * 100:.1f}%)")

print("=" * 72)
print("Priced just under the best ask, and not capped by the buy book")
print("=" * 72)

expected_price = 1399.0         # one price step under 1,400
assert abs(listed["sell_unit_price"] - expected_price) < 1e-9, (
    f"listed at {listed['sell_unit_price']}, expected a touch under the 1,400 best ask ({expected_price})"
)
assert abs(listed["gross_revenue"] - listed["max_units"] * expected_price) < 1e-6
# 100 m3 of cargo at 1 m3/unit, and the origin has 500 on offer.
assert listed["max_units"] == 100, (
    f"expected the cargo hold (100 units) to be the binding cap, got {listed['max_units']}"
)
# The destination's SELL book holds only 20 units. That must not cap
# anything -- you are not buying those, you are listing beneath them.
assert listed["max_units"] > len(dest_sell) * 20, "the destination's own ask depth wrongly capped the trade"
print(f"   {listed['max_units']} units listed at {listed['sell_unit_price']:,.2f} "
      f"(best ask 1,400.00, destination ask depth only 20)")

print("=" * 72)
print("Broker fee on a listed order, none on an instant fill")
print("=" * 72)

assert abs(listed["estimated_fees"] - listed["gross_revenue"] * (TAX + BROKER)) < 1e-6, (
    f"sell-order fees were {listed['estimated_fees']:,.2f}; an order you LEAVE on the book pays a broker "
    f"fee on creation as well as sales tax on the fill, so this should be revenue x {TAX + BROKER}"
)
profitable_bid = [{"price": 1300.0, "volume_remain": 500, "location_id": DODIXIE}]
instant_ok = ac.calculate_arbitrage_from_cache(
    TYPE_ID, origin_sell, profitable_bid, exit_mode=ac.EXIT_INSTANT, **common)
assert instant_ok is not None
assert abs(instant_ok["estimated_fees"] - instant_ok["gross_revenue"] * TAX) < 1e-6, (
    "an instant fill against someone else's existing order was charged a broker fee it never pays"
)
print(f"   listed: fees {listed['estimated_fees']:,.2f} (tax+broker)   "
      f"instant: {instant_ok['estimated_fees']:,.2f} (tax only)")

print("=" * 72)
print("A budget walks the book instead of dividing by the cheapest price")
print("=" * 72)

# A ladder, not a flat book: 10 units at 100, then 90 at 1,000. Spending
# 10,000 buys 10 cheap ones plus 9 expensive ones = 19 units. Dividing the
# budget by the 100 ISK best price would claim 100.
ladder = [
    {"price": 100.0, "volume_remain": 10, "location_id": JITA},
    {"price": 1000.0, "volume_remain": 90, "location_id": JITA},
]
budgeted = ac.calculate_arbitrage_from_cache(
    TYPE_ID, ladder, dest_buy, dest_sell_orders=dest_sell, exit_mode=ac.EXIT_SELL_ORDER,
    broker_fee_rate=BROKER, isk_budget=10_000, **common)
assert budgeted is not None
assert budgeted["max_units"] == 19, (
    f"a 10,000 ISK budget bought {budgeted['max_units']} units; expected 19 (10 at 100, then 9 at 1,000). "
    f"100 would mean the budget was divided by the cheapest price, which overstates what the money reaches "
    f"on exactly the thin books where that matters most."
)
assert budgeted["capital_required"] <= 10_000
assert abs(budgeted["capital_required"] - budgeted["total_cost"]) < 1e-9, (
    "capital_required has to be the same number as total_cost -- it exists so the page can SHOW what a "
    "trade ties up, which it previously computed and threw away"
)
print(f"   10,000 ISK -> {budgeted['max_units']} units costing {budgeted['capital_required']:,.0f}")

unbudgeted = ac.calculate_arbitrage_from_cache(
    TYPE_ID, ladder, dest_buy, dest_sell_orders=dest_sell, exit_mode=ac.EXIT_SELL_ORDER,
    broker_fee_rate=BROKER, **common)
assert unbudgeted["max_units"] == 100, f"no budget should mean no cap beyond the hold, got {unbudgeted}"
print(f"   no budget   -> {unbudgeted['max_units']} units costing {unbudgeted['capital_required']:,.0f}")

print("=" * 72)
print("Sized to what the destination actually trades")
print("=" * 72)

import market_history

#   34  fast      50/day   -> 7 days = 350, more than the hold: untouched
#   35  slow     0.5/day   -> 7 days = 3 units: resized and RE-PRICED
#   36  dead       0/day   -> dropped entirely
#   37  lookup blows up    -> left alone, days unknown
VOLUMES = {34: 50.0, 35: 0.5, 36: 0.0}


def fake_history(region_id, type_id, days=30, max_age=None):
    if type_id == 37:
        raise RuntimeError("ESI hiccup")
    if type_id not in VOLUMES or VOLUMES[type_id] <= 0:
        return []                      # a real answer: nothing traded
    return [{"volume": VOLUMES[type_id]}] * days


market_history.get_history = fake_history
ac.market_history = market_history

# A LADDER on the origin, so a smaller trade is genuinely a different
# trade: 5 units at 100, then the rest at 1,000.
ladder_entry = {"sell": [{"price": 100.0, "volume_remain": 5, "location_id": JITA},
                         {"price": 1000.0, "volume_remain": 500, "location_id": JITA}],
                "buy": []}
dest_entry = {"sell": [{"price": 1900.0, "volume_remain": 50, "location_id": DODIXIE}],
              "buy": [{"price": 10.0, "volume_remain": 500, "location_id": DODIXIE}]}
origin_cache = {t: ladder_entry for t in (34, 35, 36, 37)}
destination_cache = {t: dest_entry for t in (34, 35, 36, 37)}

uncapped = []
for t in (34, 35, 36, 37):
    r = ac.calculate_arbitrage_from_cache(
        t, ladder_entry["sell"], dest_entry["buy"], dest_sell_orders=dest_entry["sell"],
        exit_mode=ac.EXIT_SELL_ORDER, broker_fee_rate=BROKER, **common)
    assert r is not None and r["max_units"] == 100, r
    r["profit_per_m3"] = r["net_profit"] / r["total_m3"] if r.get("total_m3") else r["net_profit"]
    uncapped.append(r)
big_cost = uncapped[0]["capital_required"]
print(f"   uncapped, every item: 100 units costing {big_cost:,.0f}")

capped = ac.cap_to_daily_volume(
    uncapped, origin_cache, destination_cache, cargo_m3=100, fee_rate=TAX,
    days_of_volume=7, sell_region_id=10000032, resize_limit=50,
    min_profit_margin=0.0, min_fill_value_isk=0.0, broker_fee_rate=BROKER)
by_type = {r["type_id"]: r for r in capped}

assert 36 not in by_type, (
    "an item the destination trades NONE of survived. That isn't a smaller opportunity, it's the absence "
    "of one -- which is exactly what was putting a hold full of unsellable goods at the top of the list."
)
assert by_type[34]["max_units"] == 100, (
    f"a fast-moving item was shrunk anyway ({by_type[34]['max_units']}); 7 days of 50/day is 350, well "
    f"above the 100 the hold takes, so the cap shouldn't bind at all here"
)
assert abs(by_type[34]["days_to_sell"] - 2.0) < 1e-9, by_type[34]["days_to_sell"]

slow = by_type[35]
assert slow["max_units"] == 3, (
    f"the slow item was sized at {slow['max_units']} units; 7 days of 0.5/day is 3. Reporting 100 and a "
    f"200-day wait next to it is what the maintainer actually hit."
)
assert abs(slow["days_to_sell"] - 6.0) < 1e-9, slow["days_to_sell"]
# 3 units off the ladder costs 3 x 100 = 300. Scaling the 100-unit trade
# down by 3/100 would have said ~2,865 -- the cheap rungs are the whole
# difference, and that's why the row is recomputed rather than trimmed.
assert abs(slow["capital_required"] - 300.0) < 1e-6, (
    f"the resized trade cost {slow['capital_required']:,.2f}; buying 3 units walks only the cheap end of "
    f"the origin's ladder, so it should be 300. Anything near {big_cost * 3 / 100:,.0f} means the big "
    f"trade's figures were scaled down instead of the small trade being priced."
)
assert slow["avg_buy_price"] < uncapped[0]["avg_buy_price"]
print(f"   slow item: {slow['max_units']} units costing {slow['capital_required']:,.0f} "
      f"({slow['days_to_sell']:.1f} days), re-priced off the cheap rungs")

assert 37 in by_type, (
    "a row whose volume lookup THREW was dropped. A network hiccup is not evidence about an item, and "
    "losing a liquid route to one is worse than showing it uncapped."
)
unknown = by_type[37]
assert unknown["max_units"] == 100 and unknown["days_to_sell"] is None, (
    "a row whose volume lookup THREW was treated as if the item doesn't trade. A network hiccup is not "
    "evidence about an item, and dropping a liquid route on one is worse than showing it uncapped."
)
print(f"   failed lookup: left at {unknown['max_units']} units, days unknown")

assert ac.cap_to_daily_volume(uncapped, origin_cache, destination_cache, 100, TAX, 0, 10000032, 50) == uncapped, (
    "0 days has to mean 'no cap', not 'no results'"
)
print("   0 days leaves everything untouched")

print("=" * 72)
print("The page offers the controls, and shows the columns they imply")
print("=" * 72)

import station_trading as st
st.peek_full_hub_caches = lambda: {}
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0}
import app as flaskapp
flaskapp.app.config["TESTING"] = True
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
ac.get_hub_cache_status = lambda: {"has_data": True, "seconds_remaining": 240, "ttl_seconds": 300}


def fake_row():
    return {"type_id": 34, "name": "Caldari Navy Scourge Light Missile", "max_units": 4800,
            "capital_required": 48_200_000.0, "total_cost": 48_200_000.0, "net_profit": 11_940_000.0,
            "profit_margin": 0.247, "freight_fee": None, "days_to_sell": 2.4, "profit_per_m3": 1243.0,
            "jumps": 10, "profit_per_jump": 1_194_000.0, "volume_per_unit": 0.01, "total_m3": 48.0,
            "buy_station": "Jita IV - Moon 4", "sell_station": "Dodixie IX - Moon 20",
            "buy_security": 0.9, "buy_security_label": "high", "sell_security": 0.9,
            "sell_security_label": "high", "buy_location_id": 60003760, "sell_location_id": 60011866,
            "exit_mode": ac.EXIT_SELL_ORDER, "sell_unit_price": 1398.6}


flaskapp.SCAN_RESULTS = {"Jita": {"outbound": [fake_row()], "inbound": [],
                                  "outbound_total": 86, "inbound_total": 0}}
client = flaskapp.app.test_client()

flaskapp.LAST_SCAN_PARAMS["exit_mode"] = ac.EXIT_SELL_ORDER
html = client.get("/arbitrage").get_data(as_text=True)
for control in ('name="exit_mode"', 'name="isk_budget"', 'name="max_units_days_of_volume"'):
    assert control in html, f"the scan form is missing {control}"
# Matched on the header's own tooltip text rather than the bare label,
# which the explanations on the page use too.
ISK_IN_HEADER = 'title="What this trade ties up'
DAYS_HEADER = 'title="How long it would take you to sell all of it'

assert ISK_IN_HEADER in html, (
    "the results table doesn't show what a trade costs. capital_required was computed on every row and "
    "then neither displayed nor filtered on, which is why a route needing 800M could sit at the top of "
    "the list with nothing saying so."
)
assert DAYS_HEADER in html, "a sell-order exit has to show how long the position would take to clear"
assert "48,200,000" in html, "the new columns rendered headers but not values"
# 2.4 days for the whole market to take it. Nothing is known here about how
# much of the market is his, so it is the guess, a fifth: twelve days, and the
# few hours before the first one goes.
assert '<td data-sort="12.250" title="2,000.0 trade in that region in a day, and 20% of what trades is a guess' in html, (
    "Days to sell is how long it would take HIM, not everyone selling there")
print("   sell-order exit: controls present, ISK In and Days to Sell both rendered")

flaskapp.LAST_SCAN_PARAMS["exit_mode"] = ac.EXIT_INSTANT
html_instant = client.get("/arbitrage").get_data(as_text=True)
assert ISK_IN_HEADER in html_instant, "ISK In applies to either exit -- every trade ties up capital"
assert DAYS_HEADER not in html_instant, (
    "an instant exit shows a Days to Sell column. There's no waiting to measure when you dump into orders "
    "that already exist, so the column would be an empty promise -- and it isn't even computed in that mode."
)
print("   instant exit: ISK In kept, Days to Sell correctly absent")

print()
print("ALL CASES PASSED")
