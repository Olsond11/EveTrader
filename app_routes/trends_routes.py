"""
app_routes.trends_routes -- The /trends page and its search/warm-cache/movers/weekday routes.

Pulled out of the original flat app.py during the 2026-09 package
split (see PACKAGING_PLAN.md) -- purely a physical move, no behavior
changed.
`import app as _app` below is NOT a normal cross-module import -- it is
how this file reaches back into app.py's own namespace for: (1) every
name regression tests monkeypatch directly on `app` (e.g.
`flaskapp.get_token = fake_get_token`, `flaskapp._refresh_industry_data =
fake_refresh_industry`) -- patching `app.X` only rewrites app.py's own
copy, not a bare reference living in a different file, so any such call
made from here has to go through `_app.X(...)`; (2) the two genuinely
REBOUND globals, ALERTS and SCAN_RESULTS (reassigned via `global ALERTS`/
`global SCAN_RESULTS` elsewhere in app.py) -- a plain `from app import
ALERTS` would only capture a stale one-time snapshot; and (3), for
simplicity and to avoid needing to prove case-by-case which references
are "safe" to import directly, every other name this file uses that's
defined in app.py itself or in a *different* app_routes file (shared
state, BackgroundJob instances, locks, and helper functions like
get_default_hub/_selected_character_context). This is the same
"self-import so a patch is always observed" discipline
industry_calculator.py's own split uses for its 9 monkeypatched names,
applied here to app.py's larger and more varied monkeypatch/shared-state
surface. Safe regardless of load order or whether app.py is run directly
(`python app.py`) or imported (`import app as flaskapp` in tests) --
app.py registers itself in `sys.modules["app"]` before importing any of
these files (see the comment there), so `import app as _app` here always
resolves to that one real, shared module object.
"""
from datetime import date

from arbitrage_calculator import TRADE_HUBS
import db
import event_calendar
from flask import jsonify
import market_browser
import market_history
import market_volatility
from flask import render_template
from flask import request
import trade_timing
import app as _app




@_app.app.route("/trends")
def trends():
    """
    Item search + hub picker up top; below that, either a daily price/
    volume chart for whichever item is selected (covering up to the last
    ~365 days ESI has -- see market_history.get_history) or the "Top
    Movers" panel (see market_volatility.py), toggled by the `view` query
    param. Search only looks through the local `items` cache (see
    market_browser.search_items), which normally only holds items your
    own trades/orders/scans have touched -- catalog_warmed / the warm-
    cache button below let you pull in the full ~10-15k tradeable-item
    catalog so search can find anything.
    """
    view = request.args.get("view", "chart")
    if view not in ("chart", "movers", "weekday"):
        view = "chart"

    hub = request.args.get("hub", _app.get_default_hub())
    if hub not in TRADE_HUBS:
        hub = _app.get_default_hub()

    type_id_raw = request.args.get("type_id", "")
    type_id = int(type_id_raw) if type_id_raw.isdigit() else None

    item_name = None
    history = []
    stats = None
    error = None

    if type_id is not None:
        region_id = TRADE_HUBS[hub]
        # "Refresh now" link below the chart -- forces a re-pull from ESI
        # even if the local copy is within market_history.SYNC_TTL_SECONDS.
        force_refresh = request.args.get("refresh") == "1"
        try:
            history = market_history.get_history(region_id, type_id, force_refresh=force_refresh)
            item = market_browser.get_item_name_and_volume(type_id)
            item_name = item["name"] if item else f"Type ID {type_id}"
        except Exception as exc:
            error = f"Couldn't load market history: {exc}"
            history = []

        if history:
            volumes = [h["volume"] or 0 for h in history]
            highs = [h["highest"] for h in history if h["highest"] is not None]
            lows = [h["lowest"] for h in history if h["lowest"] is not None]
            orders = [h["order_count"] or 0 for h in history]
            # Per day of the period, not per day it traded: ESI leaves out
            # the days with no sales (see market_history).
            asked = date.today()
            covered = max(1, (asked - date.fromisoformat(history[0]["date"])).days)
            stats = {
                "days_covered": covered,
                "days_traded": len(history),
                "avg_daily_volume": sum(volumes) / covered,
                "avg_daily_orders": sum(orders) / covered,
                "period_high": max(highs) if highs else None,
                "period_low": min(lows) if lows else None,
                "latest_average": history[-1]["average"],
                "latest_date": history[-1]["date"],
            }
        elif not error:
            error = f"Nobody has traded this at {hub} in the time EVE keeps."

    # Somewhere to start from, on a page that is otherwise empty until
    # something has been typed.
    traded_most = []
    if view == "chart" and type_id is None:
        conn = db.get_connection()
        traded_most = [{"type_id": row[0], "name": row[1]} for row in conn.execute(
            "SELECT t.type_id, i.name FROM transactions t JOIN items i ON i.type_id = t.type_id "
            "GROUP BY t.type_id ORDER BY COUNT(*) DESC, i.name LIMIT 14")]
        conn.close()

    warm_status = _app.TRENDS_WARM_JOB.status_only()
    movers_status, movers_results = _app.MOVERS_JOB.snapshot()
    weekday_status, weekday_results = _app.WEEKDAY_JOB.snapshot()

    # The event calendar itself is cheap (no ESI calls, no DB access) --
    # always compute it fresh for display rather than only showing
    # whatever upcoming_events happened to be baked into the last scan
    # result, so "what's coming up" stays accurate even if the last scan
    # is days old or a scan has never been run yet.
    upcoming_events = event_calendar.get_upcoming_events(within_days=market_volatility.EVENT_LOOKAHEAD_DAYS)

    return render_template(
        "trends.html",
        active_page="trends",
        view=view,
        hub_names=list(TRADE_HUBS.keys()),
        selected_hub=hub,
        type_id=type_id,
        item_name=item_name,
        history=history,
        stats=stats,
        traded_most=traded_most,
        error=error,
        catalog_warmed=market_browser.is_full_catalog_warmed(),
        trends_warm_status=warm_status,
        movers_status=movers_status,
        movers_results=movers_results,
        weekday_status=weekday_status,
        weekday_results=weekday_results,
        weekday_default_limit=_app.WEEKDAY_DEFAULT_LIMIT,
        weekday_default_market_days=_app.WEEKDAY_DEFAULT_MARKET_DAYS,
        weekday_market_days_choices=_app.WEEKDAY_MARKET_DAYS_CHOICES,
        weekday_local_tz_label=trade_timing.get_local_timezone_label(),
        upcoming_events=upcoming_events,
    )


@_app.app.route("/trends/search")
def trends_search():
    """
    Backs the item-search-as-you-type box on the Trends page --
    market_browser.search_items already does the actual ranked local-cache
    lookup, this just exposes it as JSON over AJAX.
    """
    query = request.args.get("q", "")
    return jsonify(market_browser.search_items(query))


@_app.app.route("/trends/warm_cache", methods=["POST"])
def trends_warm_cache():
    started = _app.start_trends_item_cache_warm()
    status = _app.TRENDS_WARM_JOB.status_only()
    return jsonify({"started": started, "status": status["status"], "message": status["message"]})


@_app.app.route("/trends/warm_status")
def trends_warm_status():
    status = _app.TRENDS_WARM_JOB.status_only()
    return jsonify(status)


@_app.app.route("/trends/movers/scan", methods=["POST"])
def trends_movers_scan():
    started = _app.start_movers_scan()
    status = _app.MOVERS_JOB.status_only()
    return jsonify({"started": started, "status": status["status"], "message": status["message"]})


@_app.app.route("/trends/movers/status")
def trends_movers_status():
    return jsonify(_app.MOVERS_JOB.status_only())


@_app.app.route("/trends/weekday/scan", methods=["POST"])
def trends_weekday_scan():
    """
    Kicks off a Best Days scan for the hub/limit/market_days submitted
    from the tab's own controls (see templates/trends.html's
    weekday-hub-select/weekday-limit-select/weekday-days-select) -- unlike
    Top Movers, this result IS hub-specific (see trade_timing.py), so hub
    has to travel with the scan request rather than being fixed.
    """
    hub = request.form.get("hub", _app.get_default_hub())
    if hub not in TRADE_HUBS:
        hub = _app.get_default_hub()

    try:
        limit = int(request.form.get("limit", _app.WEEKDAY_DEFAULT_LIMIT))
    except (TypeError, ValueError):
        limit = _app.WEEKDAY_DEFAULT_LIMIT
    limit = max(1, min(limit, 50))

    try:
        market_days = int(request.form.get("market_days", _app.WEEKDAY_DEFAULT_MARKET_DAYS))
    except (TypeError, ValueError):
        market_days = _app.WEEKDAY_DEFAULT_MARKET_DAYS
    if market_days not in _app.WEEKDAY_MARKET_DAYS_CHOICES:
        market_days = _app.WEEKDAY_DEFAULT_MARKET_DAYS

    started = _app.start_weekday_scan(hub, limit, market_days)
    status = _app.WEEKDAY_JOB.status_only()
    return jsonify({"started": started, "status": status["status"], "message": status["message"]})


@_app.app.route("/trends/weekday/status")
def trends_weekday_status():
    return jsonify(_app.WEEKDAY_JOB.status_only())
