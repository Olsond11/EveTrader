"""
industry_calculator.pricing -- adjusted-prices cache, per-system industry
cost indices, material cost-basis-first/market-fallback pricing, and the
EIV-based install (job) cost estimate. Pulled out of the original flat
industry_calculator.py during the 2026-09 package split (see
PACKAGING_PLAN.md) -- purely a physical move, no behavior changed.

`import industry_calculator as _ic` below is NOT for reaching sibling
submodules (those are plain `from .other import name`) -- it exists so
calls to the small set of names regression tests monkeypatch directly on
the package (e.g. `ic.price_materials = fake_fn`, `ic.MARKET_PRICES_CACHE_PATH
= tmp_path`) still see the patched value. Patching `industry_calculator.X`
only rewrites the `__init__.py` re-export copy of X, not this submodule's
own module-global -- so even a call from within THIS file to a function
also defined in THIS file must go through `_ic.X(...)` if X is ever
patched externally. Only the names confirmed via
`grep -rn "ic\\.[A-Za-z_]* *=" regression_tests/` are qualified this way;
everything else is an ordinary unqualified call, since nothing tests it
via monkeypatching today.
"""
import json
import math
import os
import time
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

import db
from db import get_connection
import esi_client
import hauler_config
import market_browser
import market_history
import market_universe
import report

import industry_calculator as _ic
from .constants import (
    MANUFACTURING_ACTIVITY_ID,
    COPYING_ACTIVITY_ID,
    INVENTION_ACTIVITY_ID,
    ACTIVITY_COST_INDEX_NAMES,
    DEFAULT_FACILITY_TAX_RATE,
    DEFAULT_SCC_SURCHARGE_RATE,
    get_facility_tax_rate,
    get_scc_surcharge_rate,
    MARKET_PRICES_CACHE_TTL_SECONDS,
    COST_INDEX_MAX_AGE_SECONDS,
)

# ---------------------------------------------------------------------------
# Adjusted prices (EIV inputs) -- cached to disk, same pattern as
# market_universe's category_cache.json (bulk, slow-changing reference data)
# ---------------------------------------------------------------------------

# What was last read from the file, and which file that was. Each job's install
# cost asks for all 17,000 of them, and one Opportunities list prices some 800
# jobs: reading them anew every time was five and a half of its six seconds
# (2026-12-28).
_ADJUSTED = {"file": None, "built_at": 0, "prices": None}


# What EVE didn't answer when it was asked, and when that was. The two figures
# every job fee is made of are asked for from inside a page, by hundreds of rows
# in turn. Until 2026-12-28 an EVE that was down when yesterday's had just run
# out took all of Production with it. The last ones do until it answers: they
# move by a few per cent in a week.
_NO_ANSWER = {}
ASK_AGAIN_SECONDS = 5 * 60


def _ask_eve(what, fetch):
    """fetch(), or None when EVE doesn't answer, or didn't ASK_AGAIN_SECONDS ago."""
    if time.time() - _NO_ANSWER.get(what, 0) < ASK_AGAIN_SECONDS:
        return None
    try:
        found = fetch()
        if not found:
            raise ValueError("it gave an empty list")       # a day of those would be a day without fees
    except (requests.RequestException, ValueError) as exc:
        _NO_ANSWER[what] = time.time()
        print(f"EVE didn't answer about the {what}, so the last ones are used: {exc}")
        return None
    _NO_ANSWER.pop(what, None)
    return found


def _load_adjusted_prices_cache(any_age=False):
    path = _ic.MARKET_PRICES_CACHE_PATH
    try:
        stat = os.stat(path)
        file = (str(path), stat.st_mtime_ns, stat.st_size)
        if _ADJUSTED["file"] != file:
            with open(path, "r") as f:
                cached = json.load(f)
            _ADJUSTED.update(file=file, built_at=cached.get("built_at", 0),
                             prices={int(k): v for k, v in cached["adjusted_price_by_type_id"].items()})
    except (json.JSONDecodeError, OSError):
        return None
    if not any_age and time.time() - _ADJUSTED["built_at"] > MARKET_PRICES_CACHE_TTL_SECONDS:
        return None
    return _ADJUSTED["prices"]


def _save_adjusted_prices_cache(adjusted_price_by_type_id):
    with open(_ic.MARKET_PRICES_CACHE_PATH, "w") as f:
        json.dump({
            "built_at": time.time(),
            "adjusted_price_by_type_id": adjusted_price_by_type_id,
        }, f)
    # On Windows two files written in the same hundredth of a second have the
    # same time, and this one can be the size of the last.
    _ADJUSTED["file"] = None


def get_adjusted_prices(force_refresh=False):
    """
    {type_id: adjusted_price} for every tradeable item, refreshed at most
    once every MARKET_PRICES_CACHE_TTL_SECONDS. adjusted_price (NOT live
    market price) is what CCP's own job-cost formula uses for EIV -- see
    module docstring. The last ones there were when EVE doesn't answer, and
    none at all when there weren't any: then no job fee is known.
    """
    if not force_refresh:
        cached = _load_adjusted_prices_cache()
        if cached is not None:
            return cached

    rows = _ask_eve("adjusted prices", esi_client.fetch_market_prices)
    if rows is None:
        return _load_adjusted_prices_cache(any_age=True) or {}
    adjusted_price_by_type_id = {
        r["type_id"]: r["adjusted_price"] for r in rows if r.get("adjusted_price") is not None
    }
    _save_adjusted_prices_cache(adjusted_price_by_type_id)
    return adjusted_price_by_type_id


# ---------------------------------------------------------------------------
# System cost indices
# ---------------------------------------------------------------------------

def sync_industry_cost_indices():
    """
    Fetches ESI's /industry/systems/ (public, no auth, one call covering
    every system in the game) and fully replaces industry_cost_indices --
    same "always a complete snapshot, no natural per-row unchanged check"
    reasoning as esi_client.store_character_assets. Cost indices move
    slowly but do move (they're based on actual industry activity per
    system over the past 28 days), so this is meant to be re-run
    periodically -- see get_cost_index's staleness check for how that
    happens automatically without a separate scheduler.
    """
    conn = get_connection()
    cur = conn.cursor()
    fetched_at = time.time()

    rows_to_insert = []
    for entry in esi_client.fetch_industry_cost_indices():
        system_id = entry["solar_system_id"]
        for ci in entry.get("cost_indices", []):
            rows_to_insert.append((system_id, ci["activity"], ci["cost_index"], fetched_at))

    if not rows_to_insert:
        conn.close()
        return 0                        # keep the ones there are
    cur.execute("DELETE FROM industry_cost_indices")
    cur.executemany(
        "INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, ?, ?, ?)",
        rows_to_insert,
    )
    conn.commit()
    conn.close()
    return len(rows_to_insert)


def get_cost_index(system_id, activity_name="manufacturing", max_age_seconds=COST_INDEX_MAX_AGE_SECONDS):
    """
    Cached cost_index for one system+activity, auto-refreshing the WHOLE
    table first if it is older than max_age_seconds. When EVE doesn't
    answer, the old one does. Returns None if the system has no cost index
    on record for this activity -- a real, valid answer (not every system
    supports every activity), not a failure.
    """
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        "SELECT cost_index, fetched_at FROM industry_cost_indices WHERE system_id = ? AND activity_name = ?",
        (system_id, activity_name),
    )
    row = cur.fetchone()
    # The table comes in one go. A system that isn't in a fresh one isn't in
    # the next one either, and asking for each of its rows was a megabyte each.
    fetched_at = row[1] if row else cur.execute("SELECT MAX(fetched_at) FROM industry_cost_indices").fetchone()[0]
    conn.close()

    if fetched_at is not None and time.time() - fetched_at <= max_age_seconds:
        return row[0] if row else None

    _ask_eve("cost indices", _ic.sync_industry_cost_indices)

    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        "SELECT cost_index FROM industry_cost_indices WHERE system_id = ? AND activity_name = ?",
        (system_id, activity_name),
    )
    row = cur.fetchone()
    conn.close()
    return row[0] if row else None


def _get_blueprint_system_id(location_id):
    """
    Solar system_id for a blueprint's station/structure, used to look up
    its local cost index. Player structures (the common case for serious
    manufacturing) resolve here once market_universe.
    ensure_station_names_cached has successfully resolved that
    structure's name (needs esi-universe.read_structures.v1 granted AND
    actual docking access -- see that function's docstring); until then,
    or if it never resolves, this is NULL. Caller falls back to the
    selected hub's own system as an approximation when this is None --
    see get_build_vs_buy.

    A corp blueprint's location is its Office, so it is placed first.
    """
    location_id = report.station_of(location_id)
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT system_id FROM stations WHERE location_id = ?", (location_id,))
    row = cur.fetchone()
    conn.close()
    return row[0] if row and row[0] is not None else None


# ---------------------------------------------------------------------------
# Material pricing -- cost-basis-first, market-fallback-second
# ---------------------------------------------------------------------------

def sale_price(sell_orders, hub_name, type_id):
    """
    (price, asking) -- what one unit he makes would sell for at this hub.

    The lowest sell order at the hub's own station, unless people have lately
    been paying a good deal less than that: see market_history.price_to_expect.
    `asking` is then that lowest order, for the page to say so, and otherwise
    None. (None, None) when nobody is selling any. An order out of as_orders has
    what people did pay, and there is nothing to weigh it against.

    EVERY PAGE THAT PRICES SOMETHING TO SELL AFTER BUILDING IT ASKS HERE.
    Buying is another matter: what a material costs is what they ask for it.
    """
    orders = _sell_orders_at_hub_station(sell_orders or [], hub_name)
    lowest = min((o["price"] for o in orders), default=None)
    if any(o.get("paid") for o in orders):
        return lowest, None
    return market_history.price_to_expect(
        market_universe.HUBS.get(hub_name), type_id, lowest)


def _sell_orders_at_hub_station(sell_orders, hub_name):
    """
    Filters a list of sell orders (each carrying "location_id" and
    "price" -- the shape used both by the shared hub_caches snapshot and
    by market_browser.get_item_order_book's enriched order rows) down to
    just the orders sitting at hub_name's actual named trade-hub station
    (station_trading.HUB_STATIONS), dropping every other station in that
    hub's region.

    The maintainer, 2026-08-30: "For opportunities and manufacturing shipping
    lists. It seems to pull prices from any stations. I would like it to
    just focus on hubs." Every material/product price in this file comes
    from either the shared 5-hub cache (station_trading.peek_full_hub_caches,
    fetched per REGION -- see market_universe.HUBS, all of The Forge for
    "Jita", not just Jita IV - Moon 4) or market_browser.get_item_order_book's
    own live per-item fetch (same region-wide ESI endpoint underneath) --
    so both sources need this same filter applied before a price gets
    used, not just one. station_trading.py's own scan functions
    (_station_orders) already draw this exact same line for their own
    station-trading strategies; this is that same convention applied
    here for the first time.

    Returns the list unfiltered if hub_name isn't a known hub, or if
    station_trading doesn't expose HUB_STATIONS at all -- the latter is a
    real case in this codebase's own test suite, which regularly swaps in
    a bare/partial fake station_trading module via sys.modules to dodge
    that module's heavier real dependencies (see e.g.
    test_install_cost_unknown.py); getattr keeps this helper working
    against that established pattern instead of every such test needing
    to also stub HUB_STATIONS. Fails open to previous (unfiltered)
    behavior rather than silently pricing nothing.
    """
    import station_trading  # lazy -- avoids any import-cycle risk, same reasoning as this file's other hub_caches callers
    location_id = getattr(station_trading, "HUB_STATIONS", {}).get(hub_name)
    if location_id is None:
        return sell_orders
    return [o for o in sell_orders if o.get("location_id") == location_id]


def _fill_sell_orders(sell_orders, qty_needed):
    """
    Walks a sell-order list cheapest-first, consuming whole orders until
    qty_needed units are covered. The maintainer, 2026-08-30: "is there a way to
    break it down to fill the entire order? If you need to buy it at
    multiple prices, calculate those in and show it." Previously every
    material was priced as qty_needed * (the single cheapest order's
    price) -- fine when that order alone has enough volume, but a real
    understatement whenever it doesn't, which is more likely now that
    prices are read from just one hub's own station (see
    _sell_orders_at_hub_station above) rather than its whole region.

    Returns (total_cost, qty_filled, tiers, qty_short):
      - total_cost: for ALL of qty_needed. What the book can't fill is
        counted at the dearest order there is, and qty_short says how many
        that was, for the page to say so too. 0.0 with nothing on sale.
      - tiers: [{"qty": ..., "price": ...}, ...], cheapest first, in the
        exact order those units would actually be bought.
      - qty_short: how many of qty_needed units had no order left to
        price at all once the book ran dry. 0 means fully covered.

    Until 2026-12-24 the missing ones were left out of total_cost, so they
    were free. Ten 425mm Railgun I with one on sale at 2,800,000 came to
    2,800,000, and the ten 425mm Railgun II made from them showed a profit
    of 8.9 million where there was a loss of 16.3.
    """
    tiers = []
    total_cost = 0.0
    qty_filled = 0
    for order in sorted(sell_orders, key=lambda o: o["price"]):
        if qty_filled >= qty_needed:
            break
        take = min(qty_needed - qty_filled, order["volume_remain"])
        if take <= 0:
            continue
        tiers.append({"qty": take, "price": order["price"]})
        total_cost += take * order["price"]
        qty_filled += take
    qty_short = qty_needed - qty_filled
    if tiers:
        total_cost += qty_short * tiers[-1]["price"]
    return total_cost, qty_filled, tiers, qty_short


def _holdings(character_id, location_id, restrict_to_usable):
    """Tracked stock by type, worked out once per page however many blueprints it prices."""
    return db.remembered(
        ("holdings", character_id, location_id, restrict_to_usable),
        lambda: report._get_reconciled_holdings_by_type(
            character_id=character_id, usable_at_location_id=location_id,
            restrict_to_usable=restrict_to_usable))[0]


def _report_failed_lookups(failures, asked, hub_name):
    """
    Say in the log why some prices could not be looked up.

    ESI being down, busy or out of budget is one line however many
    materials it hit. ANYTHING ELSE IS A BUG IN THIS APP and gets its
    traceback: a NameError in here once showed on the page as "no sell
    orders", and cost a session to find.
    """
    by_kind = {}
    for type_id, exc in failures.items():
        by_kind.setdefault(type(exc), []).append((type_id, exc))
    for kind, hits in by_kind.items():
        type_id, exc = hits[0]
        print(f"Prices: couldn't look up {len(hits)} of {asked} material(s) at "
              f"{hub_name}: {kind.__name__}: {exc}")
        if not issubclass(kind, (requests.exceptions.RequestException,
                                 market_browser.RateLimited)):
            print(f"Prices: that is a fault in the app, not in ESI (type_id {type_id}):\n"
                  + "".join(traceback.format_exception(kind, exc, exc.__traceback__)))


def price_materials(requirements, hub_name, hub_caches=None, character_id=None,
                    location_id=None, owned_breakdown=None, include_corp=None,
                    build_location_stock_only=None, reserved_by_type=None,
                    ignore_holdings=False):
    """
    Per the maintainer (2026-08-21): price each material's needed quantity from
    what you actually paid first -- reuses
    report._get_reconciled_holdings_by_type, the SAME avg-cost numbers
    already shown on the Holdings table (real FIFO cost basis against
    your actual buy transactions) -- and only fall back to the live
    lowest sell price at `hub_name` for whatever quantity that doesn't
    cover. A material you've never bought/held falls back 100% to
    market; one you're sitting on plenty of comes 100% from cost basis;
    most real cases land somewhere in between (blended per material).

    Note: the cost-basis unit cost here is the raw lot cost only, without
    the prorated buy-side broker fee report.get_holdings_with_cost_basis
    folds into ITS OWN breakeven numbers -- left out here to keep this
    function's only dependency the shared holdings plumbing, not the
    proration math too. A small, consistently-in-the-safe-direction
    (slight underestimate of true cost) simplification, same spirit as
    this app's other documented approximations.

    hub_caches, if given, is station_trading's shared full-hub-cache
    snapshot (station_trading.peek_full_hub_caches()'s return shape --
    {hub_name: {type_id: {"buy": [...], "sell": [...], "liquid": bool}}})
    -- when present, market-fallback prices are read from THAT instead of
    live per-item ESI calls. Added for scan_manufacturing_opportunities,
    which needs to price materials across potentially 100+ blueprints in
    one pass -- looping the live-fetch path below across that many
    blueprints would mean hundreds of individual ESI calls per scan, real
    429 risk against the market-orders rate limit (the exact problem
    undercut_check.get_order_book_for_check already solved for My Orders
    the same way: read the shared cache first, never trigger your own
    build). The single-item Production page keeps using the default
    (hub_caches=None) live-fetch path -- accurate and cheap enough at the
    scale of one blueprint's handful of materials.

    Either source's sell orders are filtered down to just hub_name's own
    trade-hub station before pricing (_sell_orders_at_hub_station) and
    then walked cheapest-first to actually cover the real remaining
    shopping need (_fill_sell_orders) rather than pricing the whole
    quantity at a single best price -- see both helpers' docstrings;
    the maintainer, 2026-08-30.

    Before that market fallback, whatever's left after cost basis is
    ALSO checked against report._get_untracked_asset_qty_by_type() --
    real character_assets stock (NPC loot, mission rewards, salvage,
    anything received outside a market buy) that has no lot to draw a
    real cost from. The maintainer, 2026-08-30: "Does the shopping list ever look
    at inventory obtained outside the market? Like NPC drops?" /
    "I would like to include them at market rate" -- that quantity is
    now subtracted from what you're told to actually go buy
    (qty_from_market), valued at the hub's current best sell price for
    total-cost accounting (qty_from_untracked_assets / untracked_unit_cost
    below) rather than left invisible or double-counted. It's priced at
    a single best-ask "market rate", not walked across tiers like a real
    purchase would be -- you're not actually placing this order, so
    there's no real fill depth to consume.

    Returns (line_items, total_cost). Each line item: {type_id, name,
    quantity, qty_from_cost_basis, cost_basis_unit_cost,
    qty_from_untracked_assets, untracked_unit_cost,
    untracked_price_unavailable, qty_from_market, market_unit_cost,
    market_price_tiers, market_depth_short, line_cost,
    market_unavailable, usual_unit_cost}. qty_from_market is the REAL remaining amount to
    go buy (already net of both cost-basis and untracked-asset stock).
    market_unit_cost, when set, is the WEIGHTED AVERAGE price over all of
    qty_from_market (not just the best order's price) --
    existing callers that only ever read market_unit_cost/line_cost
    (e.g. price_materials_at_hubs) keep working unchanged, now with a
    more accurate number. market_unavailable is True only when NOT ONE
    unit of qty_from_market is for sale. usual_unit_cost is then what each
    of them counts at in line_cost: what people have lately paid for it there
    (market_history.usual_price), or None when that isn't known either and
    they aren't in the cost (unpriced()). market_depth_short (0
    normally) is how many units the station's book didn't have enough
    depth to cover even though SOME were priced. Those are in the cost, at
    the dearest order there is (see _fill_sell_orders), and every page
    marks them (the "N short" tag). market_lookup_failed says WHICH KIND of
    market_unavailable it is: True when the order book could not be
    fetched, so "no sell orders" would be a claim nobody checked. Only
    the live path can set it. untracked_price_unavailable mirrors
    market_unavailable for the untracked-asset portion: True when there
    was untracked stock to value but no live sell order to value it
    against, nor anybody who bought one there in the last month (still
    doesn't need buying either way -- just can't be priced for the cost
    total, so a list that ranks by cost has to leave it out: unpriced()).

    character_id, if given, restricts "already have it" (both cost-basis
    and untracked-asset stock) to just that one character instead of every
    synced character pooled together (the maintainer, 2026-09-07 -- see
    report._get_reconciled_holdings_by_type's own docstring for the
    Tritanium discrepancy this fixes). Defaults to None (pooled across
    every character, the original behavior).
    """
    # The maintainer, 2026-10-13: "I have been short on some items when I go to
    # build" -> "Is there a way to add an option where it will only look
    # at the build location for material?". When on (the default), stock
    # counts as already-owned only if a job at location_id could actually
    # consume it: loose in that hangar, not in a ship or a container, not
    # at another station. None means read the saved setting, so every
    # caller follows the toggle without threading it through by hand.
    if build_location_stock_only is None:
        build_location_stock_only = db.is_build_location_stock_only()

    # ignore_holdings prices EVERY requirement at the market, as though
    # the hangar were empty -- REPLACEMENT cost rather than what he paid
    # (BUILD_PROFITABILITY_PLAN.md, decision 1, the maintainer 2026-10-26).
    #
    # The two answer different questions and both are real. "What will
    # this batch cost me out of pocket" wants the cost basis, which is
    # the default and what the shopping list has always used. "Is this
    # line still worth running" wants replacement cost, because every
    # unit built has to be replaced at today's price to keep selling --
    # judge that on minerals bought cheap months ago and a line can stop
    # being viable while still looking profitable.
    #
    # Done HERE rather than in a second pricing function on purpose:
    # everything else about the two is identical -- the same station
    # filtering, the same cheapest-first order walking, the same
    # market_unavailable reporting -- and a parallel copy would drift.
    holdings_by_type = {}
    if not ignore_holdings:
        holdings_by_type = _holdings(character_id, location_id, build_location_stock_only)
    # location_id (2026-10-03), when given, restricts CORP stock to what's
    # actually at that station, and drops anything in asset safety. The maintainer:
    # "It says 1,263,708 already owned of tritanium and I can't find it" --
    # it was a real corp Office stack at a station where he owns no
    # blueprints, being subtracted from what he was told to buy for a build
    # in another region. A corp hangar spans every station the corp holds an
    # office in, so with no station to check against, "already owned" quietly
    # meant "exists somewhere in the corp".
    #
    # None preserves the previous behaviour exactly (count it all, filter
    # nothing) for callers with no single build station to speak of.
    # owned_breakdown, if a dict is passed in, is filled with WHERE the
    # uncounted stock is, so a caller can show it rather than silently
    # dropping it -- see get_shopping_list.
    # Untracked assets are "already owned" too, so replacement pricing
    # has to drop them for the same reason it drops cost basis -- stock
    # on the shelf is not a price.
    untracked_qty_by_type = {}
    if not ignore_holdings:
        untracked_qty_by_type, _owned_detail = db.remembered(
            ("untracked", character_id, location_id, include_corp, build_location_stock_only),
            lambda: report._get_untracked_asset_qty_by_type(
                character_id=character_id, location_id=location_id, return_breakdown=True,
                include_corp=include_corp, restrict_to_usable=build_location_stock_only))
        if owned_breakdown is not None:
            owned_breakdown.update(_owned_detail)

    # Only fetch a live order book for materials that actually need one --
    # skip the ESI round-trip entirely for anything fully covered by cost
    # basis. Concurrent for whatever's left, same reasoning as
    # market_browser.get_item_order_book_all_hubs. Untracked-asset stock
    # still needs a price fetch too (to value it "at market rate" even
    # though nothing will actually be bought), so this stays keyed on the
    # same "anything left after cost basis" condition either way.
    need_market_price = [
        r for r in requirements
        if r["quantity"] > holdings_by_type.get(r["type_id"], (None, 0, 0, 0))[1]
    ]

    market_books = {}
    failed_lookups = {}
    if need_market_price and hub_caches is not None:
        hub_book = hub_caches.get(hub_name, {})
        for r in need_market_price:
            entry = hub_book.get(r["type_id"])
            all_sell_orders = entry.get("sell") if entry else []
            market_books[r["type_id"]] = _sell_orders_at_hub_station(all_sell_orders or [], hub_name)
    elif need_market_price:
        with ThreadPoolExecutor(max_workers=10) as pool:
            futures = {
                pool.submit(market_browser.get_item_order_book, r["type_id"], hub_name): r["type_id"]
                for r in need_market_price
            }
            for future in as_completed(futures):
                type_id = futures[future]
                try:
                    book = future.result()
                    market_books[type_id] = _sell_orders_at_hub_station(book["sell_orders"], hub_name)
                except Exception as exc:
                    # One material must not take the page down, but a
                    # failed lookup is not an empty order book either.
                    market_books[type_id] = []
                    failed_lookups[type_id] = exc
        if failed_lookups:
            _report_failed_lookups(failed_lookups, len(need_market_price), hub_name)

    # What people have lately paid, for what nobody is selling (2026-12-27).
    # Quantum Microprocessor was sold out at Dodixie one morning, 4,347 of
    # them having gone two days before, and "can't price this" was all the app
    # had to say about every Tech 2 item with one in it. Not for one that
    # couldn't be looked up, nor at a hub whose prices aren't loaded: nobody
    # knows that there are none.
    looked = hub_caches is None or bool(hub_caches.get(hub_name))
    usual = lambda type_id: None if type_id in failed_lookups or not looked else _lately_paid(hub_name, type_id)

    # reserved_by_type (the maintainer, 2026-10-25, step 2): quantities another
    # build has already laid claim to, treated as if they weren't in the
    # hangar at all. Stock reserved for a build you haven't started is
    # exactly as unavailable to THIS list as stock at another station --
    # which is why it is subtracted here, next to the location filter
    # above, rather than netted off the answer afterwards.
    #
    # It eats into cost-basis stock first and untracked assets second,
    # in the same order this function spends them, so what's left over
    # is the same stock the list would have reached for anyway.
    reserved_by_type = reserved_by_type or {}

    line_items = []
    total_cost = 0.0
    for r in requirements:
        type_id, quantity = r["type_id"], r["quantity"]
        _, held_qty, held_avg_cost, _ = holdings_by_type.get(type_id, (None, 0, 0.0, 0.0))

        untracked_available = untracked_qty_by_type.get(type_id, 0)
        reserved = reserved_by_type.get(type_id, 0)
        if reserved:
            taken_from_held = min(held_qty, reserved)
            held_qty -= taken_from_held
            untracked_available = max(0, untracked_available - (reserved - taken_from_held))

        qty_from_cost_basis = min(quantity, held_qty)
        remaining_after_cost_basis = quantity - qty_from_cost_basis

        qty_from_untracked_assets = min(remaining_after_cost_basis, untracked_available)
        qty_from_market = remaining_after_cost_basis - qty_from_untracked_assets

        line_cost = qty_from_cost_basis * held_avg_cost
        sell_orders = market_books.get(type_id) or []

        untracked_unit_cost = None
        untracked_price_unavailable = False
        if qty_from_untracked_assets > 0:
            worth = min((o["price"] for o in sell_orders), default=None)
            if worth is None:
                # It counted as free: with 1,065 Phenolic Composites in the
                # hangar and none for sale at Dodixie, a component made of them
                # looked like a 68% profit.
                worth = usual(type_id)
            if worth is None:
                untracked_price_unavailable = True
            else:
                untracked_unit_cost = worth
                line_cost += qty_from_untracked_assets * worth

        market_unit_cost = None
        market_price_tiers = []
        market_depth_short = 0
        market_unavailable = False
        usual_unit_cost = None

        if qty_from_market > 0:
            tier_cost, qty_priced, tiers, qty_short = _fill_sell_orders(sell_orders, qty_from_market)
            if qty_priced == 0:
                market_unavailable = True
                usual_unit_cost = usual(type_id)
                line_cost += qty_from_market * (usual_unit_cost or 0.0)
            else:
                market_unit_cost = tier_cost / qty_from_market
                market_price_tiers = tiers
                market_depth_short = qty_short
                line_cost += tier_cost

        line_items.append({
            "type_id": type_id, "name": r["name"], "quantity": quantity,
            "qty_from_cost_basis": qty_from_cost_basis,
            "cost_basis_unit_cost": held_avg_cost if qty_from_cost_basis else None,
            "qty_from_untracked_assets": qty_from_untracked_assets,
            "untracked_unit_cost": untracked_unit_cost,
            "untracked_price_unavailable": untracked_price_unavailable,
            "qty_from_market": qty_from_market, "market_unit_cost": market_unit_cost,
            "market_price_tiers": market_price_tiers, "market_depth_short": market_depth_short,
            "line_cost": line_cost, "market_unavailable": market_unavailable,
            "usual_unit_cost": usual_unit_cost,
            "market_lookup_failed": type_id in failed_lookups,
        })
        total_cost += line_cost

    return line_items, total_cost


def _lately_paid(hub_name, type_id):
    """What people have lately paid for one at this hub, or None."""
    return market_history.usual_price(
        market_history.peek_history(market_universe.HUBS.get(hub_name), type_id, days=30))


def cheapest_original(blueprint_type_id, hub_name, hub_caches):
    """
    {"price", "hub", "at_hub"} of the cheapest one for sale in the hubs' regions,
    this one's if it is as cheap there. None when no hub's region has one. The
    market only sells originals, and most of these from EVE's own stations.
    """
    orders = [(order["price"], name != hub_name, order["location_id"] != market_universe.HUB_STATIONS.get(name), name)
              for name, book in hub_caches.items() for order in (book.get(blueprint_type_id) or {}).get("sell") or ()]
    if not orders:
        return None
    price, _another, elsewhere, name = min(orders)
    return {"price": price, "hub": name, "at_hub": not elsewhere}


def as_orders(prices, hub_name):
    """{type_id: price} in the shape the market is kept in, one endless order of each, for the days that aren't today."""
    station = market_universe.HUB_STATIONS.get(hub_name)
    return {hub_name: {type_id: {"liquid": True, "buy": [], "sell": [
        {"price": price, "volume_remain": 10 ** 12, "location_id": station, "paid": True}]}
        for type_id, price in prices.items()}}


def unpriced(line_items):
    """The names of what has no price, bought or in the hangar: the cost is without it."""
    return [li["name"] for li in line_items
            if (li.get("market_unavailable") and li.get("usual_unit_cost") is None) or li.get("untracked_price_unavailable")]


def short_parts(line_items):
    """[{"name", "short", "price", "none"}] for what there isn't enough of on
    sale, or with "none" nothing at all. The missing ones are in the cost at
    `price` each, the dearest there is or what people have lately paid; a list
    that shows only the total has to say so (the "short" tag)."""
    return [{"name": li["name"], "short": li["qty_from_market"] if li["market_unavailable"] else li["market_depth_short"],
             "price": li["usual_unit_cost"] if li["market_unavailable"] else li["market_price_tiers"][-1]["price"],
             "none": li["market_unavailable"]}
            for li in line_items if li["market_depth_short"] or li.get("usual_unit_cost") is not None]


def price_materials_cheapest_hub(requirements, build_hub_name, character_id=None,
                                 location_id=None, build_location_stock_only=None):
    """
    Alternative to price_materials(): instead of buying every material at
    build_hub_name, source EACH material from whichever of the 5 tracked
    hubs currently has the cheapest sell price, and add an estimated
    for any material that's cheapest somewhere other than
    build_hub_name.

    TRANSPORT IS NOT COSTED (2026-12-01). This used to add an estimated
    third-party courier fee per material. The maintainer moves his own goods, so
    that fee was modelling a service he does not buy, and he asked for
    the courier fee model to go. What remains is still worth having --
    "Isogen is cheaper at Rens" is true whoever flies it -- but the
    totals below are MATERIALS ONLY and the caller has to say so. A
    saving shown against the build hub is a saving before you have moved
    anything. Cost-basis-first still
    applies exactly like price_materials (stock you already hold is never
    re-bought, regardless of hub), so the two functions only ever differ
    on the qty_from_market portion.

    This is a genuinely different question from price_materials' hub
    fallback: that function prices market-fallback quantity AT
    build_hub_name only (accurate for "what does it cost to buy
    everything right here"); this one asks "would it be cheaper to buy
    the cheap stuff elsewhere and pay to ship it in" -- the two are meant
    to be shown side by side so you can compare, not merged into one
    number.

    Reads from station_trading's shared 5-hub order-book snapshot
    (peek_full_hub_caches()) rather than live per-item ESI calls --
    checking 5 hubs per material would mean 5x the ESI calls of
    price_materials' single-hub live-fetch path for the same shopping
    list, which isn't worth paying unless that cache happens to already
    be warm (same reasoning as scan_manufacturing_opportunities). Returns
    None -- not a degraded/partial result -- if the shared cache isn't
    warm right now, so callers can fall back to showing single-hub
    pricing only rather than a comparison built on stale-or-missing data.

    Returns {line_items, total_material_cost,
    total_cost}. Each line item: {type_id, name, quantity,
    qty_from_cost_basis, cost_basis_unit_cost, qty_from_untracked_assets,
    untracked_unit_cost, untracked_price_unavailable, qty_from_market,
    market_unit_cost, market_price_tiers, market_depth_short, source_hub,
    line_cost, market_unavailable} -- source_hub
    are None/0.0 for a line fully covered by cost basis (qty_from_market
    == 0). A material that isn't sellable at ANY of the 5 hubs' own
    trade-hub stations right now (market_unavailable) contributes 0 to
    total_cost for its market portion, same "don't guess" convention as
    price_materials -- the line item still shows so it's visible, not
    silently dropped.

    Each hub's own eligibility (and the "cheapest hub" ranking itself) is
    based on that hub's own trade-hub station only, not its whole region
    -- same _sell_orders_at_hub_station filter price_materials applies --
    and once a hub is chosen, the actual cost to fill qty_from_market
    there is computed by walking that station's order book
    (_fill_sell_orders) rather than assuming unlimited depth at the
    single best price. The maintainer, 2026-08-30.

    Same untracked-asset handling as price_materials (the maintainer, 2026-08-30:
    "Does the shopping list ever look at inventory obtained outside the
    market? Like NPC drops?" / "I would like to include them at market
    rate") -- whatever's left after cost basis is first checked against
    report._get_untracked_asset_qty_by_type(); any of it covered from
    that untracked stock is subtracted from qty_from_market (so it's
    never shown as needing to be bought OR hauled in) and valued at the
    CHEAPEST of the 5 hubs' current best ask, matching this function's
    own "source from wherever's cheapest" spirit -- never bills a hauler
    fee for it either, since nothing is actually being shipped for stock
    you already have.

    character_id -- same "already have it" scoping as price_materials'
    own character_id param; defaults to None (pooled across every synced
    character, the original behavior).
    """
    import station_trading  # lazy -- avoids any import-cycle risk, same reasoning as undercut_check.py
    hub_caches = station_trading.peek_full_hub_caches()
    if hub_caches is None:
        return None

    # Same already-owned rule as price_materials above -- this is the
    # SAME shopping list priced a different way, so the two must agree on
    # what the maintainer already has or the "hauled in instead" total would quietly
    # assume more stock on hand than the main one.
    if build_location_stock_only is None:
        build_location_stock_only = db.is_build_location_stock_only()
    holdings_by_type = _holdings(character_id, location_id, build_location_stock_only)
    untracked_qty_by_type = report._get_untracked_asset_qty_by_type(
        character_id=character_id, location_id=location_id,
        restrict_to_usable=build_location_stock_only)

    def _cheapest_hub_and_orders(type_id):
        """(best_hub, best_price, that hub's own station-filtered sell orders), or (None, None, [])."""
        best_hub, best_price = None, None
        for hub_name, hub_book in hub_caches.items():
            entry = hub_book.get(type_id)
            sell_orders = _sell_orders_at_hub_station((entry.get("sell") or []) if entry else [], hub_name)
            if not sell_orders:
                continue
            lowest = min(o["price"] for o in sell_orders)
            if best_price is None or lowest < best_price:
                best_hub, best_price = hub_name, lowest
        if best_hub is None:
            return None, None, []
        entry = hub_caches[best_hub].get(type_id)
        return best_hub, best_price, _sell_orders_at_hub_station((entry.get("sell") or []) if entry else [], best_hub)

    line_items = []
    total_material_cost = 0.0
    for r in requirements:
        type_id, quantity = r["type_id"], r["quantity"]
        _, held_qty, held_avg_cost, _ = holdings_by_type.get(type_id, (None, 0, 0.0, 0.0))

        qty_from_cost_basis = min(quantity, held_qty)
        remaining_after_cost_basis = quantity - qty_from_cost_basis

        untracked_available = untracked_qty_by_type.get(type_id, 0)
        qty_from_untracked_assets = min(remaining_after_cost_basis, untracked_available)
        qty_from_market = remaining_after_cost_basis - qty_from_untracked_assets

        line_cost = qty_from_cost_basis * held_avg_cost
        source_hub = None
        market_unit_cost = None
        market_price_tiers = []
        market_depth_short = 0
        market_unavailable = False
        usual_unit_cost = None

        untracked_unit_cost = None
        untracked_price_unavailable = False
        if qty_from_untracked_assets > 0:
            _, cheapest_price, _ = _cheapest_hub_and_orders(type_id)
            if cheapest_price is None:
                cheapest_price = _lately_paid(build_hub_name, type_id)
            if cheapest_price is None:
                untracked_price_unavailable = True
            else:
                untracked_unit_cost = cheapest_price
                line_cost += qty_from_untracked_assets * cheapest_price

        if qty_from_market > 0:
            best_hub, best_price, sell_orders = _cheapest_hub_and_orders(type_id)
            if best_price is None:
                # As price_materials has it, or this total would be the lower
                # one for leaving it out.
                market_unavailable = True
                usual_unit_cost = _lately_paid(build_hub_name, type_id)
                line_cost += qty_from_market * (usual_unit_cost or 0.0)
            else:
                source_hub = best_hub
                tier_cost, qty_priced, tiers, qty_short = _fill_sell_orders(sell_orders, qty_from_market)
                market_unit_cost = tier_cost / qty_from_market if qty_priced else None
                market_price_tiers = tiers
                market_depth_short = qty_short
                line_cost += tier_cost

        line_items.append({
            "type_id": type_id, "name": r["name"], "quantity": quantity,
            "qty_from_cost_basis": qty_from_cost_basis,
            "cost_basis_unit_cost": held_avg_cost if qty_from_cost_basis else None,
            "qty_from_untracked_assets": qty_from_untracked_assets,
            "untracked_unit_cost": untracked_unit_cost,
            "untracked_price_unavailable": untracked_price_unavailable,
            "qty_from_market": qty_from_market, "market_unit_cost": market_unit_cost,
            "market_price_tiers": market_price_tiers, "market_depth_short": market_depth_short,
            "source_hub": source_hub,
            "line_cost": line_cost, "market_unavailable": market_unavailable,
            "usual_unit_cost": usual_unit_cost,
        })
        total_material_cost += line_cost

    return {
        "line_items": line_items,
        "total_material_cost": total_material_cost,
        # total_cost == total_material_cost now that no courier fee is
        # added. Kept as its own key rather than removed, because every
        # caller reads total_cost and an alias is a smaller change than
        # a rename -- but it is MATERIALS ONLY, and the shopping list
        # says so beside the figure.
        "total_cost": total_material_cost,
        "transport_costed": False,
    }


def price_materials_at_hubs(requirements, hub_a, hub_b, character_id=None,
                            location_id=None):
    """
    Prices the same requirements at exactly TWO named hubs, side by side,
    each entirely independently (buy everything at hub_a, OR buy
    everything at hub_b -- no mixing). The maintainer, 2026-08-26: "have the items
    in the shopping list compared between 2 hubs. Just the hubs and not
    surrounding stations."

    Deliberately simpler than price_materials_cheapest_hub, which sources
    EACH material from whichever of all 5 tracked hubs is cheapest and
    adds an estimated courier fee for anything shipped in from elsewhere
    -- that answers "would it be cheaper to buy the cheap stuff elsewhere
    and pay to ship it in." This instead answers the more direct
    question: "if I just bought everything at hub_a vs. just bought
    everything at hub_b, which is cheaper overall, and material by
    material where's the difference" -- no hauling assumption, no
    mixing, and no other hubs involved at all beyond the two named here
    (each hub's own order book already covers its whole region -- see
    market_browser.get_item_order_book -- so there's no separate notion
    of "surrounding stations" to include or exclude beyond that).

    Cost-basis-first still applies identically on both sides (stock you
    already hold is never re-bought, regardless of hub, so
    qty_from_cost_basis/cost_basis_unit_cost come out identical either
    side -- only the qty_from_market portion can actually differ between
    hub_a and hub_b).

    Live-fetches each hub's order book via price_materials -- same
    tradeoff as get_shopping_list's own single-hub call: a manual,
    deliberate comparison over a handful of selected blueprints'
    materials, not a 100+ blueprint scan, so live accuracy at both hubs
    is worth the doubled (2x, one per hub) ESI calls -- see
    price_materials' docstring for why the SCAN functions read the
    shared cache instead of live-fetching.

    Returns {hub_a, hub_b, line_items, total_cost_a, total_cost_b}. Each
    line item: {type_id, name, quantity, qty_from_cost_basis,
    cost_basis_unit_cost, qty_from_untracked_assets, qty_from_market,
    unit_cost_a, untracked_unit_cost_a, line_cost_a, market_unavailable_a,
    unit_cost_b, untracked_unit_cost_b, line_cost_b, market_unavailable_b,
    cheaper_hub}. qty_from_untracked_assets (report._get_untracked_asset_qty_by_type
    -- stock with no purchase record, e.g. NPC drops; the maintainer, 2026-08-30)
    is identical on both sides (it's the same physical stock either way),
    but untracked_unit_cost_a/b -- what it'd be worth AT that hub's
    current price -- can genuinely differ, same as the real market
    portion, so it's folded into line_cost_a/b and the comparison below
    same as everything else. cheaper_hub is "a", "b", or None -- None
    when the line is fully covered by cost basis with nothing untracked
    either (nothing to compare), when pricing is unavailable at BOTH
    hubs, or on an exact tie; when it's unavailable at just one hub, the
    other is reported as cheaper by default (a real, available price
    always beats no price at all).

    character_id -- same "already have it" scoping as price_materials'
    own character_id param, applied identically on both sides; defaults
    to None (pooled across every synced character, the original behavior).
    """
    # location_id goes through so both sides credit the same already-owned
    # stock the main list does -- otherwise the comparison would be priced
    # against a different (larger) assumed inventory than the total above it.
    line_items_a, total_cost_a = _ic.price_materials(
        requirements, hub_a, character_id=character_id, location_id=location_id)
    line_items_b, total_cost_b = _ic.price_materials(
        requirements, hub_b, character_id=character_id, location_id=location_id)
    by_type_b = {li["type_id"]: li for li in line_items_b}

    line_items = []
    for li_a in line_items_a:
        li_b = by_type_b.get(li_a["type_id"])
        if li_b is None:
            # Both calls are built from the same `requirements` list, so
            # this shouldn't happen -- skip defensively rather than crash
            # on a mismatch.
            continue

        nothing_to_compare = (li_a["qty_from_market"] + li_a["qty_from_untracked_assets"]) == 0
        # Where nobody is selling any is never the place to buy them, whatever
        # they usually go for there. Until 2026-12-27 this said "and", so a hub
        # with none for sale came out cheaper, at nothing.
        a_unpriced = li_a["market_unavailable"] or li_a["untracked_price_unavailable"]
        b_unpriced = li_b["market_unavailable"] or li_b["untracked_price_unavailable"]
        if nothing_to_compare:
            cheaper_hub = None
        elif a_unpriced and b_unpriced:
            cheaper_hub = None
        elif a_unpriced:
            cheaper_hub = "b"
        elif b_unpriced:
            cheaper_hub = "a"
        elif li_a["line_cost"] < li_b["line_cost"]:
            cheaper_hub = "a"
        elif li_b["line_cost"] < li_a["line_cost"]:
            cheaper_hub = "b"
        else:
            cheaper_hub = None

        line_items.append({
            "type_id": li_a["type_id"],
            "name": li_a["name"],
            "quantity": li_a["quantity"],
            "qty_from_cost_basis": li_a["qty_from_cost_basis"],
            "cost_basis_unit_cost": li_a["cost_basis_unit_cost"],
            "qty_from_untracked_assets": li_a["qty_from_untracked_assets"],
            "qty_from_market": li_a["qty_from_market"],
            "unit_cost_a": li_a["market_unit_cost"],
            "untracked_unit_cost_a": li_a["untracked_unit_cost"],
            "line_cost_a": li_a["line_cost"],
            "market_unavailable_a": li_a["market_unavailable"],
            "usual_unit_cost_a": li_a["usual_unit_cost"],
            "market_lookup_failed_a": li_a.get("market_lookup_failed", False),
            "unit_cost_b": li_b["market_unit_cost"],
            "untracked_unit_cost_b": li_b["untracked_unit_cost"],
            "line_cost_b": li_b["line_cost"],
            "market_unavailable_b": li_b["market_unavailable"],
            "usual_unit_cost_b": li_b["usual_unit_cost"],
            "market_lookup_failed_b": li_b.get("market_lookup_failed", False),
            "cheaper_hub": cheaper_hub,
        })

    return {
        "hub_a": hub_a,
        "hub_b": hub_b,
        "line_items": line_items,
        "total_cost_a": total_cost_a,
        "total_cost_b": total_cost_b,
    }


# ---------------------------------------------------------------------------
# Sell-side fees (sales tax + broker fee)
# ---------------------------------------------------------------------------

def get_sell_fee_rate(location_id=None):
    """
    (combined_rate, sales_tax_rate, broker_fee_rate, source) -- the fraction
    of REVENUE lost to fees when a manufactured item is actually sold.

    location_id is where the sell order would go up. Give it whenever it is
    known: it only changes the BROKER half, but EVE takes different broker
    fees at different stations (arbitrage_calculator.get_broker_fee_rate_for).
    Sales tax is the same everywhere. None keeps the rate the skills give.

    The maintainer, 2026-09-27 ("does the opportunities and manufacturing tab take
    initial broker fee's and tax into the margin calculation?"). It didn't:
    every margin in this package was `sell_price - build_cost` with no fee of
    any kind subtracted, while the arbitrage/station-trading side has had a
    careful skill-aware fee model the whole time. On a character with
    Accounting IV and Broker Relations IV that gap is 6% of revenue -- enough
    to turn a row showing ~5% margin into an actual loss.

    BOTH components apply here, unlike arbitrage_calculator.
    get_effective_fee_rate(), which deliberately returns sales tax only. That
    one models immediate fills against orders already on the book, where no
    broker fee is due. Selling something you just manufactured is the other
    case: you place a sell order of your own, so the broker fee is charged
    when it's created and sales tax when it fills. See that function's
    docstring for the sourcing (EVE's support article and EVE University).

    Scoped to the PRIMARY character rather than the blueprint's owner,
    because that's what arbitrage_calculator.get_skill_based_fee_components()
    does deliberately -- see its docstring: industry data spans every
    character, but trading, and therefore whose fee rates these actually are,
    stays on one. Reusing it keeps one fee model across the whole app instead
    of quietly growing a second one in here.

    `source` is get_effective_fee_components' own, passed through so the UI
    can say which it's showing (rates_from in _macros.html) rather than
    presenting a bare number with unstated precision.
    """
    # Imported lazily rather than at module scope: arbitrage_calculator pulls
    # in market_universe/hauler_config/market_history, and this package sits
    # deep in that same import graph already. A function-local import keeps
    # the dependency one-directional in practice as well as on paper, and
    # this runs once per scan, not once per row.
    import arbitrage_calculator

    sales_tax_rate, broker_fee_rate, source = arbitrage_calculator.get_effective_fee_components(location_id)
    return sales_tax_rate + broker_fee_rate, sales_tax_rate, broker_fee_rate, source


def apply_sell_fees(revenue, fee_rate):
    """Revenue minus sell-side fees; None passes straight through."""
    if revenue is None:
        return None
    return revenue * (1.0 - fee_rate)


def at_normal_price(hub_name, type_id, price, units, cost, kept):
    """
    {"price", "net_margin"} -- what these units would make at the item's normal
    price, when it is unusually far above that now
    (market_history.normal_price_if_high), and otherwise None. For the page to
    say next to the figures, which all go by today's.

    kept is what is left of an ISK of sales after fees and repricing.
    """
    normal = market_history.normal_price_if_high(market_universe.HUBS.get(hub_name), type_id, price)
    return None if normal is None else {"price": normal, "net_margin": normal * units * kept - cost}


# ---------------------------------------------------------------------------
# Install cost estimate
# ---------------------------------------------------------------------------

# WHAT EVE CHARGES FOR EACH KIND OF JOB, checked on 2026-12-22 against 1,275
# of the maintainer's own jobs, whose real cost ESI reports. Over the last month of
# them manufacturing comes out right (1.01 of the real figure in the middle
# case), invention a little low (0.88) and research about a third high. The
# cost index moves daily and only today's is known, which accounts for some
# of that; research may be charged a smaller surcharge than the rest.
#
#     manufacturing   value of the materials x runs
#     invention       2% of the value of the materials to BUILD what is
#                     being invented, x attempts
#     research        2% of the value of the materials to build with this
#                     blueprint, x a multiplier for the level that climbs
#                     steeply: 1 for the first, 1,412 for the tenth
#
# each times (system cost index + facility tax + SCC surcharge). "Value" is
# CCP's adjusted price, before any ME reduction.
#
# Two of the three were wrong until then. Invention was charged on the value
# of the datacores, about thirty times too much. Research was charged the
# same for every level with neither the 2% nor the multiplier: some fifty
# times too much for the first level, and for taking a blueprint from 0 to
# 10, which is how it is usually done, about a quarter of the real figure.
SCIENCE_JOB_FRACTION = 0.02
# Seconds to research a rank 1 blueprint from nothing to each level, 0 to 10.
# The fee goes by the same table, with the first level as 1. That these are
# running totals and not the time for each level on its own is confirmed by
# how long his jobs took.
_RESEARCH_SECONDS = (0, 105, 250, 595, 1414, 3360, 8000, 19000, 45255, 107700, 256000)
RESEARCH_LEVEL_WEIGHTS = tuple(
    (done - before) / 105 for before, done in zip(_RESEARCH_SECONDS, _RESEARCH_SECONDS[1:]))


def _materials_value(blueprint_type_id):
    """
    CCP's Estimated Item Value for one run: base material quantities at
    adjusted prices. None if there is no recipe or none of it has a price,
    which is not the same as being worth nothing.
    """
    conn = get_connection()
    materials = conn.execute(
        "SELECT material_type_id, quantity FROM sde_blueprint_materials "
        "WHERE blueprint_type_id = ? AND activity_id = ?",
        (blueprint_type_id, MANUFACTURING_ACTIVITY_ID)).fetchall()
    conn.close()
    if not materials:
        return None
    adjusted_prices = get_adjusted_prices()
    priced = [quantity * adjusted_prices[type_id] for type_id, quantity in materials
              if adjusted_prices.get(type_id) is not None]
    return sum(priced) if priced else None


def _job_fee(base_value, system_id, activity_id, facility_tax_rate, scc_surcharge_rate):
    """The part every kind of job has in common, or None if a piece of it is unknown."""
    if facility_tax_rate is None:
        facility_tax_rate = get_facility_tax_rate()
    if scc_surcharge_rate is None:
        scc_surcharge_rate = get_scc_surcharge_rate()
    activity_name = ACTIVITY_COST_INDEX_NAMES.get(activity_id, "manufacturing")
    cost_index = get_cost_index(system_id, activity_name) if system_id else None
    if cost_index is None or base_value is None:
        return None
    return {
        "eiv": base_value,
        "system_id": system_id,
        "activity_name": activity_name,
        "cost_index": cost_index,
        "facility_tax_rate": facility_tax_rate,
        "scc_surcharge_rate": scc_surcharge_rate,
        "total": base_value * (cost_index + facility_tax_rate + scc_surcharge_rate),
    }


def _invented_blueprint_type_ids(blueprint_type_id):
    conn = get_connection()
    rows = conn.execute(
        "SELECT product_type_id FROM sde_blueprint_products "
        "WHERE blueprint_type_id = ? AND activity_id = ? ORDER BY product_type_id",
        (blueprint_type_id, INVENTION_ACTIVITY_ID)).fetchall()
    conn.close()
    return [row[0] for row in rows]


def estimate_install_cost(blueprint_type_id, runs, system_id, activity_id=MANUFACTURING_ACTIVITY_ID,
                           facility_tax_rate=None, scc_surcharge_rate=None,
                           invented_blueprint_type_id=None):
    """
    What it costs to start a manufacturing, copying or invention job. See the
    note above for the formula of each.

    For copying, runs is every run on every copy, as in job_time.

    For invention, invented_blueprint_type_id says which outcome; a
    blueprint that can become several things is charged for the one chosen.
    Left out, it is the first.

    facility_tax_rate/scc_surcharge_rate default to the live Settings
    values when not given explicitly -- resolved inside rather than as
    literal defaults on the signature, since a Python default argument
    binds at import time and would never pick up a rate changed via
    Settings afterward.

    The system cost index is looked up under activity_id's OWN name (via
    ACTIVITY_COST_INDEX_NAMES), not always "manufacturing".

    Returns None if either the cost index or every material's adjusted
    price is unavailable, rather than silently pricing install cost at 0
    (which would misleadingly read as "install is free" instead of
    "unknown").
    """
    if activity_id == INVENTION_ACTIVITY_ID:
        if invented_blueprint_type_id is None:
            outcomes = _invented_blueprint_type_ids(blueprint_type_id)
            if not outcomes:
                return None
            invented_blueprint_type_id = outcomes[0]
        value = _materials_value(invented_blueprint_type_id)
        share = SCIENCE_JOB_FRACTION
    else:
        value = _materials_value(blueprint_type_id)
        share = SCIENCE_JOB_FRACTION if activity_id == COPYING_ACTIVITY_ID else 1.0
    return _job_fee(None if value is None else value * share * runs, system_id, activity_id,
                    facility_tax_rate, scc_surcharge_rate)


def estimate_research_job_cost(blueprint_type_id, system_id, activity_id,
                                from_level=0, to_level=10,
                                facility_tax_rate=None, scc_surcharge_rate=None):
    """
    Researching a blueprint's ME or TE from one level to another, 0 to 10.
    See the note above estimate_install_cost for the formula. A blueprint's
    TE is written as 0 to 20%, two for each level.

    EVE charges the same whether the levels are run as one job or ten.

    Returns what _job_fee does plus "levels", the cost of each step. None if
    the cost index or the value of the blueprint's materials is unknown.
    """
    value = _materials_value(blueprint_type_id)
    weights = RESEARCH_LEVEL_WEIGHTS[max(0, from_level):to_level]
    fee = _job_fee(None if value is None else value * SCIENCE_JOB_FRACTION * sum(weights),
                   system_id, activity_id, facility_tax_rate, scc_surcharge_rate)
    if fee is not None:
        total_weight = sum(weights)
        fee["material_value"] = value
        fee["levels"] = [
            {"level": level, "cost": fee["total"] * weight / total_weight}
            for level, weight in enumerate(weights, start=max(0, from_level) + 1)]
    return fee



def price_ore_option(requirements, hub_name, location_id=None, character_id=None,
                     compressed_only=True, reasons=None):
    """
    "Buy the ore instead" (the maintainer, 2026-10-15: "Raw ore can be compressed
    and moved around a lot easier and be refined into the minerals at
    the production location").

    `requirements` here is what the shopping list still has to BUY --
    qty_from_market per mineral, not the gross recipe amount. Ore he
    doesn't need to buy shouldn't be bought as ore either.

    Returns None when there is nothing to compare: no mineral left to
    buy, no ore data imported yet (sde_import.py --ores has never been
    run), or the shared 5-hub cache isn't warm.

    Every one of those used to render as the same blank space on the
    page, which made "ore isn't worth it here" indistinguishable from
    "this feature isn't working" -- and left no way to confirm the one
    setup step (the --ores import) had taken. `reasons` (optional, a
    list) collects a short human-readable explanation for whichever
    branch declined, so the caller can SAY why instead of showing
    nothing. That last one is the
    same deliberate all-or-nothing as price_materials_cheapest_hub:
    pricing a few hundred ores through individual live ESI calls on
    every shopping-list build would be hundreds of requests, so this
    reads the cache or declines.

    Otherwise: {"portions", "lines", "ore_cost", "mineral_cost",
    "surplus", "surplus_value", "volume_m3", "profile", "uncovered",
    "short_after_rounding"}.

    mineral_cost is what those same materials cost bought directly at
    this hub, walked down the same order book, so the two numbers are
    comparable. Both sides cover only what ore can actually supply:
    anything else in the list (T2 components, datacores) is bought
    either way and is reported separately as uncovered_cost rather than
    being loaded onto one side of the comparison. surplus_value is what the leftover would have cost to
    buy -- the maintainer reuses it ("I should always eventually be using up any
    surpluses for future production"), so it is shown as a second,
    clearly separate number and never subtracted from the ore cost; see
    refining.solve_ore_mix for why folding it into the objective would
    be meaningless.
    """
    import refining
    import station_trading

    def decline(reason):
        if reasons is not None:
            reasons.append(reason)
        return None

    need = {r["type_id"]: int(r["quantity"]) for r in requirements if r.get("quantity", 0) > 0}
    if not need:
        return decline("Nothing left to buy -- you already hold every material on this list.")

    hub_caches = station_trading.peek_full_hub_caches()
    if not hub_caches:
        return decline(
            "This needs prices from the last five minutes. Go back to the blueprints, press "
            "Get new prices, and make the list again.")
    hub_book = hub_caches.get(hub_name) or {}
    if not hub_book:
        return decline(f"No cached order book for {hub_name} yet -- scan that hub and try again.")

    conn = get_connection()
    cur = conn.cursor()
    ores = refining.load_ores(cur, mineral_type_ids=set(need), compressed_only=compressed_only)
    conn.close()
    if not ores:
        return decline(
            "The ore table hasn't been downloaded yet. The app fetches it when it starts; "
            "to get it now, use Update game data on the Settings page.")

    def orders_for(type_id):
        entry = hub_book.get(type_id)
        return _sell_orders_at_hub_station((entry.get("sell") or []) if entry else [], hub_name)

    # One portion's delivered price per ore, for the solver to choose on.
    # The chosen quantities are re-walked against the real book below,
    # so a thin order book shows up in the final number rather than
    # being assumed away here.
    portion_prices = {}
    for ore in ores:
        cost, filled, _tiers, _short = _fill_sell_orders(orders_for(ore["type_id"]), ore["portion_size"])
        if filled == ore["portion_size"] and cost > 0:
            portion_prices[ore["type_id"]] = cost
    if not portion_prices:
        return decline(
            f"No ore that refines into these minerals is actually on sale at {hub_name} "
            "in whole refining batches right now.")

    profile = refining.get_refining_profile(location_id, character_id=character_id)
    solution = refining.solve_ore_mix(need, ores, portion_prices, profile)
    if solution is None or not solution["portions"]:
        return decline(
            "Buying the minerals directly beats every ore mix available here, so there's "
            "nothing to switch to.")

    by_id = {ore["type_id"]: ore for ore in ores}
    lines, ore_cost, volume_m3, depth_short = [], 0.0, 0.0, 0
    for type_id, portions in sorted(solution["portions"].items(),
                                    key=lambda kv: -portion_prices[kv[0]] * kv[1]):
        ore = by_id[type_id]
        units = portions * ore["portion_size"]
        cost, filled, tiers, short = _fill_sell_orders(orders_for(type_id), units)
        ore_cost += cost
        depth_short += short
        volume_m3 += (ore["volume"] or 0) * units
        lines.append({
            "type_id": type_id, "name": ore["name"], "portions": portions, "units": units,
            "cost": cost, "unit_cost": (cost / units) if filled else None,
            "market_depth_short": short, "price_tiers": tiers,
            "volume_m3": (ore["volume"] or 0) * units,
            "yield_pct": refining.effective_yield(profile, ore["skill_type_id"]) * 100,
        })

    # The same materials, bought directly, down the same order book --
    # and ONLY the ones the ore mix actually supplies.
    #
    # This compared the ore cost against the cost of EVERY material in
    # the list, including the ones no ore yields (T2 components,
    # Construction Blocks, datacores). Ore was covering a subset and
    # being priced against the whole basket, so it looked cheaper than
    # it is -- badly so on a module recipe, where the non-mineral half
    # can be most of the bill. Those materials have to be bought either
    # way, so they belong in neither side of the comparison.
    covered = {m: q for m, q in need.items() if m not in solution["uncovered"]}
    mineral_cost, mineral_unavailable = 0.0, []
    for type_id, qty in covered.items():
        cost, filled, _tiers, _short = _fill_sell_orders(orders_for(type_id), qty)
        if filled == 0:
            mineral_unavailable.append(type_id)
        mineral_cost += cost

    # What the materials ore can't supply cost, so the page can say what
    # is outside the comparison rather than leaving a silent gap.
    uncovered_cost = 0.0
    for type_id, qty in solution["uncovered"].items():
        cost, _filled, _tiers, _short = _fill_sell_orders(orders_for(type_id), qty)
        uncovered_cost += cost

    # What the leftover would have cost to buy, at this hub, today.
    surplus_value = 0.0
    surplus = []
    names = {}
    if solution["surplus"]:
        conn = get_connection()
        cur = conn.cursor()
        placeholders = ",".join("?" * len(solution["surplus"]))
        cur.execute(f"SELECT type_id, name FROM items WHERE type_id IN ({placeholders})",
                    list(solution["surplus"]))
        names = dict(cur.fetchall())
        conn.close()
    for type_id, qty in sorted(solution["surplus"].items(), key=lambda kv: -kv[1]):
        _cost, filled, tiers, _short = _fill_sell_orders(orders_for(type_id), qty)
        # At the average of what is on sale, however few those are: this is
        # what the leftover is WORTH, so the dearest order is no measure.
        value = sum(t["qty"] * t["price"] for t in tiers) / filled * qty if filled else 0.0
        surplus_value += value
        surplus.append({"type_id": type_id, "name": names.get(type_id, f"type_id {type_id}"),
                        "quantity": qty, "value": value})

    return {
        "lines": lines,
        "ore_cost": ore_cost,
        "mineral_cost": mineral_cost,
        "covered_count": len(covered),
        "uncovered_cost": uncovered_cost,
        "mineral_unavailable": mineral_unavailable,
        "surplus": surplus,
        "surplus_value": surplus_value,
        "volume_m3": volume_m3,
        "market_depth_short": depth_short,
        "profile": profile,
        "uncovered": solution["uncovered"],
        "short_after_rounding": solution["short_after_rounding"],
        "compressed_only": compressed_only,
    }
