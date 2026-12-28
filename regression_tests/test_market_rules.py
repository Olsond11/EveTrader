"""
How EVE's market really behaves, where the app had it wrong (2026-12-22).

  * Prices have four significant figures. "Best price less 0.01" can't be
    typed in for anything over 100 ISK.
  * ESI has no history row for a day with no trades, so the last 30 rows of
    a slow item can reach back a year.
  * A buy order can refuse small quantities.
  * Your own second order is not a competitor.
  * What you'd be paid for listing an item is the destination's SELL price.
"""
import datetime
import time

import test_support
test_support.install_stubs()
test_support.new_scratch_db()
test_support.block_location_lookups()

import db
db.run_schema_migrations()

import requests

import arbitrage_calculator as ac
import market_browser
import market_history
import market_universe as mu
import price_tick
import standing_orders
import station_trading as st
import undercut_check

JITA, DODIXIE = 60003760, 60011866
JITA_REGION, DODIXIE_REGION = 10000002, 10000032

print("1. The next price EVE will take")
for price, below, above in ((12_340_000, 12_330_000, 12_350_000), (10_000, 9_999, 10_010), (1_000, 999.9, 1_001),
                            (99.99, 99.98, 100), (5.55, 5.54, 5.56), (0.02, 0.01, 0.03), (0.01, 0, 0.02),
                            (12_345_678.9, 12_340_000, 12_350_000)):
    assert price_tick.next_below(price) == below, (price, price_tick.next_below(price), below)
    assert price_tick.next_above(price) == above, (price, price_tick.next_above(price), above)
candidate = st.spread_candidates({34: {"buy": [{"price": 1_000_000.0}], "sell": [{"price": 2_000_000.0}]}},
                                 0.03, 0.01, 50_000_000)[0]
assert (candidate["my_buy_price"], candidate["my_sell_price"]) == (1_001_000.0, 1_999_000.0), candidate
print("   four figures, one step under or over")

print("2. Units per day")
conn = db.get_connection()
conn.executemany("INSERT INTO items (type_id, name, volume) VALUES (?, ?, 1.0)",
                 [(34, "Slow"), (35, "Dead"), (36, "Daily"), (37, "Never asked"), (38, "Dear"), (39, "No volume")])
conn.execute("UPDATE items SET volume = NULL WHERE type_id = 39")
today = datetime.datetime.now(datetime.timezone.utc).date()


def sold(type_id, days_ago, volume, price=200.0, region=DODIXIE_REGION):
    conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume)"
                 " VALUES (?, ?, ?, ?, ?, ?, 3, ?)",
                 (region, type_id, (today - datetime.timedelta(days=days_ago)).isoformat(), price, price, price, volume))

for n in range(40):
    sold(34, 5 + 10 * n, 30)            # 30 at a time, every ten days, for a year
    sold(35, 90 + n, 500)               # a brisk trade that stopped three months ago
    sold(36, 1 + n, 30)
    sold(38, 1 + n, 1000, price=2_000.0)
asked_at = time.time()
conn.executemany("INSERT INTO market_history_sync (region_id, type_id, fetched_at) VALUES (?, ?, ?)",
                 [(DODIXIE_REGION, t, asked_at) for t in (34, 35, 36, 38)])
conn.commit()
slow = market_history.peek_history(DODIXIE_REGION, 34, days=30)
assert len(slow) == 3 and market_history.per_day(slow, 30) == 3.0, (
    "three sales of 30 in a month is 3 a day; averaging the rows says 30", slow)
assert market_history.per_day(market_history.peek_history(DODIXIE_REGION, 36, days=30), 30) == 30.0
assert market_history.peek_history(DODIXIE_REGION, 35, days=30) == [], "it has history, and none of it is this month"
assert standing_orders.sellability(DODIXIE_REGION, 35)["band"] == standing_orders.SELLABILITY_NO_SALES
assert standing_orders.sellability(DODIXIE_REGION, 37)["band"] == standing_orders.SELLABILITY_UNCHECKED
assert standing_orders.daily_volume(DODIXIE_REGION, 34) == 3.0
print("   is over the days, not over the days it sold")
for n in range(10):
    sold(36, 21 + n, 30, region=JITA_REGION)
conn.execute("INSERT INTO market_history_sync (region_id, type_id, fetched_at) VALUES (?, 36, ?)",
             (JITA_REGION, time.time() - 20 * 86400))
conn.commit()
assert len(market_history.peek_history(JITA_REGION, 36, days=5)) == 5, (
    "asked about twenty days ago: the five days before that, not five days nobody has looked at")
print("   and counts back from when it was asked")


def refused(*a, **k):
    raise requests.exceptions.HTTPError("429")

market_history.fetch_market_history = refused
assert st._get_liquidity_stats(DODIXIE_REGION, 37) is None, "couldn't be asked is not the same as doesn't sell"
assert st._get_liquidity_stats(DODIXIE_REGION, 35) == (0.0, 0.0)
st._verify_hub_station = lambda hub: None
offers = {"buy": [{"price": 100.0, "location_id": DODIXIE}] * 2, "sell": [{"price": 200.0, "location_id": DODIXIE}] * 2}
st.orders_at = lambda hub: {t: offers for t in (35, 36, 37)}
found = st.scan_margin_trades("Dodixie", min_daily_orders=1)
assert [r["type_id"] for r in found["results"]] == [36] and found["not_checked"] == 1, found
print("   and an item ESI wouldn't answer for is counted, not written off")

import esi_client

asked_for = []


def used_up(region, type_id):
    asked_for.append(type_id)
    raise esi_client.EsiRateLimited("the next one is in 40s")

market_history.fetch_market_history = used_up
standing_orders.sync_order_market_history([{"region_id": 1, "type_id": t} for t in (34, 35, 36)])
assert asked_for == [34], ("each of the others would wait its turn and be told the same", asked_for)
market_history.fetch_market_history = refused
print("   when the lookups are used up, the rest aren't queued behind it")

print("3. Buy orders that refuse small quantities")


def buy(price, volume, minimum=1, where=DODIXIE):
    return {"price": price, "volume_remain": volume, "min_volume": minimum, "location_id": where, "order_id": 1}


def sell(price, volume, where=JITA):
    return {"price": price, "volume_remain": volume, "min_volume": 1, "location_id": where, "order_id": 1}

assert st._match_crossed_orders([buy(1000, 500, 500)], [sell(100, 10)], 0.0) == (0, 0.0, 0.0), (
    "ten units can't be sold to someone who wants at least 500")
assert st._match_crossed_orders([buy(1000, 500, 500), buy(200, 10)], [sell(100, 10)], 0.0) == (10, 1000.0, 2000.0), (
    "and passing over him must leave the units for the next buyer")
assert st._match_crossed_orders([buy(1000, 20, 500)], [sell(100, 50)], 0.0)[0] == 20, (
    "with only 20 left on it, an order's minimum is 20")
assert ac.accumulate_sell_revenue([buy(1000, 500, 500), buy(200, 50)], 30) == (30, 6000.0)
kwargs = dict(cargo_m3=30, fee_rate=0.0, min_profit_margin=0.0, min_fill_value_isk=0.0)
trade = ac.calculate_arbitrage_from_cache(34, [sell(100, 500)], [buy(1000, 500, 500), buy(200, 20)], **kwargs)
assert trade["max_units"] == 20 and trade["gross_revenue"] == 4000.0, trade
print("   are only counted when there is enough to sell them")

print("4. A budget buys whole units at their own price")
units, cost, revenue = st._match_crossed_orders([buy(90e6, 3)], [sell(40e6, 1), sell(50e6, 2)], 0.0, 50e6)
assert (units, cost, revenue) == (1, 40e6, 90e6), (
    "50M buys the one at 40M. Scaling the whole trade down said one unit for 50M", units, cost, revenue)
print("   and the cheapest first")

print("5. Your own orders")
conn.executemany("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, volume_remain, issued, duration, location_id, region_id)"
                 " VALUES (?, 34, 0, ?, 10, '2026-12-20T00:00:00Z', 90, ?, ?)",
                 [(11, 100.0, DODIXIE, DODIXIE_REGION), (12, 90.0, DODIXIE, DODIXIE_REGION)])
conn.commit()
book = [{"order_id": o, "price": p, "location_id": DODIXIE, "is_buy_order": False} for o, p in ((11, 100.0), (12, 90.0), (13, 95.0))]
fetches = []


def fetch(region, type_id):
    fetches.append(type_id)
    market_browser._ORDER_BOOK_CACHE[(region, type_id)] = (0, book, time.time())
    return book

market_browser.fetch_region_order_book = fetch
statuses = undercut_check.known_order_statuses()
assert all(s["status_unknown"] for s in statuses) and not fetches, "the Overview must never ask ESI, only say it doesn't know"
assert undercut_check.last_undercut_count() is None, "and not knowing is not a count of zero"
by_id = {s["order_id"]: s for s in undercut_check.get_order_statuses()}
assert by_id[11]["best_price"] == 95.0 and not by_id[11]["is_best"], by_id[11]
assert by_id[12]["is_best"], ("the 90 is his own", by_id[12])
assert by_id[11]["reprice_to"] == 94.99
del fetches[:]
assert [s["best_price"] for s in undercut_check.known_order_statuses()] == [95.0, 95.0] and not fetches, (
    "once checked, the Overview shows it even after ESI's copy has expired")
print("   don't undercut each other, and the Overview shows the last check instead of making one")

print("6. Arbitrage, listing what you haul")


def entry(sells, buys=()):
    return {"sell": list(sells), "buy": list(buys)}

cheap = {t: entry([sell(100.0, 5000)] * 3) for t in (34, 35, 36, 37, 39)}
cheap[38] = entry([sell(1_000.0, 5000)] * 3)
dear = {t: entry([sell(160.0, 5000, DODIXIE)] * 3, [buy(90.0, 5000)] * 3) for t in (34, 35, 36, 37, 39)}
dear[38] = entry([sell(9_000.0, 5000, DODIXIE)] * 3, [buy(900.0, 5000)] * 3)
assert ac.select_route_candidates(cheap, dear, [36]) == [], "nobody there will pay more than it costs here"
assert ac.select_route_candidates(cheap, dear, [36], exit_mode=ac.EXIT_SELL_ORDER) == [36], (
    "but it sells for 60% more, which is what listing it is for")
scans = []


def everything():
    scans.append("every hub")
    st._STATION_HUB_CACHE.update(data=1, expires_at=time.time() + 300)
    return {hub: (cheap if hub == "Jita" else dear if hub == "Dodixie" else {}) for hub in mu.HUBS}

st.get_or_build_full_hub_caches = everything
mu.build_allowed_type_ids = lambda **k: {34, 35, 36, 37, 38, 39}
mu.ensure_item_volumes_cached = lambda *a, **k: None
mu._fetch_type_info = refused
looked_up = []
market_history.fetch_market_history = lambda region, type_id: looked_up.append(type_id) or refused()
got = ac.scan_hub_against_all("Jita", 1000, exit_mode=ac.EXIT_SELL_ORDER,
                             min_order_count=1, min_isk_depth=0, min_fill_value_isk=0)
assert scans == ["every hub"], ("one scan of the market serves this page and Station Trading", scans)
routes = {r["type_id"]: r for r in got["Dodixie"]["outbound"]}
assert 35 not in routes, "nothing sold there this month"
assert 39 not in routes, "no volume to be had: left out, where it used to be the end of the scan"
assert routes[34]["max_units"] == 21, ("a week of 3 a day", routes[34])
assert routes[36]["max_units"] == 210 and abs(routes[36]["days_to_sell"] - 7) < 1e-9, routes[36]
assert routes[36]["sell_unit_price"] == 159.9, "one step under the 160 there"
assert routes[37]["days_to_sell"] is None and got["Dodixie"]["not_checked"] == 1, routes[37]
assert got["Dodixie"]["outbound"][-1]["type_id"] == 37, "the one nobody can vouch for goes last"
assert routes[38]["sell_unit_price"] == 2_000.0, (
    "asking 9,000 for what sells at 2,000 is hope, not a price", routes[38]["sell_unit_price"])
assert ac.calculate_arbitrage_from_cache(36, [sell(1.0, 100)], [], dest_sell_orders=[sell(50.0, 1)],
                                         exit_mode=ac.EXIT_SELL_ORDER, **kwargs) is None, "fifty times dearer is a typo"
print("   is judged on what it sells for there, at prices people pay, by one market scan")

print("ALL CASES PASSED")
