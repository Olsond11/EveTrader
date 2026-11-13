"""
app_routes.station_trading_routes -- The /station-trading page and its scan/status routes.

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
from arbitrage_calculator import TRADE_HUBS
from flask import jsonify
from flask import render_template
from flask import request
import standing_orders
import station_trading
import app as _app




@_app.app.route("/station-trading")
def station_trading_page():
    all_hubs = list(TRADE_HUBS.keys())
    # snapshot_with reads LAST_STATION_SCAN_PARAMS in the same lock
    # acquisition as status/results, same as the original code -- see
    # BackgroundJob.snapshot_with's docstring for why that atomicity
    # matters here specifically.
    status, results, last_params = _app.STATION_SCAN_JOB.snapshot_with(lambda: dict(_app.LAST_STATION_SCAN_PARAMS))
    last_hub_name = last_params["hub_name"]
    last_isk_budget = last_params["isk_budget"]
    last_min_margin_pct = last_params["min_margin_pct_pct"]
    last_min_daily_orders = last_params["min_daily_orders"]
    last_max_jumps = last_params["max_jumps"]
    last_max_units_days_of_volume = last_params["max_units_days_of_volume"]
    last_include_standing = last_params["include_standing"]
    return render_template(
        "station_trading.html",
        active_page="station_trading",
        all_hubs=all_hubs,
        hub_name=last_hub_name,
        isk_budget=last_isk_budget,
        min_margin_pct=last_min_margin_pct,
        min_daily_orders=last_min_daily_orders,
        max_jumps=last_max_jumps,
        max_units_days_of_volume=last_max_units_days_of_volume,
        include_standing=last_include_standing,
        standing_limits={
            "max_margin_pct": standing_orders.SLOW_MAX_MARGIN_PCT,
            "max_volatility_pct": standing_orders.SLOW_MAX_VOLATILITY_PCT,
            "max_fill_days": standing_orders.SLOW_MAX_FILL_DAYS,
        },
        results=results,
        scan_status=status,
        hub_cache_status=station_trading.get_hub_cache_status(),
    )


@_app.app.route("/station-trading/scan", methods=["POST"])
def station_trading_scan():
    hub_name = request.form.get("hub_name", _app.get_default_hub())
    if hub_name not in TRADE_HUBS:
        hub_name = _app.get_default_hub()

    try:
        isk_budget = float(request.form.get("isk_budget", station_trading.DEFAULT_ISK_BUDGET))
    except (TypeError, ValueError):
        isk_budget = station_trading.DEFAULT_ISK_BUDGET
    isk_budget = max(1.0, isk_budget)

    try:
        min_margin_pct = float(request.form.get("min_margin_pct", 0.0))
    except (TypeError, ValueError):
        min_margin_pct = 0.0
    min_margin_pct = max(0.0, min_margin_pct)
    min_margin_fraction = min_margin_pct / 100.0

    try:
        min_daily_orders = float(request.form.get("min_daily_orders", station_trading.MIN_DAILY_ORDER_COUNT))
    except (TypeError, ValueError):
        min_daily_orders = station_trading.MIN_DAILY_ORDER_COUNT
    min_daily_orders = max(0.0, min_daily_orders)

    try:
        max_jumps = int(request.form.get("max_jumps", station_trading.DEFAULT_MAX_JUMPS))
    except (TypeError, ValueError):
        max_jumps = station_trading.DEFAULT_MAX_JUMPS
    max_jumps = max(0, min(max_jumps, 10))  # 10 is a sanity ceiling -- a wide-open radius risks a very slow first scan

    try:
        max_units_days_of_volume = float(request.form.get(
            "max_units_days_of_volume", station_trading.DEFAULT_MAX_UNITS_DAYS_OF_VOLUME))
    except (TypeError, ValueError):
        max_units_days_of_volume = station_trading.DEFAULT_MAX_UNITS_DAYS_OF_VOLUME
    max_units_days_of_volume = max(0.0, max_units_days_of_volume)  # 0 disables the cap -- see station_trading.py

    # An unchecked checkbox posts nothing at all, so its absence IS the
    # "off" signal -- but only on a real submit. The form always sends
    # the companion hidden field, so a missing one means this request
    # didn't come from the form and the saved preference should stand.
    if "standing_submitted" in request.form:
        include_standing = "include_standing" in request.form
    else:
        include_standing = _app.LAST_STATION_SCAN_PARAMS["include_standing"]

    started = _app.start_station_scan(hub_name, isk_budget, min_margin_fraction, min_daily_orders, max_jumps,
                                  max_units_days_of_volume, include_standing=include_standing)
    status = _app.STATION_SCAN_JOB.status_only()
    return jsonify({"status": status["status"], "message": status["message"], "started": started})


@_app.app.route("/station-trading/status")
def station_trading_status():
    status, results = _app.STATION_SCAN_JOB.snapshot()
    payload = {
        "status": status["status"],
        "message": status["message"],
        "updated_at": status["updated_at"],
        "results": results,
    }
    return jsonify(payload)
