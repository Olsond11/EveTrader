"""
trade_timing.py

Trends page's "Best Days" tab -- for your most-frequently-traded items, is
there a day of the week that's historically cheaper to buy on or richer to
sell on? The maintainer, 2026-09-04: "Is there a way to track items I am commonly
buying and selling to see the best time of the week to buy and sell?",
then, on which data source to use: "using a combination of my trades and
market history will be the best route... Default to most frequently
traded."

Two data sources, combined per item rather than merged into one number:

  - Your OWN transaction history (the `transactions` table -- every buy/
    sell ESI's wallet endpoint has ever handed this app, already synced,
    no new ESI calls needed to read it). This is what you've actually
    paid or gotten paid, but for anything you don't trade constantly the
    weekday breakdown is a thin sample -- a handful of trades split across
    7 buckets is easy to over-read.

  - The wider market's own daily history (market_history.py -- the same
    table/cache the Item Chart tab already reads, one row per day per
    region/item, refreshed at most once per 24h per item). Averaging that
    across a trailing window (market_days, e.g. the last 180 days) gives
    a far bigger sample per weekday -- roughly days/7 of them -- so it's
    the more statistically trustworthy signal for "which weekday tends to
    be cheap/rich," even though it describes the whole market rather than
    specifically what you've gotten at your own trade locations.

"Best day" is always picked from the MARKET side (bigger sample); the
personal side is shown alongside it, per weekday, so you can see whether
your own trading has actually been landing on the good days or not.

Weekdays throughout are read off in THIS MACHINE'S OWN LOCAL TIME ZONE --
whatever Windows itself is currently set to (Settings > Time & language >
Date & time), via Python's standard astimezone() with no argument, the
same mechanism the OS clock/every other local desktop app already uses.
The maintainer, 2026-09-04: "can you have this line up with my current location
eastern time zone" -- rather than hardcoding "Eastern" (which would
quietly go stale the moment this runs somewhere else, or the system's own
time zone setting ever changes, e.g. from travel or a DST rule update),
this just asks the OS what zone it's set to right now, so it stays correct
automatically with nothing to configure. See _local_weekday_index and
_local_weekday_index_for_market_day below for how each data source gets
converted.

This is a historical tendency, not a prediction -- see the Trends page's
own disclaimer text for the same caveat the Top Movers panel already
carries.
"""

import datetime
import time

from db import get_connection
import market_history

WEEKDAY_LABELS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]

# Below this many sampled days for a given weekday within the scan window,
# that weekday's market average is flagged "thin" in the per-item
# breakdown rather than trusted at face value -- a window/7 average is
# already a small-sample estimate at the best of times, and something
# under ~4 real days behind it is little better than one day's noise.
THIN_SAMPLE_DAYS = 4


def _parse_utc_datetime(date_str):
    """
    Parses an ESI UTC timestamp (e.g. "2026-08-31T10:23:45Z") into an
    aware UTC datetime. ESI always uses a trailing "Z" (Zulu/UTC) rather
    than an explicit "+00:00" offset -- datetime.fromisoformat only
    started accepting "Z" directly as of Python 3.11, so this swaps it for
    "+00:00" itself rather than assuming a specific Python version.
    """
    if date_str.endswith("Z"):
        date_str = date_str[:-1] + "+00:00"
    dt = datetime.datetime.fromisoformat(date_str)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt


def _local_weekday_index(date_str):
    """
    transactions.date is a full ESI UTC timestamp (down to the second),
    so this is an exact conversion -- parse it as UTC, then astimezone()
    with no argument to convert to this machine's own local time zone
    (see module docstring), and read the weekday off THAT. A trade made
    at, say, 2026-09-02T02:00:00Z is 2026-09-01T22:00:00 in US Eastern --
    a full calendar day earlier locally -- so this matters most for trades
    made near UTC midnight.
    """
    return _parse_utc_datetime(date_str).astimezone().weekday()


def _local_weekday_index_for_market_day(date_only_str):
    """
    market_history.date is a bare "YYYY-MM-DD" -- ESI publishes exactly
    ONE row per UTC calendar day (see market_history.py), an aggregate
    over that whole 24h UTC day, not a single instant, so there's no way
    to re-slice it into a different time zone's day boundaries without
    intraday data ESI simply doesn't expose.

    The best available stand-in is that UTC day's own midpoint (12:00
    UTC), converted to local time the same way _local_weekday_index does.
    Doing it as a real conversion (rather than just keeping the date
    as-is) means this is provably correct rather than merely "usually
    right" -- for any time zone within 12h of UTC (every real one), noon
    UTC always still falls on that same UTC calendar date once converted,
    so in practice it reads the same day of the week most people would
    expect, but it also degrades sanely (via one consistent rule, not a
    hand-waved guess) if this were ever run somewhere unusual.
    """
    midpoint = datetime.datetime.fromisoformat(date_only_str + "T12:00:00+00:00")
    return midpoint.astimezone().weekday()


def get_local_timezone_label():
    """
    A human-readable stamp of whatever local time zone this machine is
    CURRENTLY reading as (e.g. "EDT (UTC-04:00)") -- shown on the Best
    Days tab so it's obvious at a glance which zone the weekdays below are
    using, rather than leaving that as an invisible assumption. Purely
    informational -- doesn't affect the scan itself, which always converts
    fresh at scan/render time regardless of what this says.
    """
    local_now = datetime.datetime.now().astimezone()
    offset = local_now.utcoffset() or datetime.timedelta(0)
    total_minutes = int(offset.total_seconds() // 60)
    sign = "+" if total_minutes >= 0 else "-"
    hh, mm = divmod(abs(total_minutes), 60)
    tz_name = local_now.tzname() or "local time"
    return f"{tz_name} (UTC{sign}{hh:02d}:{mm:02d})"


def get_most_traded_items(limit=10):
    """
    Your most-frequently-traded items, ranked by total transaction count
    (buys + sells combined) across your ENTIRE synced wallet history --
    matching.run_matching similarly operates over full history rather than
    any trailing window, and "commonly buying and selling" is naturally an
    all-time question rather than a recent one. total_quantity and the
    trade_count tie-break give deterministic ordering when two items have
    traded the same number of times.

    Things he BUILT are not things he bought. A finished job is stored as
    a purchase at cost (a negative transaction_id, manufactured_lots.py) so
    the profit report can match sales to it. Counted here (until
    2026-12-22) nearly all the "buys" of something he makes were his own
    jobs, and the "average price you buy at" was what they cost to build.

    Returns [{type_id, name, trade_count, buy_count, sell_count,
    total_quantity}, ...], most-traded first, capped at `limit`. Empty
    list if there's no transaction history yet (nothing synced, or a
    brand-new install).
    """
    limit = max(1, int(limit))
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT
            t.type_id,
            items.name,
            COUNT(*) AS trade_count,
            SUM(CASE WHEN t.is_buy = 1 THEN 1 ELSE 0 END) AS buy_count,
            SUM(CASE WHEN t.is_buy = 0 THEN 1 ELSE 0 END) AS sell_count,
            SUM(t.quantity) AS total_quantity
        FROM transactions t
        JOIN items ON items.type_id = t.type_id
        WHERE t.transaction_id > 0
        GROUP BY t.type_id
        ORDER BY trade_count DESC, total_quantity DESC, t.type_id ASC
        LIMIT ?
    """, (limit,))
    rows = cur.fetchall()
    conn.close()
    return [
        {
            "type_id": r[0],
            "name": r[1],
            "trade_count": r[2],
            "buy_count": r[3],
            "sell_count": r[4],
            "total_quantity": r[5],
        }
        for r in rows
    ]


def get_personal_weekday_breakdown(type_id):
    """
    Your own buy/sell activity for one item, bucketed by weekday. Prices
    are volume-weighted (total ISK / total units for that weekday), not a
    plain average of each transaction's unit_price -- the same convention
    market_history's own "average_price" column already uses, so the two
    sides of the comparison are computed the same way rather than one
    being transaction-weighted and the other unit-weighted.

    Returns a list of 7 dicts, Monday first (index 0), each:
    {weekday, buy_count, buy_avg_price, sell_count, sell_avg_price} --
    the *_avg_price fields are None for a weekday you've never bought/sold
    this item on.
    """
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT date, quantity, unit_price, is_buy
        FROM transactions
        WHERE type_id = ? AND transaction_id > 0
    """, (type_id,))
    rows = cur.fetchall()
    conn.close()

    buy_value = [0.0] * 7
    buy_qty = [0] * 7
    buy_count = [0] * 7
    sell_value = [0.0] * 7
    sell_qty = [0] * 7
    sell_count = [0] * 7

    for date, quantity, unit_price, is_buy in rows:
        wd = _local_weekday_index(date)
        if is_buy:
            buy_value[wd] += quantity * unit_price
            buy_qty[wd] += quantity
            buy_count[wd] += 1
        else:
            sell_value[wd] += quantity * unit_price
            sell_qty[wd] += quantity
            sell_count[wd] += 1

    return [
        {
            "weekday": WEEKDAY_LABELS[wd],
            "buy_count": buy_count[wd],
            "buy_avg_price": (buy_value[wd] / buy_qty[wd]) if buy_qty[wd] else None,
            "sell_count": sell_count[wd],
            "sell_avg_price": (sell_value[wd] / sell_qty[wd]) if sell_qty[wd] else None,
        }
        for wd in range(7)
    ]


def get_market_weekday_breakdown(region_id, type_id, market_days=180):
    """
    The wider market's daily average price for one item at one region,
    bucketed by weekday, over the trailing `market_days` days of
    market_history (syncing from ESI first if stale/missing -- see
    market_history.get_history; most calls are cache hits since the Item
    Chart tab or a previous scan has usually already pulled this item).

    Returns a list of 7 dicts, Monday first: {weekday, sample_days,
    avg_price, avg_volume} -- sample_days is how many of the window's days
    actually had a priced history row on that weekday (out of roughly
    market_days / 7); avg_price/avg_volume are None when sample_days is 0.
    """
    history = market_history.get_history(region_id, type_id, days=market_days)

    price_sum = [0.0] * 7
    price_count = [0] * 7
    volume_sum = [0] * 7

    for h in history:
        if h["average"] is None:
            continue
        wd = _local_weekday_index_for_market_day(h["date"])
        price_sum[wd] += h["average"]
        price_count[wd] += 1
        volume_sum[wd] += h["volume"] or 0

    return [
        {
            "weekday": WEEKDAY_LABELS[wd],
            "sample_days": price_count[wd],
            "avg_price": (price_sum[wd] / price_count[wd]) if price_count[wd] else None,
            "avg_volume": (volume_sum[wd] / price_count[wd]) if price_count[wd] else None,
        }
        for wd in range(7)
    ]


def scan_weekday_patterns(hub_name, region_id, limit=10, market_days=180):
    """
    The full "Best Days" scan: your top `limit` most-traded items, each
    with its personal + market weekday breakdowns combined into one set of
    per-weekday rows, plus a best-day-to-buy/best-day-to-sell pick (from
    the market side -- see module docstring for why).

    Returns {hub_name, market_days, limit, scanned_at, results: [...]}.
    (Named "results", not "items" -- Jinja resolves a dict's ".items"
    attribute to the dict's own built-in .items() method before it falls
    back to a same-named key, so a template doing `weekday_results.items`
    would silently get a bound method instead of this list and blow up
    trying to iterate it. See templates/trends.html's Best Days panel.)
    Each item dict is get_most_traded_items' own row plus:
      - weekday_rows: 7 dicts (Monday first), each combining that
        weekday's personal buy/sell figures with its market avg_price/
        sample_days and an is_thin_sample flag (sample_days <
        THIN_SAMPLE_DAYS).
      - best_buy_weekday/best_buy_price: the weekday with the LOWEST
        market avg_price (None if the item has no priced market history
        in this window at this hub -- e.g. never synced here, or genuinely
        untraded at this hub).
      - best_sell_weekday/best_sell_price: the weekday with the HIGHEST
        market avg_price.
      - weekday_spread_pct: how much richer best_sell_price is than
        best_buy_price, as a percent of best_buy_price -- a quick sense of
        how much a "buy low day / sell high day" strategy could be worth
        BEFORE broker fees/tax/hauling, which this deliberately doesn't
        net out (see arbitrage_calculator for those -- this tab is about
        timing, not full trade economics).
      - priced_weekday_count: how many of the 7 weekdays had ANY market
        history in the window (0-7) -- under 7 means at least one weekday
        never had a priced day at all, a stronger red flag than an
        individual thin sample.
    """
    items = get_most_traded_items(limit=limit)
    results = []

    for item in items:
        type_id = item["type_id"]
        personal = get_personal_weekday_breakdown(type_id)
        market = get_market_weekday_breakdown(region_id, type_id, market_days=market_days)

        weekday_rows = []
        for wd in range(7):
            p = personal[wd]
            m = market[wd]
            weekday_rows.append({
                "weekday": WEEKDAY_LABELS[wd],
                "buy_count": p["buy_count"],
                "buy_avg_price": p["buy_avg_price"],
                "sell_count": p["sell_count"],
                "sell_avg_price": p["sell_avg_price"],
                "market_avg_price": m["avg_price"],
                "market_sample_days": m["sample_days"],
                "is_thin_sample": m["sample_days"] > 0 and m["sample_days"] < THIN_SAMPLE_DAYS,
            })

        priced = [row for row in weekday_rows if row["market_avg_price"] is not None]
        if priced:
            best_buy = min(priced, key=lambda row: row["market_avg_price"])
            best_sell = max(priced, key=lambda row: row["market_avg_price"])
            spread_pct = (
                (best_sell["market_avg_price"] - best_buy["market_avg_price"]) / best_buy["market_avg_price"] * 100
                if best_buy["market_avg_price"] else None
            )
        else:
            best_buy = None
            best_sell = None
            spread_pct = None

        results.append({
            **item,
            "weekday_rows": weekday_rows,
            "best_buy_weekday": best_buy["weekday"] if best_buy else None,
            "best_buy_price": best_buy["market_avg_price"] if best_buy else None,
            "best_sell_weekday": best_sell["weekday"] if best_sell else None,
            "best_sell_price": best_sell["market_avg_price"] if best_sell else None,
            "weekday_spread_pct": spread_pct,
            "priced_weekday_count": len(priced),
        })

    return {
        "hub_name": hub_name,
        "market_days": market_days,
        "limit": limit,
        "scanned_at": time.time(),
        "results": results,
    }
