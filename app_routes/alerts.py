"""
app_routes.alerts -- Arbitrage alert watcher -- periodic scan for alert-worthy opportunities and the ALERTS feed.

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
from arbitrage_calculator import scan_hub_against_all
import threading
import time
import app as _app




def _add_alert(alert):
    with _app.SCAN_LOCK:
        _app.ALERTS.insert(0, alert)
        _app.ALERTS = _app.ALERTS[:10]


def _check_alerts():
    # Only the "outbound" leg of each scan (buy at origin_hub, sell at
    # destination_hub) is used here, deliberately -- NOT "inbound" too.
    # scan_hub_against_all's inbound leg for (origin_hub, H) is buy@H
    # sell@origin_hub, which is the EXACT SAME real trade as the outbound
    # leg of scan_hub_against_all(H, ...) for (H, origin_hub) -- and since
    # the outer loop below already scans from every hub as the origin, that
    # second computation happens anyway. Processing both directions here
    # used to alert on every real directed trade TWICE: once correctly
    # labeled via its own outbound leg, and once via the other hub's
    # inbound leg, which reused that scan's origin_hub/destination_hub
    # fields (never swapped to reflect the reversed buy/sell direction) --
    # so the SAME trade showed up as two alerts with identical net_profit
    # and profit_per_m3 but one of the two routes backwards (e.g. both
    # "Amarr -> Jita" and "Jita -> Amarr" for what was really only ever an
    # Amarr -> Jita opportunity). Outbound-only, looped across every origin
    # hub, already covers every directed hub pair exactly once with
    # correctly-labeled origin/destination -- no inbound pass needed.
    now = time.time()
    for origin_hub in TRADE_HUBS:
        try:
            # allow_history_fetch=False (the maintainer, 2026-10-05). This loop runs
            # on a five-minute timer across every hub pair, and the
            # absorption cap added to the scanner the same day needs daily
            # traded volume per item -- which, on a cold history cache,
            # means an ESI round-trip EACH. Letting a background sweep pull
            # those would be thousands of unattended requests every cycle,
            # the same rate-limit trap peek_full_hub_caches already exists
            # to keep this app out of. So alerts use whatever history is
            # already stored and leave the rest uncapped; a scan the maintainer runs
            # himself still fetches, because he's waiting on it.
            results_by_hub = scan_hub_against_all(
                origin_hub, _app.DEFAULT_CARGO_M3, allow_history_fetch=False)
        except Exception:
            continue

        for destination_hub, data in results_by_hub.items():
            for item in data.get("outbound", []):
                net_profit = float(item.get("net_profit") or 0)
                profit_per_m3 = float(item.get("profit_per_m3") or 0)
                if net_profit < _app.ALERT_THRESHOLD_NET_PROFIT and profit_per_m3 < _app.ALERT_THRESHOLD_PROFIT_PER_M3:
                    continue

                route_key = f"{origin_hub}->{destination_hub}:{item.get('type_id')}"
                last_seen = _app.LAST_ALERT_SEEN.get(route_key, 0)
                if now - last_seen < _app.ALERT_COOLDOWN_SECONDS:
                    continue

                alert = {
                    "route_key": route_key,
                    "origin_hub": origin_hub,
                    "destination_hub": destination_hub,
                    "direction": "outbound",
                    "item_name": item.get("name", "Unknown"),
                    "type_id": item.get("type_id"),
                    "net_profit": net_profit,
                    "profit_per_m3": profit_per_m3,
                    "time": now,
                }
                _app.LAST_ALERT_SEEN[route_key] = now
                _add_alert(alert)


def alert_watcher():
    while True:
        time.sleep(_app.ALERT_CHECK_INTERVAL_SECONDS)
        _check_alerts()


def start_alert_watcher():
    watcher_thread = threading.Thread(target=alert_watcher, daemon=True)
    watcher_thread.start()
