"""
market_history.py

Persists ESI's full daily market history (average/highest/lowest price,
order_count, volume) per (region_id, type_id, date) so the Trends page can
show a real day-by-day chart over roughly the last year.

This is deliberately separate from station_trading._get_liquidity_stats,
which hits the exact same ESI endpoint (esi_client.fetch_market_history)
but immediately collapses it down to a 7-day rolling average for the
margin-trade liquidity filter and stores no per-day rows or prices at all.
That mechanism, its market_history_cache table, and its TTL are untouched
by this module -- this is a fully independent cache with its own table
(market_history / market_history_sync, see Schema.sql), so neither one's
shape or freshness decisions affect the other.

ESI only publishes a new day's history entry once per UTC day, so a ~24h
fetch TTL is as fresh as this data ever gets -- reloading the Trends page
sooner than that just reads back what's already stored.
"""

import time

from db import get_connection
from esi_client import fetch_item_names, fetch_market_history, store_items

SYNC_TTL_SECONDS = 24 * 60 * 60


def _is_fresh(region_id, type_id):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        "SELECT fetched_at FROM market_history_sync WHERE region_id = ? AND type_id = ?",
        (region_id, type_id),
    )
    row = cur.fetchone()
    conn.close()
    return row is not None and (time.time() - row[0]) < SYNC_TTL_SECONDS


def _ensure_item_known(type_id):
    """
    market_history.type_id has a FK to items(type_id). The Trends page's
    search box only ever offers items already cached there, but a direct
    /trends?type_id=<n> link could name one that isn't yet -- resolve and
    store its name first rather than letting the FK reject the insert
    below. Harmless no-op if it's already known.
    """
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM items WHERE type_id = ?", (type_id,))
    known = cur.fetchone() is not None
    conn.close()
    if known:
        return
    names_data = fetch_item_names([type_id])
    store_items(names_data)


def ensure_history_synced(region_id, type_id, force=False):
    """
    Fetches and persists full daily history for one (region, item) if the
    local copy is missing or older than SYNC_TTL_SECONDS. Safe to call on
    every Trends page view -- it's a no-op most of the time. A type_id
    with genuinely no trade history in this region (fetch_market_history
    returns []) still gets a sync marker recorded, so a real "nothing to
    show" result isn't refetched from ESI on every single page view either.
    """
    if not force and _is_fresh(region_id, type_id):
        return

    _ensure_item_known(type_id)
    history = fetch_market_history(region_id, type_id)

    conn = get_connection()
    cur = conn.cursor()
    for row in history:
        cur.execute("""
            INSERT INTO market_history
                (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(region_id, type_id, date) DO UPDATE SET
                average_price = excluded.average_price,
                highest_price = excluded.highest_price,
                lowest_price = excluded.lowest_price,
                order_count = excluded.order_count,
                volume = excluded.volume
        """, (
            region_id, type_id, row["date"], row["average"], row["highest"],
            row["lowest"], row["order_count"], row["volume"],
        ))
    cur.execute("""
        INSERT INTO market_history_sync (region_id, type_id, fetched_at)
        VALUES (?, ?, ?)
        ON CONFLICT(region_id, type_id) DO UPDATE SET fetched_at = excluded.fetched_at
    """, (region_id, type_id, time.time()))
    conn.commit()
    conn.close()


def peek_history(region_id, type_id, days=365):
    """
    Read-only: whatever is ALREADY stored for this (region, item), with no
    sync and no ESI call. Returns None -- distinct from [] -- when nothing
    has ever been stored, so a caller can tell "we have no information"
    apart from "we looked and it trades nothing".

    Exists for the same reason station_trading.peek_full_hub_caches does
    (the maintainer, 2026-10-05): a BACKGROUND caller must be able to use this data
    when it happens to be warm without ever becoming the thing that
    triggers a cold fetch. The arbitrage alert watcher sweeps every hub
    pair every five minutes; routed through get_history below, a cold
    cache would have turned each sweep into thousands of ESI round-trips
    on a timer, with nobody watching and no progress bar to show for it.
    Freshness is deliberately NOT checked here -- a slightly stale daily
    volume is a perfectly good basis for "is this item worth carrying",
    and refusing it would put us straight back to fetching.
    """
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT date, average_price, highest_price, lowest_price, order_count, volume
        FROM market_history
        WHERE region_id = ? AND type_id = ?
        ORDER BY date ASC
    """, (region_id, type_id))
    rows = cur.fetchall()
    cur.execute("SELECT 1 FROM market_history_sync WHERE region_id = ? AND type_id = ?",
                (region_id, type_id))
    ever_synced = cur.fetchone() is not None
    conn.close()

    if not rows and not ever_synced:
        return None
    result = _rows_to_history(rows)
    return result[-days:] if days else result


def _rows_to_history(rows):
    return [
        {
            "date": r[0],
            "average": r[1],
            "highest": r[2],
            "lowest": r[3],
            "order_count": r[4],
            "volume": r[5],
        }
        for r in rows
    ]


def get_history(region_id, type_id, days=365, force_refresh=False):
    """
    Returns up to the most recent `days` days of daily history for one
    (region, item), oldest first, each as a dict with date/average/
    highest/lowest/order_count/volume. Syncs from ESI first if the local
    copy is stale or missing (see ensure_history_synced). days=None
    returns everything cached (ESI itself caps this at ~13 months, so
    that's the effective ceiling either way).

    See peek_history above for the read-only variant that never fetches.
    """
    ensure_history_synced(region_id, type_id, force=force_refresh)

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT date, average_price, highest_price, lowest_price, order_count, volume
        FROM market_history
        WHERE region_id = ? AND type_id = ?
        ORDER BY date ASC
    """, (region_id, type_id))
    rows = cur.fetchall()
    conn.close()

    result = _rows_to_history(rows)
    if days:
        result = result[-days:]
    return result
