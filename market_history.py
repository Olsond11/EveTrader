"""
market_history.py

Persists ESI's full daily market history (average/highest/lowest price,
order_count, volume) per (region_id, type_id, date) so the Trends page can
show a real day-by-day chart over roughly the last year.

Station Trading's liquidity filter reads this too. Until 2026-12-22 it kept
a table of 7-day averages of its own from the same endpoint.

ESI PUBLISHES NOTHING FOR A DAY WITH NO TRADES. There is no zero row; the
day is simply missing. Of 2,670 item-and-region histories in the maintainer's database
that day, 1,519 had missing days and not one of 820,000 rows had a volume of
zero. So "the last 30 rows" is only the last 30 days for something that
trades every day. For a slow item it can reach back a year, and averaging
over the rows gives units per day-it-traded, not units per day: 560 of them
read more than half again too high, 351 more than three times, and 214 that
nobody had bought for a month still showed a healthy daily volume. Windows
here are counted in days, and per_day divides by the days.

ESI only publishes a new day's history entry once per UTC day, so a ~24h
fetch TTL is as fresh as this data ever gets -- reloading the Trends page
sooner than that just reads back what's already stored.
"""

import statistics
import time
from datetime import datetime, timedelta, timezone

from db import get_connection, remembered
from esi_client import fetch_item_names, fetch_market_history, store_items

SYNC_TTL_SECONDS = 24 * 60 * 60

# Old enough to ask again, for a scan. "How fast does this sell" is worth the
# same a few days later, and ESI only answers 100 of these a minute: a scan
# that insisted on today's would spend its time in that queue.
SCAN_MAX_AGE_SECONDS = 7 * 24 * 60 * 60


def is_fresh(region_id, type_id, max_age=SYNC_TTL_SECONDS):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        "SELECT fetched_at FROM market_history_sync WHERE region_id = ? AND type_id = ?",
        (region_id, type_id),
    )
    row = cur.fetchone()
    conn.close()
    return row is not None and (time.time() - row[0]) < max_age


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


def ensure_history_synced(region_id, type_id, force=False, max_age=SYNC_TTL_SECONDS):
    """
    Fetches and persists full daily history for one (region, item) if the
    local copy is missing or older than max_age. Safe to call on
    every Trends page view -- it's a no-op most of the time. A type_id
    with genuinely no trade history in this region (fetch_market_history
    returns []) still gets a sync marker recorded, so a real "nothing to
    show" result isn't refetched from ESI on every single page view either.
    """
    if not force and is_fresh(region_id, type_id, max_age):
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


def _last_days(history, days, asked_at):
    """
    The rows from the `days` days before we asked. From when we ASKED, not
    from today: what was true of an item last Tuesday is an answer, and
    counting the days since as days nobody bought it would be inventing one.
    """
    if not days:
        return history
    asked = (datetime.fromtimestamp(asked_at, timezone.utc) if asked_at
             else datetime.now(timezone.utc))
    since = (asked - timedelta(days=days)).date().isoformat()
    return [row for row in history if row["date"] >= since]


def per_day(history, window_days, key="volume"):
    """
    Average per DAY over a window, from the rows get_history or peek_history
    returned for that same window. Divided by the days, not by the rows: see
    the top of this file. None if there is no history to go by.

    An item that went on sale during the window reads low until it has been
    around that long, which is the safe direction to be wrong in.
    """
    if history is None:
        return None
    return sum(row.get(key) or 0 for row in history) / window_days


# How many of the latest days of trading say what people pay now.
USUAL_PRICE_DAYS = 5
# An asking price this far above that is one nobody has been paying.
ASKING_TOO_MUCH = 1.10


def usual_price(history):
    """
    What people have lately paid for an item off the sell orders: the
    middle one of the highest price on each of the last USUAL_PRICE_DAYS
    days it traded. None if it hasn't traded.

    THE HIGHEST OF A DAY, because the average has the sales straight into
    somebody's buy order in it, and he sells from an order of his own.

    MEASURED ON HIS SALES (2026-12-24, 811 days of an item at Dodixie since
    October): this comes within 10% of what he got 81% of the time, and the
    middle one of them is spot on. The middle one of the last 30 days,
    which arbitrage used until then, does it 62% of the time.
    """
    highs = [row["highest"] for row in history or [] if row.get("highest")]
    return statistics.median(highs[-USUAL_PRICE_DAYS:]) if highs else None


def usual_prices_before(region_id, type_ids, day):
    """
    {type_id: usual_price as it was on the morning of `day`}, for those that
    had traded in the month before.
    """
    conn = get_connection()
    cur = conn.cursor()
    prices = {}
    for type_id in type_ids:
        cur.execute("SELECT highest_price FROM market_history WHERE region_id = ? AND type_id = ? "
                    "AND date >= date(?, '-30 days') AND date < ? ORDER BY date", (region_id, type_id, day, day))
        price = usual_price([{"highest": row[0]} for row in cur.fetchall()])
        if price:
            prices[type_id] = price
    conn.close()
    return prices


def price_to_expect(region_id, type_id, asking):
    """
    (price, asking) -- what one of these will sell for if he lists it now,
    and the lowest asking price when that is NOT it, otherwise None.

    The lowest sell order is a price somebody would LIKE. A Medium Armor
    Repairer I asked 200,000 at Dodixie the day this was written, while
    people had been paying 80,000 and building one costs 82,000: the app
    showed it as money in the bank. So when it is over ASKING_TOO_MUCH
    above the usual price, the usual price is what counts. Less than that
    is no more than the usual price is out by itself.

    Reads what is stored, never EVE. With nothing stored, or no sales in a
    month, the asking price is all there is to go by.
    """
    if asking is None or region_id is None:
        return asking, None
    usual = usual_price(peek_history(region_id, type_id, days=30))
    if usual is None or asking <= usual * ASKING_TOO_MUCH:
        return asking, None
    return usual, asking


# How far back the normal price of an item goes, how many days it has to have
# traded in there, and how far above it counts as unusually high.
NORMAL_PRICE_DAYS = 90
NORMAL_PRICE_NEEDS = 15
# What nobody has looked up for longer than this says nothing about now.
NORMAL_PRICE_KEEPS = 45 * 24 * 60 * 60
UNUSUALLY_HIGH = 1.30


def out_of_date(region_id, type_id):
    """Whether what is stored of it is too old to say what is normal."""
    _rows, asked_at = _known(region_id, type_id)
    return asked_at is not None and time.time() - asked_at > NORMAL_PRICE_KEEPS


def normal_price(region_id, type_id, days=NORMAL_PRICE_DAYS, at_least=NORMAL_PRICE_NEEDS):
    """
    The middle one of the daily highs of the last three months: usual_price over
    a longer time. None when it hardly traded in them, or when they are over:
    the Armor Plates in a rig were 25,000 when they were last looked up, in
    October 2026, and 44,000 in December.
    """
    if out_of_date(region_id, type_id):
        return None
    highs = [row["highest"] for row in peek_history(region_id, type_id, days=days) or [] if row.get("highest")]
    return statistics.median(highs) if len(highs) >= at_least else None


# A day counts for no more than this many ordinary ones.
BULK_DAY = 4


def steady_volume(region_id, type_id):
    """
    How many sell in a day over the last three months, a day of bulk sales
    counting for BULK_DAY of the middle one of the days it traded on. None when
    none did, or nobody has looked.

    113,312 Tungsten Carbide Armor Plates went at Dodixie on 13 December 2026,
    and 1,170 on an ordinary day. The next buyer of a hundred thousand is no
    reason to get a blueprint.
    """
    volumes = [row.get("volume") or 0 for row in peek_history(region_id, type_id, days=NORMAL_PRICE_DAYS) or []]
    traded = [volume for volume in volumes if volume]
    if not traded:
        return None
    most = BULK_DAY * statistics.median(traded)
    return sum(min(volume, most) for volume in volumes) / NORMAL_PRICE_DAYS


def normal_price_if_high(region_id, type_id, price):
    """
    The normal price of an item, when `price` is unusually far above it, and
    otherwise None.

    The maintainer started 27 batches at a price like that between September and
    December 2026. They brought in 155M less than expected; the other 209
    together brought in more (turned_out.py, 2026-12-25). Most of the 27 did
    fine: it is a warning, and nothing is counted differently for it.
    """
    if price is None or region_id is None:
        return None
    normal = normal_price(region_id, type_id)
    return normal if normal is not None and price >= normal * UNUSUALLY_HIGH else None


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
    rows, synced = _known(region_id, type_id)
    if not rows and synced is None:
        return None
    return _last_days(rows, days, synced)


def _known(region_id, type_id):
    """_stored, once a page: a list asks for each item three times over, what it
    sells for, how much of it sells, and what is normal."""
    return remembered(("history", region_id, type_id), lambda: _stored(region_id, type_id))


def _stored(region_id, type_id):
    """(everything stored for it, when it was last looked up or None)"""
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT date, average_price, highest_price, lowest_price, order_count, volume
        FROM market_history
        WHERE region_id = ? AND type_id = ?
        ORDER BY date ASC
    """, (region_id, type_id))
    rows = cur.fetchall()
    cur.execute("SELECT fetched_at FROM market_history_sync WHERE region_id = ? AND type_id = ?",
                (region_id, type_id))
    synced = cur.fetchone()
    conn.close()

    return _rows_to_history(rows), synced[0] if synced else None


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


def get_history(region_id, type_id, days=365, force_refresh=False, max_age=SYNC_TTL_SECONDS):
    """
    Returns the most recent `days` days of daily history for one
    (region, item), oldest first, each as a dict with date/average/
    highest/lowest/order_count/volume. Syncs from ESI first if the local
    copy is stale or missing (see ensure_history_synced). days=None
    returns everything cached (ESI itself caps this at ~13 months, so
    that's the effective ceiling either way).

    See peek_history above for the read-only variant that never fetches.
    """
    ensure_history_synced(region_id, type_id, force=force_refresh, max_age=max_age)
    return peek_history(region_id, type_id, days=days) or []
