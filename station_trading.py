"""
station_trading.py

Station trading -- unlike the hub-to-hub arbitrage scanner (which hauls
goods between two different trade hubs), this looks for profit inside a
SINGLE station's own order book, plus a bounded haul out to nearby
stations. Three distinct substrategies, per an explicit request not to
limit this feature to just the passive "place a low buy order, then a
sell order" style:

  1. MARGIN TRADING (passive, scan_margin_trades): place a new buy order
     one tick above the current best buy, wait for it to fill, then place
     a new sell order one tick below the current best sell. Profit is the
     spread between those two prices, minus broker fees on BOTH orders
     (placing an order always costs a broker fee) and sales tax on the
     sell. This is the classic "station trading" most guides mean by
     default -- see Brave Collective's Station Trading Complete Guide and
     EVE University's Trading page. Only surfaces items that clear a
     minimum real trading-history liquidity bar (see
     MIN_DAILY_ORDER_COUNT below) -- a wide resting spread on an item
     nobody's actually trading isn't a real opportunity, it's just an
     order sitting there.
  2. INSTANT FLIP (active, no waiting, scan_instant_flips): when a
     station's own book is crossed enough that buying an existing sell
     order and immediately selling straight into an existing buy order is
     still profitable after sales tax, there's a guaranteed, INSTANT
     profit sitting there right now -- zero broker fee either way, since
     you're filling orders that already exist rather than placing your
     own. Rarer than margin-trading spreads (most stations' books aren't
     crossed), but real, and it's a fundamentally different signal than
     "the gap between the books is wide" -- margin trading can never spot
     it, since it only ever looks at the gap, not whether the books have
     already crossed.
  3. QUICK HAUL (active, scan_quick_haul): the same crossed-book idea as
     Instant Flip, but between the hub and a NEARBY station (within
     max_jumps) instead of requiring both orders to sit at the exact same
     station -- an existing sell order out there, hauled in to fill an
     existing buy order at the hub (or the reverse leg: an existing sell
     order at the hub, hauled out to fill a buy order nearby). Always
     anchored at the hub on one end rather than checking every possible
     pair of nearby stations against each other -- see that function's
     docstring for why.

Item/liquidity scope, and why it's deliberately different from the
hub-to-hub scanner: arbitrage_calculator.py only ever looks at items in
market_universe.ALLOWED_CATEGORIES (things worth physically hauling), and
only items that clear a whole-REGION liquidity bar (MIN_ORDER_COUNT /
MIN_ISK_DEPTH, summed across every station in the region -- tuned for
"is this worth a cargo hold trip", not for station trading). Neither
restriction makes sense here: you aren't hauling anything (except on the
Quick Haul leg, which uses its own much shorter-range jump filter, not
the hub-to-hub scanner's region-wide one), so category doesn't matter,
and region-wide depth doesn't matter -- only THIS station's own order
book (or a nearby one) does. So this module scans the full tradeable item
catalog instead of the hauling-scoped subset, and applies its own, much
lighter station-local sanity filters (see MAX_SANE_PRICE_RATIO) instead
of reusing either of the hub-to-hub scanner's filters. This is also why a
dedicated station-trading scan turns up different items than the
hub-to-hub scanner -- it's not a bug in either one, they're looking at
genuinely different things.
"""

import threading
import time
import traceback

import market_history
import market_universe
import price_tick
from db import get_connection
from esi_client import fetch_item_names, store_items
from arbitrage_calculator import MAX_SANE_PRICE_RATIO, TRADE_HUBS, get_effective_fee_components

# The 5 major trade hubs' own primary NPC trading station -- station
# trading only cares about orders sitting at THIS specific station, not
# every station in the region (unlike the hub-to-hub scanner, where it
# doesn't matter which station in the region a hauling leg starts/ends
# at). These are static NPC station IDs (never reassigned) matching the
# names on EVE University's Trade Hubs page. _verify_hub_station() below
# double-checks the resolved name against the expected hub name the first
# time each hub is scanned, so a wrong/stale ID here fails loudly instead
# of silently scanning the wrong station.
# DERIVED from market_universe.TRADE_HUB_IDS, which is the single place
# a hub is defined. This used to be its own list, which meant adding a
# hub here and forgetting the region or system map elsewhere produced a
# hub that worked on some screens and was silently missing from others.
HUB_STATIONS = market_universe.HUB_STATIONS

# Station-local sanity filter -- deliberately much lighter than the
# hub-to-hub scanner's region-wide MIN_ORDER_COUNT/MIN_ISK_DEPTH (see
# module docstring for why those don't apply here). This one exists only
# to keep an obviously-broken single mispriced/troll order (someone
# fat-fingering a price, or an old stale order nobody's touched in years)
# from showing up as a fake "amazing" opportunity -- real data (order
# count, volume remaining) is still surfaced on every result so you can
# judge for yourself rather than trusting a hidden filter completely.
DEFAULT_ISK_BUDGET = 50_000_000
MARGIN_TOP_N = 50
FLIP_TOP_N = 50
QUICK_HAUL_TOP_N = 50
DEFAULT_MAX_JUMPS = 3

# Margin-trades liquidity filter -- a wide resting spread means nothing if
# the item barely trades. MIN_DAILY_ORDER_COUNT is checked against ESI's
# actual daily trade-history order_count (how many orders changed that
# day -- closer to "how often does this actually happen" than raw volume,
# which is skewed by unit price/size), averaged over the last
# MARKET_HISTORY_LOOKBACK_DAYS. Checking real history costs one ESI call
# per item (kept for a week: see market_history.SCAN_MAX_AGE_SECONDS, and
# 100 a minute is all ESI allows), so LIQUIDITY_CHECK_POOL_MULTIPLIER bounds
# how many profitable candidates get checked on a full-catalog scan: the
# cheap, already-in-hand station-local order-book depth ranks candidates
# first (no extra ESI calls), and only the top slice of that ranking gets
# a real-history check before the final margin_pct sort.
MIN_DAILY_ORDER_COUNT = 3.0
LIQUIDITY_CHECK_POOL_MULTIPLIER = 4
MARKET_HISTORY_LOOKBACK_DAYS = 7

# Margin trades' "Max Units" used to be sized PURELY off isk_budget //
# my_buy_price -- technically true (you could afford to place a buy order
# that big), but that number has zero connection to how much of the item
# actually changes hands in a day. A passive buy order only fills as real
# players trade into it, so a "Max Units" of, say, 500,000 on an item that
# trades a few hundred units a day is fantasy -- it would realistically
# never fill, and the "Total Profit" column derived from it (net profit
# per unit * max_units) is exactly as fantastical.
#
# MIN_DAILY_ORDER_COUNT above already gates on the item trading often
# enough at all; this separately caps the SIZE of the recommended order at
# a multiple of the item's own real average daily volume (already fetched
# for that same liquidity check -- see _get_liquidity_stats), so the
# number shown means "how big an order is actually worth placing" instead
# of "how big an order could you afford". Still never raises max_units
# above what isk_budget could afford -- only tightens it.
DEFAULT_MAX_UNITS_DAYS_OF_VOLUME = 3.0

# Was 90 -- raised to 300 (5 minutes) to match ESI's own documented
# budget for the market-orders rate-limit group (live since Feb 24,
# 2026 -- see arbitrage_calculator.HUB_CACHE_TTL_SECONDS for the same
# fix and full explanation). This cache and that one independently gate
# calls into the exact same underlying ESI order-book fetch (per this
# function's own docstring above), so both needed to move together --
# leaving either one at 90s would still poll faster than the budget
# assumes whenever that feature's cache was the one expiring.
_STATION_CACHE_TTL_SECONDS = 300
_STATION_HUB_CACHE = {"expires_at": 0.0, "data": None}
# How long the same orders are good enough to RANK by (the maintainer, 2026-12-23).
# Production asked for the prices to be loaded again every five minutes, in
# the middle of picking blueprints. What is worth building changes little in
# an hour, and the page says how old they are. See peek_recent_hub_caches.
RANKING_PRICES_MAX_AGE_SECONDS = 3600
_VERIFIED_HUB_STATIONS = set()

# Same reasoning as arbitrage_calculator._HUB_CACHE_LOCK: guards the
# rebuild in get_or_build_full_hub_caches so two concurrently racing
# callers (this page loading in one tab while a background scan or another
# tab triggers the same rebuild) can't both kick off the same expensive,
# unfiltered, all-5-hub ESI fetch at once.
_STATION_HUB_CACHE_LOCK = threading.Lock()

# Hubs loaded without the others, for a scan that asked about only them:
# {hub: {"expires_at": ..., "data": ...}}. NOT part of _STATION_HUB_CACHE,
# which every other page takes to be all of them. See get_or_build_hubs.
_SOME_HUBS = {}


def _verify_hub_station(hub_name):
    """
    Confirms HUB_STATIONS[hub_name] actually resolves to a station whose
    name contains the hub's own name -- runs once per hub per process.
    Guards against a wrong/stale hardcoded ID silently scanning (and
    recommending trades at) the wrong station.
    """
    if hub_name in _VERIFIED_HUB_STATIONS:
        return
    location_id = HUB_STATIONS[hub_name]
    market_universe.ensure_station_names_cached([location_id])
    resolved_name = market_universe.get_station_name(location_id) or ""
    if hub_name.lower() not in resolved_name.lower():
        raise RuntimeError(
            f"Station trading: HUB_STATIONS[{hub_name!r}] = {location_id} resolved to "
            f"{resolved_name!r}, which doesn't look like a {hub_name} station -- refusing "
            f"to scan in case this ID is wrong."
        )
    _VERIFIED_HUB_STATIONS.add(hub_name)


def get_or_build_full_hub_caches(force_refresh=False):
    """
    Same TTL-cached pattern as arbitrage_calculator.get_or_build_hub_caches,
    but WITHOUT the ALLOWED_CATEGORIES filter -- station trading isn't
    hauling, so any marketable item is fair game, not just the "worth
    physically carrying" subset the hub-to-hub scanner restricts itself
    to (see module docstring). This is its own cache, separate from the
    hub-to-hub scanner's -- but the underlying ESI fetch is the exact same
    async, ETag-aware region fetch either way, so building this doesn't
    cost extra ESI load beyond what the hub-to-hub cache already pays for
    (same URLs, same conditional-request cache, just fewer results
    discarded afterward).
    """
    now = time.time()
    if not force_refresh and _STATION_HUB_CACHE["data"] is not None and now < _STATION_HUB_CACHE["expires_at"]:
        return _STATION_HUB_CACHE["data"]

    with _STATION_HUB_CACHE_LOCK:
        # Re-check inside the lock -- see arbitrage_calculator's
        # get_or_build_hub_caches docstring for the full double-checked-
        # locking rationale (same pattern, same reason: only the first
        # thread to arrive should actually pay for the rebuild).
        now = time.time()
        if not force_refresh and _STATION_HUB_CACHE["data"] is not None and now < _STATION_HUB_CACHE["expires_at"]:
            return _STATION_HUB_CACHE["data"]

        hub_caches = market_universe.build_all_hub_caches(allowed_type_ids=None)
        _STATION_HUB_CACHE["data"] = hub_caches
        # From when the data ARRIVED. The scan takes a quarter of a minute
        # and can take several, and counted from the start it could be
        # stale the moment it was stored.
        _STATION_HUB_CACHE["expires_at"] = time.time() + _STATION_CACHE_TTL_SECONDS
        _SOME_HUBS.clear()          # all of it is in there now, and newer
        return hub_caches


def get_or_build_hubs(hubs):
    """
    ({hub: orders}, when they go stale) for these hubs at least, loading no
    others.

    The maintainer, 2026-12-26: "If I am only comparing against 1 hub, it still seems
    to scan all of the hubs". Dodixie against Hek is two of the seven, and
    loading the rest was most of the thousand pages and all of The Forge.

    What every page shares comes first: with that under five minutes old
    there is nothing to load. Otherwise only these hubs are, and kept beside
    it for the same five minutes, so the next hub he compares with costs one
    more and not two. All of them is get_or_build_full_hub_caches' job,
    which the other pages then have the use of.
    """
    if set(hubs) >= set(HUB_STATIONS):
        return get_or_build_full_hub_caches(), _STATION_HUB_CACHE["expires_at"]
    with _STATION_HUB_CACHE_LOCK:
        everything = peek_full_hub_caches()
        if everything is not None:
            return everything, _STATION_HUB_CACHE["expires_at"]
        now = time.time()
        for hub in [hub for hub, held in _SOME_HUBS.items() if held["expires_at"] <= now]:
            del _SOME_HUBS[hub]
        missing = [hub for hub in hubs if hub not in _SOME_HUBS]
        if missing:
            loaded = market_universe.build_all_hub_caches(allowed_type_ids=None, hubs=missing)
            expires_at = time.time() + _STATION_CACHE_TTL_SECONDS       # from when it arrived, as above
            for hub, orders in loaded.items():
                _SOME_HUBS[hub] = {"expires_at": expires_at, "data": orders}
        return ({hub: _SOME_HUBS[hub]["data"] for hub in hubs},
                min(_SOME_HUBS[hub]["expires_at"] for hub in hubs))


def orders_at(hub_name):
    """
    {type_id: {"buy": [...], "sell": [...]}} at this hub's own trade station,
    for a scan of that station. Loads that hub if it has to, and no other
    (the maintainer, 2026-12-26, about both scanners: "yes please").
    """
    return _station_orders(get_or_build_hubs([hub_name])[0][hub_name], HUB_STATIONS[hub_name])


def peek_full_hub_caches():
    """
    Read-only lookup of whatever's currently in _STATION_HUB_CACHE, if
    anything and if still fresh -- NEVER builds or refreshes it. Unlike
    get_or_build_full_hub_caches(), a cache miss here just returns None
    instead of paying to fetch.

    This exists for callers like undercut_check (My Orders / Overview)
    that want to OPPORTUNISTICALLY reuse this cache when it's already
    warm, but must never be the one to trigger a cold build themselves --
    get_or_build_full_hub_caches() fetches EVERY page of EVERY item across
    all 5 hub regions (it's deliberately unfiltered, see that function's
    docstring), which is a big enough burst of requests that it can 429
    against ESI's market-orders rate limit even with retries. That's an
    acceptable cost for the Station Trading page to pay on its own 5-
    minute schedule, but not something that should fire just because the
    user opened My Orders or the Overview page to check a handful of
    their own orders.
    """
    now = time.time()
    if _STATION_HUB_CACHE["data"] is not None and now < _STATION_HUB_CACHE["expires_at"]:
        return _STATION_HUB_CACHE["data"]
    return None


def _hub_cache_age():
    """Seconds since the orders in _STATION_HUB_CACHE arrived, or None."""
    if _STATION_HUB_CACHE["data"] is None:
        return None
    return max(0.0, time.time() - (_STATION_HUB_CACHE["expires_at"] - _STATION_CACHE_TTL_SECONDS))


def peek_recent_hub_caches():
    """
    peek_full_hub_caches, but up to an hour old: for the lists on Production
    that rank things to build, invent, buy or spend points on. Never fetches.

    NOT for anything about to be acted on at the price shown. The undercut
    checks and the shopping lists keep the five minutes: a few minutes can
    change who has the best price, and a list is made to be bought from.
    Whatever uses this has to say how old the prices are (get_hub_cache_status,
    age_seconds).
    """
    fresh = peek_full_hub_caches()
    if fresh is not None:
        return fresh
    age = _hub_cache_age()
    if age is not None and age < RANKING_PRICES_MAX_AGE_SECONDS:
        return _STATION_HUB_CACHE["data"]
    return None


def get_hub_cache_status():
    """
    Read-only snapshot of THIS module's own order-book cache freshness,
    for the pages on Production and My Orders -- same shape and reasoning as
    arbitrage_calculator.get_hub_cache_status, but reporting on
    _STATION_HUB_CACHE, which is a separate cache from the hub-to-hub
    scanner's (see get_or_build_full_hub_caches' docstring for why they're
    kept separate even though the underlying ESI fetch is shared). Doesn't
    build or touch the cache, just reports on whatever's already there.
    """
    has_data = _STATION_HUB_CACHE["data"] is not None
    expires_at = _STATION_HUB_CACHE["expires_at"] if has_data else None
    seconds_remaining = max(0.0, expires_at - time.time()) if has_data else 0.0
    return {
        "has_data": has_data,
        "expires_at": expires_at,
        "seconds_remaining": seconds_remaining,
        # None, not 0, when there is nothing: 0 is "this moment".
        "age_seconds": _hub_cache_age(),
        "ttl_seconds": _STATION_CACHE_TTL_SECONDS,
    }


def _orders_by_station(hub_cache, location_ids):
    """
    {location_id: {type_id: {"buy": [...], "sell": [...]}}} for each of
    these stations, in ONE pass over the region. Quick Haul looks at every
    station within a few jumps, dozens of them, and used to walk the whole
    region's orders again for each.
    """
    result = {location_id: {} for location_id in location_ids}
    for type_id, entry in hub_cache.items():
        for side in ("buy", "sell"):
            for order in entry[side]:
                station = result.get(order["location_id"])
                if station is not None:
                    station.setdefault(type_id, {"buy": [], "sell": []})[side].append(order)
    return result


def _station_orders(hub_cache, location_id):
    """
    Filters a full per-hub order-book cache down to just the orders
    sitting at one specific station, item by item. Returns
    {type_id: {"buy": [...], "sell": [...]}} -- only items with at least
    one order (either side) at this station are kept.
    """
    return _orders_by_station(hub_cache, [location_id])[location_id]


def _sanity_ok(best_buy, best_sell):
    if best_buy <= 0 or best_sell <= 0:
        return False
    ratio = max(best_buy, best_sell) / min(best_buy, best_sell)
    return ratio <= MAX_SANE_PRICE_RATIO


def _add_item_names(results):
    """
    Batched name resolution with an ESI fallback for anything not already
    cached -- station trading can surface items outside the hauling
    categories the hub-to-hub scanner (and its volume/name cache warm-up)
    has ever touched, so unlike arbitrage_calculator.add_names(), this
    can't assume every type_id already has a cached name.
    """
    if not results:
        return results
    type_ids = {r["type_id"] for r in results}
    placeholders = ",".join("?" for _ in type_ids)

    conn = get_connection()
    cur = conn.cursor()
    cur.execute(f"SELECT type_id, name FROM items WHERE type_id IN ({placeholders})", list(type_ids))
    cached = dict(cur.fetchall())
    conn.close()

    missing = type_ids - cached.keys()
    if missing:
        try:
            names_data = fetch_item_names(missing)
            store_items(names_data)
        except Exception:
            # Best-effort -- a name-lookup hiccup shouldn't take down the
            # whole scan, results just fall back to "type_id N" below.
            pass
        else:
            conn = get_connection()
            cur = conn.cursor()
            cur.execute(f"SELECT type_id, name FROM items WHERE type_id IN ({placeholders})", list(type_ids))
            cached = dict(cur.fetchall())
            conn.close()

    for r in results:
        r["name"] = cached.get(r["type_id"], f"type_id {r['type_id']}")
    return results


def _get_liquidity_stats(region_id, type_id):
    """
    (units per day, orders per day) over the last MARKET_HISTORY_LOOKBACK_DAYS.
    (0.0, 0.0) if nobody traded it: a real answer. None if ESI couldn't be
    asked: not an answer, and not to be mistaken for the other one. That
    mistake dropped every item past the hundredth from a first scan of a
    station (see esi_client's note on the history limit).
    """
    try:
        history = market_history.get_history(
            region_id, type_id, days=MARKET_HISTORY_LOOKBACK_DAYS,
            max_age=market_history.SCAN_MAX_AGE_SECONDS)
    except Exception:
        return None
    return (market_history.per_day(history, MARKET_HISTORY_LOOKBACK_DAYS),
            market_history.per_day(history, MARKET_HISTORY_LOOKBACK_DAYS, "order_count"))


def _match_crossed_orders(buy_orders, sell_orders, tax_rate, isk_budget=None):
    """
    Shared double-auction-crossing matcher used by both scan_instant_flips
    (same station) and scan_quick_haul (hub <-> a nearby station) --
    greedily pairs buy orders (highest price first) against sell orders
    (lowest price first) for as long as buying the next sell order and
    selling into the next buy order is still profitable after sales tax,
    and still within isk_budget if one is given.

    Returns (total_units, total_cost, total_revenue) -- (0, 0.0, 0.0) if
    nothing profitable to match.

    MINIMUM QUANTITIES (2026-12-22). A buy order can refuse sales smaller
    than its min_volume, so it only counts if this trade can bring it that
    many units; otherwise it is passed over and the units stay available
    for the next one. It matters most exactly here: EVE matches crossed
    orders at one station by itself, so a buy order that is still sitting
    above a sell order is nearly always one that is refusing the quantity.
    A high price with a minimum nobody can meet is also a common scam.

    THE BUDGET IS SPENT HERE, unit by unit from the cheapest, rather than
    by scaling a finished total down afterwards. Scaling divided the cost
    by the budget and then rounded the units, so for a few expensive units
    the quoted price per unit was wrong by up to half.
    """
    sells = sorted(sell_orders, key=lambda o: o["price"])
    left = [o["volume_remain"] for o in sells]
    first = 0                   # sells before this one are used up
    total_units, total_cost, total_revenue = 0, 0.0, 0.0

    for buy in sorted(buy_orders, key=lambda o: o["price"], reverse=True):
        worth_paying = buy["price"] * (1 - tax_rate)
        if first >= len(sells) or sells[first]["price"] >= worth_paying:
            break  # both sides are sorted, so nothing further works either
        wanted = buy["volume_remain"]
        units, cost, taken = 0, 0.0, {}
        for i in range(first, len(sells)):
            price = sells[i]["price"]
            if units >= wanted or price >= worth_paying:
                break
            take = min(wanted - units, left[i])
            if isk_budget is not None and price > 0:
                take = min(take, int((isk_budget - total_cost - cost) // price))
            if take <= 0:
                break
            taken[i] = take
            units += take
            cost += take * price
        if units <= 0 or units < min(buy.get("min_volume") or 1, wanted):
            continue
        for i, take in taken.items():
            left[i] -= take
        while first < len(sells) and left[first] <= 0:
            first += 1
        total_units += units
        total_cost += cost
        total_revenue += units * buy["price"]

    return total_units, total_cost, total_revenue


def spread_candidates(station_cache, tax_rate, broker_rate, isk_budget,
                      min_margin_pct=0.0):
    """
    Every item at this station where you could profitably stand an order
    on BOTH sides: a buy one tick above the best bid, a sell one tick
    below the best ask, with both broker fees and the sales tax charged.

    Shared, not copied. Two strategies now rank these candidates --
    margin trades (scan_margin_trades, ranked on margin percent) and
    standing orders (standing_orders.find_standing_candidates, ranked on
    return per day) -- and they disagree about which candidates are
    GOOD, not about what the spread IS. Letting each own a copy of this
    arithmetic is how the shopping list and the plan's material list
    drifted apart earlier in this project; one fee rate changed in one
    of them and nobody noticed for weeks.

    So: this function answers "what is the spread, after fees, and how
    many units would the budget buy". Anything about whether that spread
    is worth having -- liquidity, competition, how long it would take to
    fill -- belongs to the caller.

    `isk_budget` sizes max_units on capital alone. Both callers tighten
    it afterwards against the item's real traded volume, which is the
    only thing that stops a large budget quoting an order size the
    market would never absorb.
    """
    results = []
    for type_id, entry in station_cache.items():
        if not entry["buy"] or not entry["sell"]:
            continue  # need an existing order on BOTH sides to know where to place your own
        best_buy = max(o["price"] for o in entry["buy"])
        best_sell = min(o["price"] for o in entry["sell"])
        if not _sanity_ok(best_buy, best_sell):
            continue

        my_buy_price = price_tick.next_above(best_buy)
        my_sell_price = price_tick.next_below(best_sell)
        if my_buy_price >= my_sell_price:
            continue  # no room left between the two books for a new order on each side

        broker_cost_per_unit = (my_buy_price + my_sell_price) * broker_rate
        tax_cost_per_unit = my_sell_price * tax_rate
        net_profit_per_unit = my_sell_price - my_buy_price - broker_cost_per_unit - tax_cost_per_unit
        if net_profit_per_unit <= 0:
            continue
        margin_pct = net_profit_per_unit / my_buy_price
        if margin_pct < min_margin_pct:
            continue

        max_units = max(1, int(isk_budget // my_buy_price))
        results.append({
            "type_id": type_id,
            "my_buy_price": my_buy_price,
            "my_sell_price": my_sell_price,
            "best_competing_buy": best_buy,
            "best_competing_sell": best_sell,
            "net_profit_per_unit": net_profit_per_unit,
            "margin_pct": margin_pct,
            "max_units": max_units,
            "total_capital_required": my_buy_price * max_units,
            "total_net_profit": net_profit_per_unit * max_units,
            "buy_order_count": len(entry["buy"]),
            "sell_order_count": len(entry["sell"]),
        })
    return results


def scan_margin_trades(hub_name, isk_budget=DEFAULT_ISK_BUDGET, min_margin_pct=0.0, top_n=MARGIN_TOP_N,
                        min_daily_orders=MIN_DAILY_ORDER_COUNT, max_units_days_of_volume=DEFAULT_MAX_UNITS_DAYS_OF_VOLUME,
                        progress=None):
    """
    Passive/margin substrategy: outbid the current best buy order by one
    tick, undercut the current best sell order by one tick, and profit
    from the spread once both orders fill. isk_budget sizes how many
    units you'd want your buy order to cover (this fills gradually over
    time as other players trade into it, not instantly -- there's no
    order-book-depth cap the way instant fills need, just your own
    capital) -- but see max_units_days_of_volume below, which keeps that
    capital-only sizing from producing an unrealistically large number.

    Also requires the item clear a minimum real trading-history liquidity
    bar (min_daily_orders, checked against ESI's actual daily order_count
    history -- see _get_liquidity_stats) -- a wide resting spread doesn't
    mean anything if nobody's actually trading the item, your own order
    would just sit there. Pass min_daily_orders=0 to disable this and see
    every profitable spread regardless of how often it actually trades.

    max_units_days_of_volume additionally caps "Max Units" (and the
    total-capital/total-profit figures derived from it) at that many days'
    worth of the item's own real average daily trade volume, so a huge
    isk_budget can't produce a "Max Units" number that's wildly out of
    proportion to what actually trades -- see DEFAULT_MAX_UNITS_DAYS_OF_VOLUME
    above. Pass 0 to disable this cap and go back to pure capital sizing.
    """
    _verify_hub_station(hub_name)
    location_id = HUB_STATIONS[hub_name]
    region_id = TRADE_HUBS[hub_name]
    station_cache = orders_at(hub_name)
    tax_rate, broker_rate, fee_rate_source = get_effective_fee_components(location_id)

    results = spread_candidates(station_cache, tax_rate, broker_rate, isk_budget,
                                min_margin_pct=min_margin_pct)

    # Liquidity filter -- cheap order-book-depth ranking first (no extra
    # ESI calls, already have this data) to bound how many candidates get
    # checked against real ESI trade-history data, which does cost a call
    # per item (cached ~24h either way). See module-level constants above
    # for the reasoning.
    pool_size = top_n * LIQUIDITY_CHECK_POOL_MULTIPLIER
    depth_ranked = sorted(results, key=lambda r: r["buy_order_count"] + r["sell_order_count"], reverse=True)
    liquidity_pool = depth_ranked[:pool_size]

    liquid_results = []
    not_checked = 0
    for checked, r in enumerate(liquidity_pool):
        if progress and checked and checked % 10 == 0:
            progress(f"Checking how often each item trades: {checked} of {len(liquidity_pool)}...")
        stats = _get_liquidity_stats(region_id, r["type_id"])
        if stats is None:
            not_checked += 1
            continue
        avg_volume, avg_orders = stats
        if avg_orders < min_daily_orders:
            continue
        r["avg_daily_volume"] = avg_volume
        r["avg_daily_orders"] = avg_orders

        # Tighten max_units to a realistic multiple of real daily volume --
        # see DEFAULT_MAX_UNITS_DAYS_OF_VOLUME above. Only ever shrinks the
        # capital-based number, never grows it, and only applies when
        # there's real volume data to cap against.
        if max_units_days_of_volume > 0 and avg_volume > 0:
            volume_cap = int(avg_volume * max_units_days_of_volume)
            if volume_cap < r["max_units"]:
                r["max_units"] = max(1, volume_cap)
                r["total_capital_required"] = r["my_buy_price"] * r["max_units"]
                r["total_net_profit"] = r["net_profit_per_unit"] * r["max_units"]

        liquid_results.append(r)

    liquid_results.sort(key=lambda r: r["margin_pct"], reverse=True)
    top = liquid_results[:top_n]
    _add_item_names(top)
    return {"results": top, "total_found": len(liquid_results), "fee_rate_source": fee_rate_source,
            "not_checked": not_checked}


def scan_instant_flips(hub_name, isk_budget=DEFAULT_ISK_BUDGET, top_n=FLIP_TOP_N):
    """
    Active/instant substrategy: match this station's buy orders (highest
    first) against its sell orders (cheapest first) -- the standard
    "double auction crossing" approach -- for as long as buying the next
    sell order and selling straight into the next buy order is still
    profitable after sales tax. Both lists are sorted so once a pairing
    stops being profitable, every remaining pairing would be too (buy
    price can only get lower, sell price can only get higher from there),
    so the match stops as soon as that happens.
    """
    _verify_hub_station(hub_name)
    location_id = HUB_STATIONS[hub_name]
    station_cache = orders_at(hub_name)
    tax_rate, _broker_rate, fee_rate_source = get_effective_fee_components()

    results = []
    for type_id, entry in station_cache.items():
        if not entry["buy"] or not entry["sell"]:
            continue
        best_buy = max(o["price"] for o in entry["buy"])
        best_sell = min(o["price"] for o in entry["sell"])
        if not _sanity_ok(best_buy, best_sell):
            continue
        if best_buy * (1 - tax_rate) <= best_sell:
            continue  # not crossed (after tax) at all -- nothing to flip for this item

        total_units, total_cost, total_revenue = _match_crossed_orders(
            entry["buy"], entry["sell"], tax_rate, isk_budget)
        if total_units <= 0:
            continue

        net_profit = total_revenue - total_cost - (total_revenue * tax_rate)
        if net_profit <= 0:
            continue

        results.append({
            "type_id": type_id,
            "units": total_units,
            "avg_buy_price": total_cost / total_units,      # what you pay -- buying the sell orders
            "avg_sell_price": total_revenue / total_units,  # what you receive -- selling into the buy orders
            "best_competing_buy": best_buy,
            "best_competing_sell": best_sell,
            "net_profit": net_profit,
            "profit_pct": (net_profit / total_cost) if total_cost else 0,
            "total_capital_required": total_cost,
        })

    results.sort(key=lambda r: r["net_profit"], reverse=True)
    top = results[:top_n]
    _add_item_names(top)
    return {"results": top, "total_found": len(results), "fee_rate_source": fee_rate_source}


def _try_add_quick_haul_result(results, type_id, nearby_location_id, jumps, buy_orders, sell_orders,
                                tax_rate, isk_budget, direction):
    """
    buy_orders: existing BUY orders you'd sell into. sell_orders: existing
    SELL orders you'd buy from. Appends a result dict to `results` in
    place if profitable after tax (no broker fee either way -- filling
    existing orders, same reasoning as Instant Flips). direction is
    "buy_nearby_sell_hub" or "buy_hub_sell_nearby", so the template can
    show which leg is which.
    """
    if not buy_orders or not sell_orders:
        return
    best_buy = max(o["price"] for o in buy_orders)
    best_sell = min(o["price"] for o in sell_orders)
    if not _sanity_ok(best_buy, best_sell):
        return
    if best_buy * (1 - tax_rate) <= best_sell:
        return

    total_units, total_cost, total_revenue = _match_crossed_orders(
        buy_orders, sell_orders, tax_rate, isk_budget)
    if total_units <= 0:
        return

    net_profit = total_revenue - total_cost - (total_revenue * tax_rate)
    if net_profit <= 0:
        return

    results.append({
        "type_id": type_id,
        "nearby_location_id": nearby_location_id,
        "jumps": jumps,
        "direction": direction,
        "units": total_units,
        "avg_buy_price": total_cost / total_units,
        "avg_sell_price": total_revenue / total_units,
        "best_competing_buy": best_buy,
        "best_competing_sell": best_sell,
        "net_profit": net_profit,
        "profit_pct": (net_profit / total_cost) if total_cost else 0,
        "total_capital_required": total_cost,
    })


def scan_quick_haul(hub_name, isk_budget=DEFAULT_ISK_BUDGET, max_jumps=DEFAULT_MAX_JUMPS, top_n=QUICK_HAUL_TOP_N):
    """
    Third substrategy: a nearby-station instant flip. An existing sell
    order sitting at some OTHER station within max_jumps of the hub,
    bought and immediately hauled in to fill an existing buy order back
    at the hub -- or the reverse leg, an existing sell order AT the hub
    hauled out to fill a buy order at that nearby station. Unlike Instant
    Flip (same station, zero travel), this is a genuine haul, so results
    report which nearby station and how many jumps.

    Always anchors one leg at the HUB itself rather than matching every
    possible pair of nearby stations against each other -- a deliberate
    scope decision, not an oversight: it keeps "which trade is worth
    flying out for" simple (hub <-> one specific nearby station) instead
    of an unbounded number of nearby-to-nearby combinations, most of
    which would rarely be worth the extra travel over just trading at the
    hub directly anyway.

    The jump radius can spill into a neighboring region near a border
    system -- when it does, this fetches that extra region's order book
    too (market_universe.build_region_caches), so this can cost real
    extra ESI load and time on a first-ever scan at a given hub/radius.
    Everything it resolves along the way (the stargate graph, which
    stations sit in which system, which region each system belongs to)
    is cached permanently afterward -- only a brand new hub/radius
    combination pays that cost again.
    """
    _verify_hub_station(hub_name)
    hub_location_id = HUB_STATIONS[hub_name]
    hub_region_id = TRADE_HUBS[hub_name]
    tax_rate, _broker_rate, fee_rate_source = get_effective_fee_components()
    empty = {"results": [], "total_found": 0, "fee_rate_source": fee_rate_source}

    market_universe.ensure_station_names_cached([hub_location_id])
    hub_system_id = market_universe.get_location_system_id(hub_location_id)
    if not hub_system_id:
        return empty

    nearby_systems = market_universe.get_systems_within_jumps(hub_system_id, max_jumps)
    nearby_systems.pop(hub_system_id, None)  # the hub's own station is Instant Flip's territory
    if not nearby_systems:
        return empty

    nearby_station_ids = [
        sid for sid in market_universe.get_stations_in_systems(nearby_systems.keys())
        if sid != hub_location_id
    ]
    if not nearby_station_ids:
        return empty

    # Which regions do these nearby stations actually live in? Usually
    # just the hub's own region -- extra region fetches only happen when
    # the jump radius genuinely crosses a border.
    market_universe.ensure_system_regions_cached(nearby_systems.keys())
    conn = get_connection()
    cur = conn.cursor()
    placeholders = ",".join("?" for _ in nearby_station_ids)
    cur.execute(f"SELECT location_id, system_id FROM stations WHERE location_id IN ({placeholders})", nearby_station_ids)
    station_system = dict(cur.fetchall())
    conn.close()

    extra_regions = set()
    for sys_id in station_system.values():
        region_id = market_universe.get_system_region(sys_id)
        if region_id and region_id != hub_region_id:
            extra_regions.add(region_id)
    # One of those can be another hub's: Oursulaert is a few jumps from
    # Dodixie. That is kept for five minutes like any hub.
    hubs = [hub_name] + [hub for hub, region_id in TRADE_HUBS.items() if region_id in extra_regions]
    loaded, _stale_at = get_or_build_hubs(hubs)
    region_caches = {TRADE_HUBS[hub]: loaded[hub] for hub in hubs}
    extra_regions -= set(region_caches)
    if extra_regions:
        region_caches.update(market_universe.build_region_caches(extra_regions, allowed_type_ids=None))

    hub_station_cache = _station_orders(region_caches[hub_region_id], hub_location_id)
    by_station = {region_id: _orders_by_station(cache, nearby_station_ids)
                  for region_id, cache in region_caches.items()}

    results = []
    for location_id in nearby_station_ids:
        sys_id = station_system.get(location_id)
        if not sys_id:
            continue
        region_id = market_universe.get_system_region(sys_id)
        region_cache = by_station.get(region_id or hub_region_id)
        if not region_cache:
            continue  # that extra region's order book failed to fetch -- skip this station this round
        jumps = nearby_systems.get(sys_id)
        nearby_station_cache = region_cache[location_id]

        for type_id, nearby_entry in nearby_station_cache.items():
            hub_entry = hub_station_cache.get(type_id)
            if not hub_entry:
                continue
            _try_add_quick_haul_result(
                results, type_id, location_id, jumps,
                buy_orders=hub_entry["buy"], sell_orders=nearby_entry["sell"],
                tax_rate=tax_rate, isk_budget=isk_budget, direction="buy_nearby_sell_hub",
            )
            _try_add_quick_haul_result(
                results, type_id, location_id, jumps,
                buy_orders=nearby_entry["buy"], sell_orders=hub_entry["sell"],
                tax_rate=tax_rate, isk_budget=isk_budget, direction="buy_hub_sell_nearby",
            )

    results.sort(key=lambda r: r["net_profit"], reverse=True)
    top = results[:top_n]
    _add_item_names(top)
    for r in top:
        r["nearby_station_name"] = market_universe.get_station_name(r["nearby_location_id"]) or f"Location {r['nearby_location_id']}"
    return {"results": top, "total_found": len(results), "fee_rate_source": fee_rate_source}


def scan_station_trading(hub_name, isk_budget=DEFAULT_ISK_BUDGET, min_margin_pct=0.0,
                          min_daily_orders=MIN_DAILY_ORDER_COUNT, max_jumps=DEFAULT_MAX_JUMPS,
                          max_units_days_of_volume=DEFAULT_MAX_UNITS_DAYS_OF_VOLUME,
                          include_standing=True, progress=None):
    """
    Convenience wrapper -- runs the substrategies for one hub.
    progress(message), if given, is told what it is waiting for.

    `include_standing` adds the slow-order screener (the maintainer, 2026-10-30,
    step 3). It is separable because it is the only one that can spend
    ESI calls of its own: up to standing_orders.SLOW_CANDIDATE_POOL
    market-history lookups. ESI answers 100 of those a minute, so a first
    run at a new hub takes a few minutes; the answers then keep for a week.

    It is also the only substrategy allowed to fail without taking the
    scan with it. The other three are the page's reason to exist; this
    one is an addition, and a screener that errors should cost its own
    table, not the other three.
    """
    _orders, stale_at = get_or_build_hubs([hub_name])
    out = {
        # When the prices came in. The page used to say how old the shared
        # ones were, which a button on another page can make new.
        "prices_at": stale_at - _STATION_CACHE_TTL_SECONDS,
        "margin": scan_margin_trades(hub_name, isk_budget=isk_budget, min_margin_pct=min_margin_pct,
                                      min_daily_orders=min_daily_orders,
                                      max_units_days_of_volume=max_units_days_of_volume,
                                      progress=progress),
        "flips": scan_instant_flips(hub_name, isk_budget=isk_budget),
        "haul": scan_quick_haul(hub_name, isk_budget=isk_budget, max_jumps=max_jumps),
        "standing": None,
    }
    if include_standing:
        import standing_orders
        try:
            out["standing"] = standing_orders.find_standing_candidates(
                hub_name, isk_budget=isk_budget, progress=progress)
        except Exception as exc:
            traceback.print_exc()
            # Named, not swallowed: an empty table and a broken one look
            # identical otherwise, and "no candidates" is a finding while
            # "it crashed" is a bug waiting to be ignored.
            out["standing"] = {"results": [], "total_found": 0, "pool_checked": 0,
                               "fee_rate_source": None, "rejected": {},
                               "error": f"{type(exc).__name__}: {exc}"}
    return out


if __name__ == "__main__":
    for hub in TRADE_HUBS:
        print(f"\n=== {hub} station trading ===")
        data = scan_station_trading(hub)
        print(f"Margin trades: {data['margin']['total_found']} found, top {len(data['margin']['results'])} shown")
        for r in data["margin"]["results"][:10]:
            print(f"  {r['name']}: buy {r['my_buy_price']:.2f} / sell {r['my_sell_price']:.2f}, "
                  f"{r['margin_pct']*100:.1f}% margin, {r['net_profit_per_unit']:,.2f}/unit")
        print(f"Instant flips: {data['flips']['total_found']} found, top {len(data['flips']['results'])} shown")
        for r in data["flips"]["results"][:10]:
            print(f"  {r['name']}: buy {r['avg_buy_price']:.2f} / sell {r['avg_sell_price']:.2f}, "
                  f"{r['units']} units, {r['net_profit']:,.2f} net profit")
        print(f"Quick haul: {data['haul']['total_found']} found, top {len(data['haul']['results'])} shown")
        for r in data["haul"]["results"][:10]:
            print(f"  {r['name']}: {r['direction']}, {r['jumps']} jumps via {r['nearby_station_name']}, "
                  f"{r['units']} units, {r['net_profit']:,.2f} net profit")
