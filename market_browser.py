"""
market_browser.py

Backend for the native "Market Browser" page -- the in-app equivalent of
sites like evemarketbrowser.com: search any tradeable item, then see its
live buy/sell order book at a chosen trade hub.

We can't embed or scrape a third-party site, so this builds the same
capability directly from ESI, reusing the same patterns already used
elsewhere in the app (items/stations local cache tables, region order-book
fetch, station-name resolution).

Two pieces:
  1. warm_full_item_cache() -- one-time (well, periodically-refreshable)
     bulk load of EVERY marketable type_id + name into the `items` table.
     The `items` table is normally only ever populated lazily from
     whatever items happen to show up in your own transactions/orders or
     the arbitrage scanner's category-scoped universe -- fine for those
     features, but far too narrow for "search any item in the game".
     /markets/prices/ conveniently returns one row per type_id that has
     ANY market history at all, which is effectively the full marketable
     universe (many thousands of types) -- we just need the type_ids from
     it, then resolve names the same way esi_client.fetch_item_names
     already does.
  2. search_items() / get_item_order_book() -- read-side used by the
     Flask routes.
"""

import json
import os
import random
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from email.utils import parsedate_to_datetime

import requests

from db import get_connection, DATA_DIR
from esi_client import fetch_item_names, store_items
import market_universe

ESI_BASE = "https://esi.evetech.net/latest"

# Under DATA_DIR (%APPDATA%\EveTrader\), not next to this file -- see
# db.migrate_legacy_cache_files() for why, and for the one-time move.
GROUP_TREE_CACHE_PATH = os.path.join(DATA_DIR, "market_group_tree_cache.json")
# Market groups (the category tree itself, not what's IN each category)
# change essentially only when CCP reshuffles the market -- safe to cache
# for a week rather than rebuilding ~2100 groups' worth of requests
# every time someone opens the Market tab.
GROUP_TREE_CACHE_TTL_SECONDS = 7 * 24 * 60 * 60

# Below this many cached items, assume the full catalog has never been
# warmed (rather than trying to guess an exact "is this complete" check).
# The real full marketable universe is on the order of ~10-15k types;
# a fresh install starts with whatever the user's own trade history
# happened to touch, usually a few hundred.
FULL_CATALOG_MIN_ROWS = 5000


def get_cached_item_count():
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM items")
    count = cur.fetchone()[0]
    conn.close()
    return count


def is_full_catalog_warmed():
    return get_cached_item_count() >= FULL_CATALOG_MIN_ROWS


def warm_full_item_cache():
    """
    Resolves every item name search should be able to find, and stores
    them. Safe to re-run -- store_items() is INSERT OR IGNORE, so this
    only ever adds what's missing.

    Sourced from the market group tree (every type_id attached to any
    market group -- the same data the category-tree sidebar already
    browses), NOT from /markets/prices/ alone. That endpoint sounded like
    "every marketable item" but turned out not to actually cover
    everything -- common ships like the Rifter were missing from it even
    though they're right there in the Ships category tree, which is what
    caused search to miss items a person would reasonably expect to find.
    The market group tree is the same source the tree sidebar already
    uses successfully, so this keeps search and browse consistent with
    each other. /markets/prices/ is still unioned in afterward as a
    belt-and-suspenders top-up, in case something is priced but for
    whatever reason isn't attached to any market group.

    Takes maybe 10-30s the first time (building/caching the ~2100-group
    tree if that cache is cold, plus a handful of batched
    name-resolution POSTs); fast on repeat calls since both the group
    tree and almost every name will already be cached.
    """
    groups = get_full_market_group_tree()
    all_type_ids = set()
    for group in groups.values():
        all_type_ids.update(group.get("types") or [])

    try:
        resp = requests.get(f"{ESI_BASE}/markets/prices/", timeout=30,
                            headers=market_universe._esi_request_headers())
        resp.raise_for_status()
        all_type_ids.update(row["type_id"] for row in resp.json() if "type_id" in row)
    except requests.exceptions.RequestException:
        pass  # market group tree alone already covers the vast majority; don't fail the whole warm over this extra

    conn = get_connection()
    cur = conn.cursor()
    cached_ids = set()
    id_list = list(all_type_ids)
    chunk_size = 900
    for i in range(0, len(id_list), chunk_size):
        chunk = id_list[i:i + chunk_size]
        placeholders = ",".join("?" for _ in chunk)
        cur.execute(f"SELECT type_id FROM items WHERE type_id IN ({placeholders})", chunk)
        cached_ids.update(row[0] for row in cur.fetchall())
    conn.close()

    missing = all_type_ids - cached_ids
    if not missing:
        return 0

    names_data = fetch_item_names(missing)
    store_items(names_data)
    return len(missing)


def search_items(query, limit=25):
    """
    Local-cache name search, case-insensitive. Ranked in tiers rather than
    just by length, because plain "sort by length" let coincidental
    mid-word substring matches crowd out (or just visually bury) the
    actual match -- e.g. searching "gila" correctly matched "Gila" but
    ALSO matched "Vigilant", "Vigilance Resonance Key", "Hyper-Vigilance
    Core", and "'Vigilant' Shield Command Burst" (each contains the
    literal substring "gila" inside "vigilant"/"vigilance"), which is
    technically correct substring matching but reads as "wrong results"
    to a person who typed a specific item name. Ranking exact matches,
    then "starts with", then "matches at the start of a word" ahead of
    plain mid-word substring matches fixes that without dropping
    substring matching entirely (still useful for partial/fragment
    searches).
    """
    query = (query or "").strip()
    if not query:
        return []
    conn = get_connection()
    cur = conn.cursor()
    # Item names essentially never contain literal % or _, so plain LIKE
    # patterns are fine without bothering with ESCAPE handling.
    cur.execute(
        """
        SELECT type_id, name FROM items
        WHERE name LIKE ?
        ORDER BY
            CASE
                WHEN LOWER(name) = LOWER(?) THEN 0
                WHEN name LIKE ? THEN 1
                WHEN name LIKE ? THEN 2
                ELSE 3
            END,
            LENGTH(name) ASC,
            name ASC
        LIMIT ?
        """,
        (f"%{query}%", query, f"{query}%", f"% {query}%", limit),
    )
    rows = cur.fetchall()
    conn.close()
    return [{"type_id": row[0], "name": row[1]} for row in rows]


def get_item_name_and_volume(type_id):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT name, volume FROM items WHERE type_id = ?", (type_id,))
    row = cur.fetchone()
    conn.close()
    if row:
        return {"name": row[0], "volume": row[1]}
    return None


class RateLimited(Exception):
    """
    ESI's market-orders limiter said no, and kept saying it.

    A TYPE OF ITS OWN because "the limiter is busy" and "this item has no
    market" are different facts with different answers, and callers here
    swallow failures into a reason string shown to the user. Before this,
    a 429 read as "couldn't fetch a price for this item at Jita" -- which
    invites you to conclude something about the item.
    """


LONGEST_WAIT_SECONDS = 10


def _get_with_rate_limit_backoff(url, params):
    """
    One GET against the market-orders group, honouring a 429.

    THE ASYNC FETCHER HAS DONE THIS SINCE FEBRUARY AND THIS PATH NEVER
    DID. market_universe._fetch_json_with_etag backs off on Retry-After
    with jitter, because /markets/{region}/orders/ has been under
    enforced rate limiting since 2026-02-24. This function -- the
    per-item, cache-cold fallback used by the LP store, the Build Plan
    and the market browser -- was a bare requests.get: on a 429 it raised
    immediately, and every caller turned that into "no market data".

    It surfaced on 2026-12-17, when ranking a 57-offer event store on a
    cold snapshot spent enough of the budget that the next cache warm
    was refused outright.

    Same retry count and fallback delay as the async path, imported
    rather than restated: one server-side rule, one set of numbers.
    """
    _mu = market_universe      # module-level import; named for brevity below

    for attempt in range(_mu.MAX_RATE_LIMIT_RETRIES + 1):
        # The same shared answer the warm consults. A per-item lookup made
        # while the group is refusing us is a 4XX at five tokens, and it
        # is spending the budget the recovery depends on.
        waiting = _mu.limited_for_seconds()
        if waiting > 0:
            raise RateLimited(
                f"ESI's market-order budget is spent; it asked us to wait "
                f"{waiting:.0f}s. Nothing was requested.")

        resp = requests.get(url, params=params, timeout=15,
                            headers=_mu._esi_request_headers())
        # Every response, so the budget is known before it runs out --
        # this path makes far more calls than the warm on a cold snapshot.
        _mu.note_rate_limit(resp.headers, resp.status_code)
        if resp.status_code != 429:
            resp.raise_for_status()
            return resp
        if attempt >= _mu.MAX_RATE_LIMIT_RETRIES:
            break
        try:
            delay = float(resp.headers.get("Retry-After"))
        except (TypeError, ValueError):
            delay = _mu.RATE_LIMIT_RETRY_FALLBACK_SECONDS
        if delay > LONGEST_WAIT_SECONDS:
            # Someone is looking at a page while this runs. ESI can ask for
            # anything up to fifteen minutes.
            raise RateLimited(
                f"ESI's market-order budget is spent; it asked us to wait "
                f"{delay:.0f}s.")
        # Jitter for the same reason the async path uses it: a burst that
        # all got refused together must not retry in the same instant.
        time.sleep(delay + random.uniform(0, 1))
    raise RateLimited(
        f"ESI's market-orders rate limit refused {_mu.MAX_RATE_LIMIT_RETRIES + 1} "
        "attempts. This is about request volume, not about the item.")


# A SHORT CACHE ON THE COLD PATH, for the same reason undercut_check has
# one (see its _ORDER_BOOK_CACHE): without it the same item is re-fetched
# once per caller within a single screen's work.
#
# Measured 2026-12-17: ranking a loyalty store whose 25 priced offers all
# demand Cryonic Components made 51 live calls -- 25 for the products and
# 26 for the SAME component, once per offer. Half the budget spent
# re-asking a question already answered seconds earlier, against the one
# endpoint ESI rate-limits.
#
# Kept until ESI's own copy expires, which every reply gives the time of:
# asking sooner gets the same answer and costs the same tokens. 60s when a
# reply doesn't say.
_ORDER_BOOK_TTL_SECONDS = 60
_ORDER_BOOK_CACHE = {}          # (region_id, type_id) -> (expires_at, orders, fetched_at)


def _seconds_until_expiry(headers):
    try:
        expires = parsedate_to_datetime(headers["Expires"])
        answered = parsedate_to_datetime(headers["Date"])
    except (KeyError, TypeError, ValueError):
        return _ORDER_BOOK_TTL_SECONDS
    # Against ESI's own clock, not this machine's, which may be wrong.
    # Never less than a few seconds, so that one screen asks once.
    return min(max((expires - answered).total_seconds(), 5), 300)


def fetch_region_order_book(region_id, type_id):
    """
    ESI paginates /markets/{region_id}/orders/ (X-Pages response header) --
    even filtered down to a single type_id via the type_id param, a
    heavily-traded item at a busy hub (Jita Tritanium, PLEX, common
    ammo/modules) can still have more than one page's worth of live
    orders. This used to fetch page 1 only and silently stop: since
    orders within a page aren't guaranteed sorted by price, that could
    (and not just "usually didn't") drop the actual best sell/buy order
    entirely if it happened to land on a later page, not just under-count
    depth -- get_item_order_book's best_sell/best_buy/spread are computed
    from exactly this list. Walking every page (same X-Pages pattern as
    esi_client.fetch_all_pages / market_universe's async fetcher) fixes
    both the depth undercount and the possible wrong best price.
    """
    cached = _ORDER_BOOK_CACHE.get((region_id, type_id))
    if cached and time.time() < cached[0]:
        return cached[1]

    url = f"{ESI_BASE}/markets/{region_id}/orders/"
    page = 1
    orders = []
    good_for = 300
    while True:
        resp = _get_with_rate_limit_backoff(
            url, {"order_type": "all", "type_id": type_id, "page": page})
        orders.extend(resp.json())
        good_for = min(good_for, _seconds_until_expiry(resp.headers))
        total_pages = int(resp.headers.get("X-Pages", 1))
        if page >= total_pages:
            break
        page += 1
    # Stored only on a COMPLETE walk. A fetch that raised partway through
    # (a 429 the backoff could not outlast, a timeout on page 3) must not
    # leave a truncated book behind to be served as though it were whole
    # -- a short book reads as a thin market, which is a claim about the
    # item rather than about the fetch.
    now = time.time()
    _ORDER_BOOK_CACHE[(region_id, type_id)] = (now + good_for, orders, now)
    return orders


def last_known_order_book(region_id, type_id, max_age_seconds):
    """
    The last answer, even past its expiry, or None if there isn't one that
    recent. Never asks ESI: for a page that would rather say "as of a few
    minutes ago" than make someone wait.
    """
    cached = _ORDER_BOOK_CACHE.get((region_id, type_id))
    if cached and time.time() - cached[2] <= max_age_seconds:
        return cached[1]
    return None


def get_item_order_book(type_id, hub_name):
    """
    Returns {sell_orders, buy_orders, best_sell, best_buy, spread,
    spread_pct} for one item at one hub -- sell orders cheapest-first
    (what you'd instantly buy), buy orders highest-first (what you'd
    instantly sell into), each row carrying a resolved station_name and
    location_id so the page can offer Open-in-EVE / Set Waypoint buttons,
    plus which hub it's from (relevant once merged across hubs -- see
    get_item_order_book_all_hubs).
    """
    region_id = market_universe.HUBS.get(hub_name)
    if region_id is None:
        raise ValueError(f"Unknown hub: {hub_name}")

    orders = fetch_region_order_book(region_id, type_id)

    location_ids = {o["location_id"] for o in orders}
    if location_ids:
        market_universe.ensure_station_names_cached(location_ids)

    def enrich(o):
        return {
            "order_id": o["order_id"],
            "price": o["price"],
            "volume_remain": o["volume_remain"],
            "location_id": o["location_id"],
            "station_name": market_universe.get_station_name(o["location_id"]),
            "hub": hub_name,
        }

    sell_orders = sorted((o for o in orders if not o.get("is_buy_order")), key=lambda o: o["price"])
    buy_orders = sorted((o for o in orders if o.get("is_buy_order")), key=lambda o: -o["price"])

    sell_orders = [enrich(o) for o in sell_orders]
    buy_orders = [enrich(o) for o in buy_orders]

    best_sell = sell_orders[0]["price"] if sell_orders else None
    best_buy = buy_orders[0]["price"] if buy_orders else None
    spread = (best_sell - best_buy) if (best_sell is not None and best_buy is not None) else None
    spread_pct = (spread / best_sell * 100) if (spread is not None and best_sell) else None

    return {
        "hub": hub_name,
        "sell_orders": sell_orders,
        "buy_orders": buy_orders,
        "best_sell": best_sell,
        "best_buy": best_buy,
        "spread": spread,
        "spread_pct": spread_pct,
    }


def get_item_order_book_all_hubs(type_id, max_workers=5):
    """
    Same shape as get_item_order_book, but merged across every trade hub
    instead of just one -- sell orders across ALL hubs sorted cheapest
    first (so the very top row is literally the best place in known space
    to buy this, wherever that is), buy orders across all hubs sorted
    highest first, each row tagged with which hub it's from. Also returns
    a per-hub summary (best_sell/best_buy/spread) for a quick side-by-side
    comparison without scrolling the full order lists. THAT is the hub's own
    trade station, like the Arbitrage row it is shown for: the lists have the
    whole region.

    Hubs are fetched concurrently -- fetching 5 hubs serially would be 5x
    the latency of fetching 1 for no benefit, same reasoning as the
    parallelized order-status check in undercut_check.py.
    """
    per_hub = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {
            pool.submit(get_item_order_book, type_id, hub_name): hub_name
            for hub_name in market_universe.HUBS
        }
        for future in as_completed(futures):
            hub_name = futures[future]
            try:
                per_hub[hub_name] = future.result()
            except (requests.exceptions.RequestException, RateLimited):
                per_hub[hub_name] = None

    sell_orders = []
    buy_orders = []
    hub_summary = []
    for hub_name in market_universe.HUBS:
        book = per_hub.get(hub_name)
        if book is None:
            hub_summary.append({
                "hub": hub_name, "best_sell": None, "best_buy": None,
                "spread": None, "spread_pct": None, "unavailable": True,
            })
            continue
        sell_orders.extend(book["sell_orders"])
        buy_orders.extend(book["buy_orders"])
        here = market_universe.HUB_STATIONS[hub_name]
        best_sell, best_buy = (next((o["price"] for o in book[side] if o["location_id"] == here), None)
                               for side in ("sell_orders", "buy_orders"))
        spread = best_sell - best_buy if None not in (best_sell, best_buy) else None
        hub_summary.append({
            "hub": hub_name,
            "best_sell": best_sell,
            "best_buy": best_buy,
            "spread": spread,
            "spread_pct": spread / best_sell * 100 if spread is not None else None,
            "unavailable": False,
        })

    sell_orders.sort(key=lambda o: o["price"])
    buy_orders.sort(key=lambda o: -o["price"])
    hub_summary.sort(key=lambda h: (h["best_sell"] is None, h["best_sell"]))

    best_sell = sell_orders[0]["price"] if sell_orders else None
    best_buy = buy_orders[0]["price"] if buy_orders else None
    spread = (best_sell - best_buy) if (best_sell is not None and best_buy is not None) else None
    spread_pct = (spread / best_sell * 100) if (spread is not None and best_sell) else None

    return {
        "sell_orders": sell_orders,
        "buy_orders": buy_orders,
        "best_sell": best_sell,
        "best_buy": best_buy,
        "spread": spread,
        "spread_pct": spread_pct,
        "hub_summary": hub_summary,
    }


# ---------------------------------------------------------------------------
# Category tree -- the collapsible left-hand nav that mimics the in-game
# market window (and evemarketbrowser.com's take on it). Built from the
# SAME market-group endpoints market_universe.py already uses to scope the
# arbitrage scanner, just unfiltered (every category, not just the
# haulable ones) and cached whole so the tree doesn't refetch ~2100 group
# records every time someone opens the tab.
# ---------------------------------------------------------------------------

def _load_group_tree_cache():
    if not os.path.exists(GROUP_TREE_CACHE_PATH):
        return None
    try:
        with open(GROUP_TREE_CACHE_PATH, "r") as f:
            cached = json.load(f)
    except (json.JSONDecodeError, OSError):
        return None
    if time.time() - cached.get("built_at", 0) > GROUP_TREE_CACHE_TTL_SECONDS:
        return None
    return cached.get("groups")


def _save_group_tree_cache(groups):
    with open(GROUP_TREE_CACHE_PATH, "w") as f:
        json.dump({"built_at": time.time(), "groups": groups}, f)


def _build_full_market_group_tree(max_workers=15):
    group_ids = market_universe.fetch_market_group_tree()
    groups = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(market_universe.fetch_market_group, gid): gid for gid in group_ids}
        for future in as_completed(futures):
            gid = futures[future]
            try:
                group = future.result()
            except requests.exceptions.RequestException:
                continue
            groups[str(gid)] = {
                "name": group.get("name", f"Group {gid}"),
                "parent_group_id": group.get("parent_group_id"),
                "types": group.get("types", []),
            }
    return groups, len(groups) == len(set(group_ids))


def get_full_market_group_tree(use_cache=True):
    """
    Returns {group_id_str: {name, parent_group_id, types}} for every
    market group in the game. Rebuilds (and re-caches) if the cache is
    missing/stale; otherwise just reads the cached JSON.
    """
    if use_cache:
        cached = _load_group_tree_cache()
        if cached is not None:
            return cached
    groups, complete = _build_full_market_group_tree()
    if complete:        # otherwise the missing part stays missing for a week
        _save_group_tree_cache(groups)
    return groups


def get_root_groups():
    """Top-level categories (Ships, Modules, Ammunition & Charges, ...) for
    the sidebar's first level -- always visible without expanding anything."""
    groups = get_full_market_group_tree()
    roots = [
        {"group_id": int(gid), "name": g["name"]}
        for gid, g in groups.items()
        if g.get("parent_group_id") is None
    ]
    roots.sort(key=lambda g: g["name"])
    return roots


def get_group_node(group_id):
    """
    One tree node's worth of detail for lazy-expanding the sidebar: its
    direct child groups (each flagged with whether IT has children, so the
    UI knows whether to draw an expand arrow) and, if this group has
    type_ids directly attached to it, the resolved item list for those.
    """
    groups = get_full_market_group_tree()
    group_id_str = str(group_id)
    group = groups.get(group_id_str)
    if group is None:
        return None

    children = [
        {
            "group_id": int(gid),
            "name": g["name"],
            "has_children": any(
                other.get("parent_group_id") == int(gid) for other in groups.values()
            ),
        }
        for gid, g in groups.items()
        if g.get("parent_group_id") == int(group_id)
    ]
    children.sort(key=lambda g: g["name"])

    items = []
    type_ids = group.get("types") or []
    if type_ids:
        conn = get_connection()
        cur = conn.cursor()
        placeholders = ",".join("?" for _ in type_ids)
        cur.execute(f"SELECT type_id, name FROM items WHERE type_id IN ({placeholders})", type_ids)
        name_by_id = {row[0]: row[1] for row in cur.fetchall()}
        conn.close()

        # Don't depend on the "Load full item catalog" step having been run
        # -- a single leaf category is small (usually well under a few
        # hundred items), so resolving whatever's missing here on the fly
        # is cheap and means the tree works correctly from a cold start.
        missing = [tid for tid in type_ids if tid not in name_by_id]
        if missing:
            names_data = fetch_item_names(missing)
            store_items(names_data)
            # /universe/names/ keys each result "id"/"name" (and can mix in
            # non-item categories if an ID happens to collide) -- same
            # filter store_items() applies internally.
            name_by_id.update({
                row["id"]: row["name"] for row in names_data
                if row.get("category") == "inventory_type"
            })

        items = [
            {"type_id": tid, "name": name_by_id.get(tid, f"type_id {tid}")}
            for tid in type_ids
            if tid in name_by_id
        ]
        items.sort(key=lambda i: i["name"])

    return {
        "group_id": int(group_id),
        "name": group["name"],
        "children": children,
        "items": items,
    }


def fetch_price_history(region_id, type_id, days=90):
    """
    Daily average/high/low price + volume for the last `days` days --
    public ESI endpoint, no auth needed. Used for the price-history chart
    on an item's page (mirrors the chart evemarketbrowser.com shows).
    Returns [] if the item has no history at this hub (e.g. never traded
    there) rather than raising, since that's a normal, common case.
    """
    url = f"{ESI_BASE}/markets/{region_id}/history/"
    try:
        resp = requests.get(url, params={"type_id": type_id}, timeout=15,
                            headers=market_universe._esi_request_headers())
        resp.raise_for_status()
    except requests.exceptions.RequestException:
        return []
    history = resp.json()
    history.sort(key=lambda row: row["date"])
    return history[-days:]
