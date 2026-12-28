"""
market_volatility.py

Backs the Trends page's "Top Movers" panel: a curated-item volatility
screener cross-referenced against event_calendar.py's EVE annual event
calendar. Deliberately scoped to a hand-picked, event-relevant set of
items (see event_calendar.EVENTS' item_keywords) rather than the full
~10-15k marketable catalog -- scanning everything would mean thousands of
ESI history calls per refresh, with the same 429 rate-limit risk this app
has hit before (see station_trading/industry_calculator's comments on
that). This stays fast and targeted instead.

IMPORTANT FRAMING: this is a heuristic historical screener, not a
prediction. "Score" combines how big this item's price swings have
historically gotten over a 7-day window with whether a relevant EVE event
is coming up soon -- it says an item HAS moved a lot before under similar
conditions and MIGHT again, never that it WILL. The Trends page's copy
should keep that framing; nothing here should be presented as investment
advice or a guarantee.
"""

import statistics

from db import get_connection
from esi_client import fetch_type_ids_by_exact_name, store_items
import event_calendar
import market_history
from arbitrage_calculator import TRADE_HUBS

# Below this many usable (non-null average price) daily rows, an item's
# history is too thin to compute a meaningful 7-day-move statistic from --
# skip it at that hub rather than let one or two data points produce a
# wildly noisy "move %". Deliberately low: several of these items (AT
# ships, event SKINs) are rare by nature, so a strict liquidity floor
# would filter out exactly the items this screener exists to surface.
MIN_HISTORY_ROWS = 5
# How many days of history to look back for the "recent volatility"
# figure (day-over-day price swinginess) -- separate from the max-7-day-
# move figure below, which always looks across ALL cached history.
RECENT_VOLATILITY_WINDOW_DAYS = 30
# Multiplicative boost applied to an item's score when at least one of its
# matched events is active or starting within EVENT_LOOKAHEAD_DAYS --
# makes event-imminent items rise to the top without letting the event
# tag completely override an item with a genuinely bigger historical move.
EVENT_SCORE_BOOST = 0.5
EVENT_LOOKAHEAD_DAYS = 14
# Some keywords (e.g. "Yoiul", "Capsuleer Day") match dozens of real items
# -- mostly SKIN variants and cosmetic clothing across every ship/avatar
# slot CCP has ever themed for that event. Capping how many local matches
# each keyword contributes keeps the total candidate pool (and therefore
# the number of market_history ESI fetches a scan can trigger) bounded and
# fast, matching the curated "few hundred items" scope this screener is
# meant to stay within -- not a judgment that the excluded matches don't
# matter, just a speed/coverage tradeoff. candidates_found in the scan
# result always reflects what actually got scanned, so this cap is never
# silently invisible.
MAX_MATCHES_PER_KEYWORD = 15


def resolve_candidate_items():
    """
    Builds the full curated candidate list from event_calendar.EVENTS'
    item_keywords -- local `items` table substring search for every
    keyword, PLUS a direct ESI exact-name lookup (see
    esi_client.fetch_type_ids_by_exact_name) for any event flagged
    exact_names=True whose keyword found nothing locally (used for this
    year's Alliance Tournament prize ship names, which are brand new and
    likely not in anyone's local cache yet).

    Returns a list of {type_id, name, matched_events: [event_key, ...]}.
    Newly-resolved-via-ESI items are persisted to the local `items` table
    before returning, so market_history's FK constraint doesn't reject the
    history insert later.
    """
    conn = get_connection()
    cur = conn.cursor()

    candidates = {}  # type_id -> {"type_id":, "name":, "matched_events": set()}
    newly_resolved = []

    for event in event_calendar.EVENTS:
        for keyword in event.get("item_keywords") or []:
            cur.execute(
                "SELECT type_id, name FROM items WHERE name LIKE ? ORDER BY type_id LIMIT ?",
                (f"%{keyword}%", MAX_MATCHES_PER_KEYWORD),
            )
            rows = cur.fetchall()

            if not rows and event.get("exact_names"):
                try:
                    resolved = fetch_type_ids_by_exact_name([keyword])
                except Exception:
                    resolved = []  # ESI hiccup -- this keyword just won't surface this scan
                rows = [(r["id"], r["name"]) for r in resolved]
                newly_resolved.extend(resolved)

            for type_id, name in rows:
                entry = candidates.setdefault(type_id, {"type_id": type_id, "name": name, "matched_events": set()})
                entry["matched_events"].add(event["key"])

    conn.close()

    if newly_resolved:
        store_items(newly_resolved)

    result = []
    for c in candidates.values():
        c["matched_events"] = sorted(c["matched_events"])
        result.append(c)
    return result


# A day whose average is this many times over or under what the item usually
# goes for was somebody giving one away, or mistyping. See _real_prices.
NOT_A_PRICE = 10


def _real_prices(history):
    """
    The history without the days that were not a price.

    Half the things this screen looks at sell one or two a day, so a single
    SKIN handed to a friend for 0.01 ISK IS that day's average, and the next
    ordinary sale was a rise of ten million percent. On the maintainer's own database
    the whole list was those (2026-12-23): the top row read
    60,050,000,000%. Measured against the middle of the item's own averages,
    which one odd day can't move.
    """
    prices = [h["average"] for h in history if h["average"]]
    if not prices:
        return []
    usual = statistics.median(prices)
    return [h for h in history if h["average"]
            and usual / NOT_A_PRICE <= h["average"] <= usual * NOT_A_PRICE]


def _max_7day_move_pct(history):
    """
    Largest absolute % change between any two average-price points 7 rows
    apart anywhere in the cached history -- "how big has this item's
    weekly move historically gotten," the core historical-data signal
    this screener ranks on. Row-index-based (not calendar-day-based): ESI
    only emits a row for days the item actually traded, so 7 rows apart is
    "7 trading days" for a thin item, which is the more meaningful
    comparison anyway -- a calendar-day window would just silently skip
    over an illiquid item's gaps.
    """
    prices = [h["average"] for h in history if h["average"] is not None]
    if len(prices) < 2:
        return 0.0
    window = min(7, len(prices) - 1)
    best = 0.0
    for i in range(len(prices) - window):
        start, end = prices[i], prices[i + window]
        if start <= 0:
            continue
        move = abs(end - start) / start * 100
        if move > best:
            best = move
    return best


def _recent_volatility_pct(history):
    """
    Standard deviation of day-over-day % price changes over the most
    recent RECENT_VOLATILITY_WINDOW_DAYS rows -- a "how jumpy has this
    been lately" complement to the max-7-day-move figure above, which
    looks at the single biggest historical move rather than typical
    day-to-day swinginess.
    """
    prices = [h["average"] for h in history if h["average"] is not None]
    recent = prices[-RECENT_VOLATILITY_WINDOW_DAYS:]
    if len(recent) < 3:
        return 0.0
    pct_changes = []
    for i in range(1, len(recent)):
        prev = recent[i - 1]
        if prev and prev > 0:
            pct_changes.append((recent[i] - prev) / prev * 100)
    if len(pct_changes) < 2:
        return 0.0
    return statistics.stdev(pct_changes)


def _score_candidate(candidate, upcoming_event_keys):
    """
    Scans every trade hub for this candidate, keeps whichever hub shows
    the strongest historical signal (thin/rare items often only show real
    activity at one hub), and returns a fully-described result dict, or
    None if no hub had enough usable history (see MIN_HISTORY_ROWS).
    """
    best = None

    for hub_name, region_id in TRADE_HUBS.items():
        try:
            history = market_history.get_history(region_id, candidate["type_id"], days=None)
        except Exception:
            continue  # ESI hiccup for this hub -- try the next one

        history = _real_prices(history)
        usable_rows = len(history)
        if usable_rows < MIN_HISTORY_ROWS:
            continue

        max_move = _max_7day_move_pct(history)
        if best is None or max_move > best["max_7d_move_pct"]:
            recent = market_history.peek_history(
                region_id, candidate["type_id"], days=RECENT_VOLATILITY_WINDOW_DAYS)
            best = {
                "type_id": candidate["type_id"],
                "name": candidate["name"],
                "hub": hub_name,
                "max_7d_move_pct": max_move,
                "recent_volatility_pct": _recent_volatility_pct(history),
                "avg_daily_volume": market_history.per_day(recent, RECENT_VOLATILITY_WINDOW_DAYS) or 0.0,
                "avg_daily_orders": market_history.per_day(
                    recent, RECENT_VOLATILITY_WINDOW_DAYS, "order_count") or 0.0,
                "latest_average": history[-1]["average"],
                "days_of_history": usable_rows,
            }

    if best is None:
        return None

    matched_event_keys = set(candidate["matched_events"])
    triggered = [e for e in upcoming_event_keys if e["key"] in matched_event_keys]
    event_boost = EVENT_SCORE_BOOST if triggered else 0.0

    best["matched_events"] = candidate["matched_events"]
    best["upcoming_events"] = triggered
    best["score"] = best["max_7d_move_pct"] * (1 + event_boost)
    return best


def scan_top_movers(limit=20):
    """
    The main entry point: resolves the curated candidate list, scores
    every one of them against every hub, and returns the top `limit` by
    score along with basic coverage stats (candidates found vs. actually
    scoreable) so the UI can be upfront about what got skipped rather than
    silently showing a shorter-than-expected list with no explanation.
    """
    candidates = resolve_candidate_items()
    upcoming_events = event_calendar.get_upcoming_events(within_days=EVENT_LOOKAHEAD_DAYS)

    scored = []
    skipped = 0
    for candidate in candidates:
        result = _score_candidate(candidate, upcoming_events)
        if result is None:
            skipped += 1
        else:
            scored.append(result)

    scored.sort(key=lambda r: r["score"], reverse=True)

    return {
        "movers": scored[:limit],
        "candidates_found": len(candidates),
        "candidates_scored": len(scored),
        "candidates_skipped_no_history": skipped,
        "upcoming_events": upcoming_events,
    }
