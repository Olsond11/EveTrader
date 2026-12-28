"""
app_routes.scans -- Background-scan starter functions for every scan type in the app (hub-to-hub arbitrage, station trading, opportunities/trends/movers/weekday cache warms).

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
from arbitrage_calculator import MIN_PROFIT_MARGIN
from arbitrage_calculator import TRADE_HUBS
import build_plan
import db
import esi_client
import market_browser
import market_universe
import market_volatility
from arbitrage_calculator import scan_hub_against_all
import station_trading
import threading
import time
import traceback
import trade_timing
import app as _app




def update_scan_progress(status, percent, step, message=None, total_steps=None, completed_steps=0, hub_total=None, hub_done=None):
    with _app.SCAN_LOCK:
        now = time.time()
        started_at = _app.SCAN_PROGRESS.get("started_at")
        if status == "running" and started_at is None:
            _app.SCAN_PROGRESS["started_at"] = now
            started_at = now

        previous_step = _app.SCAN_PROGRESS.get("step")
        if step != previous_step or status != _app.SCAN_PROGRESS.get("status"):
            _app.SCAN_PROGRESS["segment_started_at"] = now

        if total_steps is not None:
            _app.SCAN_PROGRESS["total_steps"] = max(1, int(total_steps))
        if completed_steps is not None:
            _app.SCAN_PROGRESS["completed_steps"] = max(0, int(completed_steps))
        if hub_total is not None:
            _app.SCAN_PROGRESS["hub_total"] = max(0, int(hub_total))
        if hub_done is not None:
            _app.SCAN_PROGRESS["hub_done"] = max(0, int(hub_done))

        if message is None:
            message = {
                "building": "Loading market data...",
                "filtering": "Filtering liquid orders...",
                "scanning": "Scanning hub routes...",
                "ranking": "Ranking the best trades...",
                "complete": "Scan complete",
            }.get(step, "Working...")

        elapsed = max(0.0, now - (started_at or now))
        eta_seconds = 0
        total_steps_value = _app.SCAN_PROGRESS.get("total_steps") or 0
        completed_steps_value = _app.SCAN_PROGRESS.get("completed_steps") or 0
        if total_steps_value and completed_steps_value >= 0 and status == "running" and elapsed > 0:
            remaining_steps = max(total_steps_value - completed_steps_value, 0)
            if completed_steps_value > 0:
                avg_seconds_per_step = elapsed / completed_steps_value
                eta_seconds = max(0, int(avg_seconds_per_step * remaining_steps))

                if step == "scanning":
                    segment_elapsed = max(0.0, now - (_app.SCAN_PROGRESS.get("segment_started_at") or now))
                    remaining_hubs = max((_app.SCAN_PROGRESS.get("hub_total") or 0) - (_app.SCAN_PROGRESS.get("hub_done") or 0), 0)
                    hub_estimate = max(0, int((segment_elapsed / max(completed_steps_value, 1)) * remaining_hubs))
                    eta_seconds = max(eta_seconds, hub_estimate)
        elif percent > 0 and percent < 100 and elapsed > 0:
            eta_seconds = max(0, int((elapsed / percent) * (100 - percent) - elapsed))

        _app.SCAN_PROGRESS["status"] = status
        _app.SCAN_PROGRESS["percent"] = percent
        _app.SCAN_PROGRESS["step"] = step
        _app.SCAN_PROGRESS["message"] = message
        _app.SCAN_PROGRESS["eta_seconds"] = eta_seconds
        _app.SCAN_PROGRESS["updated_at"] = now


def _in_background(work):
    """
    The same work, for a thread nobody is waiting on: it keeps its database
    connections (db.reuse_connections) and stands in line for ESI's market
    history instead of giving up on it (esi_client.willing_to_wait).
    """
    def run():
        with db.reuse_connections(), esi_client.willing_to_wait():
            return work()
    return run


def start_background_scan(cargo_m3, origin_hub, target_hubs=None, min_profit_margin=MIN_PROFIT_MARGIN, min_order_count=_app.DEFAULT_MIN_ORDER_COUNT, min_isk_depth=_app.DEFAULT_MIN_ISK_DEPTH, min_fill_value_isk=_app.DEFAULT_MIN_FILL_VALUE_ISK, hold_category_names=None, freight_mode=False, exit_mode=None, isk_budget=0.0, max_units_days_of_volume=None, both_ways=False):
    with _app.SCAN_LOCK:
        if _app.SCAN_PROGRESS.get("status") == "running":
            return False
        _app.SCAN_RESULTS = None
        _app.LAST_SCAN_PARAMS["origin_hub"] = origin_hub
        _app.LAST_SCAN_PARAMS["cargo_m3"] = cargo_m3
        _app.LAST_SCAN_PARAMS["target_hubs"] = list(target_hubs) if target_hubs is not None else None
        _app.LAST_SCAN_PARAMS["both_ways"] = both_ways
        _app.LAST_SCAN_PARAMS["min_profit_margin_pct"] = min_profit_margin * 100
        _app.LAST_SCAN_PARAMS["min_order_count"] = min_order_count
        _app.LAST_SCAN_PARAMS["min_isk_depth"] = min_isk_depth
        _app.LAST_SCAN_PARAMS["min_fill_value_isk"] = min_fill_value_isk
        _app.LAST_SCAN_PARAMS["hold_category_names"] = tuple(hold_category_names) if hold_category_names else None
        _app.LAST_SCAN_PARAMS["freight_mode"] = freight_mode
        _app.LAST_SCAN_PARAMS["exit_mode"] = exit_mode or _app.DEFAULT_EXIT_MODE
        _app.LAST_SCAN_PARAMS["isk_budget"] = isk_budget
        _app.LAST_SCAN_PARAMS["max_units_days_of_volume"] = (
            _app.DEFAULT_MAX_UNITS_DAYS_OF_VOLUME if max_units_days_of_volume is None
            else max_units_days_of_volume)
        _app.SCAN_PROGRESS["status"] = "running"
        _app.SCAN_PROGRESS["percent"] = 4
        _app.SCAN_PROGRESS["step"] = "building"
        _app.SCAN_PROGRESS["message"] = "Starting scan..."
        _app.SCAN_PROGRESS["eta_seconds"] = 0
        _app.SCAN_PROGRESS["total_steps"] = 0
        _app.SCAN_PROGRESS["completed_steps"] = 0
        _app.SCAN_PROGRESS["hub_total"] = 0
        _app.SCAN_PROGRESS["hub_done"] = 0
        _app.SCAN_PROGRESS["started_at"] = time.time()
        _app.SCAN_PROGRESS["segment_started_at"] = _app.SCAN_PROGRESS["started_at"]
        _app.SCAN_PROGRESS["updated_at"] = _app.SCAN_PROGRESS["started_at"]

    def worker():
        try:
            def progress_callback(status, percent, step, message=None, total_steps=None, completed_steps=0, hub_total=None, hub_done=None, results_snapshot=None):
                update_scan_progress(
                    status,
                    percent,
                    step,
                    message,
                    total_steps=total_steps,
                    completed_steps=completed_steps,
                    hub_total=hub_total,
                    hub_done=hub_done,
                )
                if results_snapshot is not None:
                    with _app.SCAN_LOCK:
                        _app.SCAN_RESULTS = results_snapshot

            # Resolving hold_category_names to actual type_ids happens
            # here in the worker thread, not before the thread starts --
            # it reuses market_universe.build_allowed_type_ids()'s own
            # disk cache (same function the normal scan universe is built
            # from, see market_universe.SPECIALIZED_HOLD_PRESETS' comment
            # for why this is safe), but a cache miss means a live ESI
            # group-tree walk, and that shouldn't block the POST response
            # any more than the rest of the scan already doesn't.
            type_id_filter = None
            if hold_category_names:
                type_id_filter = market_universe.build_allowed_type_ids(allowed_category_names=set(hold_category_names))

            with db.reuse_connections(), esi_client.willing_to_wait():
                results = scan_hub_against_all(
                    origin_hub, cargo_m3, target_hubs=target_hubs, both_ways=both_ways, progress_callback=progress_callback,
                    min_profit_margin=min_profit_margin,
                    min_order_count=min_order_count, min_isk_depth=min_isk_depth,
                    min_fill_value_isk=min_fill_value_isk,
                    type_id_filter=type_id_filter, freight_mode=freight_mode,
                    exit_mode=exit_mode or _app.DEFAULT_EXIT_MODE,
                    isk_budget=isk_budget,
                    max_units_days_of_volume=(
                        _app.DEFAULT_MAX_UNITS_DAYS_OF_VOLUME
                        if max_units_days_of_volume is None else max_units_days_of_volume),
                )
            with _app.SCAN_LOCK:
                _app.SCAN_RESULTS = results
            update_scan_progress("done", 100, "complete", "Scan complete")
        except Exception as exc:
            traceback.print_exc()
            update_scan_progress("error", 100, "failed", f"Scan failed: {exc}")
            with _app.SCAN_LOCK:
                _app.SCAN_RESULTS = None

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    return True


def start_station_scan(hub_name, isk_budget, min_margin_pct, min_daily_orders, max_jumps,
                       max_units_days_of_volume, include_standing=True):
    """
    Same "don't block the whole app on a market fetch" reasoning as
    start_background_scan -- station_trading.get_or_build_hubs() fetches a
    full region's order book on a cache miss, which is exactly
    the kind of multi-second-plus network call that made the Overview page
    hang before that got fixed for the hub-to-hub scanner earlier. Running
    it in a background thread + polling avoids repeating that mistake here.
    Quick Haul (see station_trading.scan_quick_haul) can additionally need
    to resolve a brand-new stargate-graph neighborhood the first time a
    given hub/max_jumps combination is scanned, which is its own
    multi-second-plus burst of ESI calls -- same reasoning applies.
    """
    def _record_last_params():
        # Runs atomically with STATION_SCAN_JOB's own running-check (see
        # on_confirmed_start below) -- this page-state (what the form
        # redisplays) must only update when a scan actually starts, same
        # as the original code: a request refused because a scan was
        # already running must never overwrite it with the refused
        # request's own params.
        _app.LAST_STATION_SCAN_PARAMS["hub_name"] = hub_name
        _app.LAST_STATION_SCAN_PARAMS["isk_budget"] = isk_budget
        _app.LAST_STATION_SCAN_PARAMS["min_margin_pct_pct"] = min_margin_pct * 100
        _app.LAST_STATION_SCAN_PARAMS["min_daily_orders"] = min_daily_orders
        _app.LAST_STATION_SCAN_PARAMS["max_jumps"] = max_jumps
        _app.LAST_STATION_SCAN_PARAMS["max_units_days_of_volume"] = max_units_days_of_volume
        _app.LAST_STATION_SCAN_PARAMS["include_standing"] = include_standing

    def work():
        return station_trading.scan_station_trading(
            hub_name, isk_budget=isk_budget, min_margin_pct=min_margin_pct,
            min_daily_orders=min_daily_orders, max_jumps=max_jumps,
            max_units_days_of_volume=max_units_days_of_volume,
            include_standing=include_standing,
            progress=_app.STATION_SCAN_JOB.say,
        )

    return _app.STATION_SCAN_JOB.start(
        _in_background(work),
        running_message=f"Loading the prices at {hub_name}...",
        done_message_fn=lambda results: (
            f"Found {results['margin']['total_found']} margin trade(s), "
            f"{results['flips']['total_found']} instant flip(s), "
            f"{results['haul']['total_found']} quick haul(s)"
            + (f", {results['standing']['total_found']} standing-order candidate(s)."
               if results.get("standing") else ".")
        ),
        clear_result_on_error=True,
        clear_result_on_start=True,
        on_confirmed_start=_record_last_params,
    )


def start_opportunities_cache_warm():
    def work():
        station_trading.get_or_build_full_hub_caches(force_refresh=True)
        try:
            build_plan.work_out_prices()
        except Exception:
            traceback.print_exc()       # the prices are loaded all the same

    return _app.OPPORTUNITIES_WARM_JOB.start(
        _in_background(work),
        running_message="Loading prices from all five hubs. This can take a minute...",
        done_message_fn=lambda _result: "Prices loaded.",
        error_message_fn=lambda exc: f"Prices couldn't be loaded: {exc}",
    )


def start_trends_item_cache_warm():
    """
    Same background-thread-plus-poll pattern as
    start_opportunities_cache_warm above, for a different underlying job:
    market_browser.warm_full_item_cache() -- the Trends page's item search
    box only ever searches the local `items` table, which normally only
    holds whatever items your own trades/orders/scans happened to touch.
    This loads the full ~10-15k marketable-item catalog so search can find
    anything, not just items you've personally traded before.
    """
    return _app.TRENDS_WARM_JOB.start(
        _in_background(market_browser.warm_full_item_cache),
        running_message="Loading the full item catalog so search can find anything tradeable (can take up to 30s)...",
        done_message_fn=lambda added: (
            f"Item catalog ready ({added} new items added)." if added
            else "Item catalog already up to date."
        ),
        error_message_fn=lambda exc: f"Catalog load failed: {exc}",
    )


def start_movers_scan():
    return _app.MOVERS_JOB.start(
        _in_background(lambda: market_volatility.scan_top_movers(limit=20)),
        running_message="Scanning curated event-linked items across all hubs (can take a few minutes on a cold cache)...",
        done_message_fn=lambda result: (
            f"Scanned {result['candidates_scored']} of {result['candidates_found']} "
            f"candidate items ({result['candidates_skipped_no_history']} had too little history to score)."
        ),
    )


def start_weekday_scan(hub, limit, market_days):
    def work():
        region_id = TRADE_HUBS[hub]
        return trade_timing.scan_weekday_patterns(hub, region_id, limit=limit, market_days=market_days)

    return _app.WEEKDAY_JOB.start(
        _in_background(work),
        running_message=f"Scanning your top {limit} traded items' weekday pricing at {hub}...",
        done_message_fn=lambda result: f"Scanned {len(result['results'])} item(s) at {hub}.",
    )
