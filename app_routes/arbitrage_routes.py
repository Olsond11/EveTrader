"""
app_routes.arbitrage_routes -- The /arbitrage page, its scan/status routes, and the cargo-profile routes.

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
from db import get_connection
from arbitrage_calculator import get_hub_cache_status
from flask import jsonify
import hauler_config
import market_browser
import market_share
import market_universe
from flask import redirect
from flask import render_template
from flask import request
from flask import url_for
import app as _app




@_app.app.route("/arbitrage/hub_prices/<int:type_id>")
def arbitrage_hub_prices(type_id):
    """
    Click-to-expand per-row "compare all hubs" on a scanner result --
    built on market_browser's per-hub order book lookup rather than
    duplicating that logic, and fetched only when a row is actually
    expanded rather than for every visible result (which could easily be
    dozens of items x 5 hubs of ESI calls if done eagerly).
    """
    try:
        book = market_browser.get_item_order_book_all_hubs(type_id)
        return jsonify({"ok": True, "hub_summary": book["hub_summary"]})
    except Exception as exc:
        return jsonify({"ok": False, "message": str(exc)}), 502


def _all_routes(results_by_hub, origin_hub, by_volume):
    """
    (rows, how many were found) -- every hub's routes, both ways, as the one
    list the page shows: best first, by the measure the scan itself used,
    and the ones whose sales aren't known after the ones whose are.

    Two things are added to each. Where it goes, because a row on its own no
    longer sits under a heading that says so. And how long HE would take to
    sell it: the scan's days_to_sell is how long the whole market would,
    which is the right limit on how much to bring and a poor answer to "when
    do I have my ISK back" (2026-12-23, see market_share.py).
    """
    shares = market_share.measure()
    rows, found = [], 0
    for hub, data in (results_by_hub or {}).items():
        found += (data.get("outbound_total") or 0) + (data.get("inbound_total") or 0)
        for way, sell_hub in (("outbound", hub), ("inbound", origin_hub)):
            for route in data.get(way) or []:
                share = market_share.share_for(TRADE_HUBS.get(sell_hub), route["type_id"], False, shares)
                days = route.get("days_to_sell")
                rows.append({**route, "other_hub": hub, "way": "out" if way == "outbound" else "back",
                             "days_to_sell": days,
                             "your_days": market_share.days_to_sell(days, 1, share["share"]),
                             "share_note": market_share.in_words(share, False)})
    measure = "profit_per_m3" if by_volume else "net_profit"
    rows.sort(key=lambda r: (r["days_to_sell"] is not None, r[measure]), reverse=True)
    return rows, max(found, len(rows))


@_app.app.route("/arbitrage")
def arbitrage():
    all_hubs = list(TRADE_HUBS.keys())
    with _app.SCAN_LOCK:
        last_origin_hub = _app.LAST_SCAN_PARAMS["origin_hub"]
        last_cargo_m3 = _app.LAST_SCAN_PARAMS["cargo_m3"]
        last_target_hubs = _app.LAST_SCAN_PARAMS["target_hubs"]
        last_both_ways = _app.LAST_SCAN_PARAMS["both_ways"]
        last_min_margin_pct = _app.LAST_SCAN_PARAMS["min_profit_margin_pct"]
        last_min_order_count = _app.LAST_SCAN_PARAMS["min_order_count"]
        last_min_isk_depth = _app.LAST_SCAN_PARAMS["min_isk_depth"]
        last_min_fill_value_isk = _app.LAST_SCAN_PARAMS["min_fill_value_isk"]
        last_hold_category_names = _app.LAST_SCAN_PARAMS["hold_category_names"]
        last_freight_mode = _app.LAST_SCAN_PARAMS["freight_mode"]
        last_exit_mode = _app.LAST_SCAN_PARAMS["exit_mode"]
        last_isk_budget = _app.LAST_SCAN_PARAMS["isk_budget"]
        last_days_of_volume = _app.LAST_SCAN_PARAMS["max_units_days_of_volume"]

        # The progress bar's own JS poll loop already shows "Scan complete"
        # (or the error message) for the brief window between the scan
        # finishing and the automatic `window.location.href = '/arbitrage'`
        # redirect it triggers -- so by the time THIS render happens, that
        # feedback has already been delivered once. Without this reset,
        # SCAN_PROGRESS just sits at status="done"/percent=100 forever
        # (nothing else ever sets it back), so the Jinja
        # `{% if scan_progress.status == 'running' or scan_progress.status
        # == 'done' %}visible{% endif %}` check on scan-progress-wrap kept
        # showing a stuck "100% -- Done" bar on every later page load --
        # not just the immediate post-scan redirect, but any unrelated
        # visit to /arbitrage days afterward -- right up until the next
        # scan overwrites it. Resetting here, right after this "done" state
        # has been read for the one render that's entitled to show it,
        # means every subsequent load starts from a clean idle bar again.
        scan_error = _app.SCAN_PROGRESS["message"] if _app.SCAN_PROGRESS["status"] == "error" else None
        if _app.SCAN_PROGRESS["status"] in ("done", "error"):
            _app.SCAN_PROGRESS["status"] = "idle"
            _app.SCAN_PROGRESS["percent"] = 0
            _app.SCAN_PROGRESS["step"] = "waiting"
            _app.SCAN_PROGRESS["message"] = "Ready"
            _app.SCAN_PROGRESS["eta_seconds"] = 0
            _app.SCAN_PROGRESS["total_steps"] = 0
            _app.SCAN_PROGRESS["completed_steps"] = 0
            _app.SCAN_PROGRESS["hub_total"] = 0
            _app.SCAN_PROGRESS["hub_done"] = 0
            _app.SCAN_PROGRESS["started_at"] = None
            _app.SCAN_PROGRESS["segment_started_at"] = None
            _app.SCAN_PROGRESS["updated_at"] = None
    # None (no scan run yet this process) -> every hub
    # defaults to checked, same as the old always-checked behavior.
    if last_target_hubs is None:
        last_origin_hub = _app.get_default_hub()        # his own, until there has been a scan
    selected_target_hubs = last_target_hubs if last_target_hubs is not None else all_hubs

    # Which named liquidity preset (see market_universe.LIQUIDITY_PRESETS)
    # matches the currently-saved raw values, so the dropdown opens on the
    # right option instead of always resetting to "Balanced". Falls back
    # to "custom" (which reveals the raw number fields again) for anyone
    # whose saved values don't exactly match one of the three presets --
    # e.g. a value entered before this dropdown existed, or genuine
    # hand-tuning.
    selected_liquidity_preset = "custom"
    for preset_name, preset in market_universe.LIQUIDITY_PRESETS.items():
        if preset["min_order_count"] == last_min_order_count and preset["min_isk_depth"] == last_min_isk_depth:
            selected_liquidity_preset = preset_name
            break

    # Named cargo profiles the user has saved (see Schema.sql's
    # cargo_profiles comment) -- lets the scan form offer a "which ship am
    # I flying" dropdown that fills in cargo_m3, instead of retyping a raw
    # number every time cargo space changes with what's being hauled.
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT id, name, cargo_m3 FROM cargo_profiles ORDER BY name")
    cargo_profiles = [{"id": row[0], "name": row[1], "cargo_m3": row[2]} for row in cur.fetchall()]
    conn.close()
    # Same "does the saved raw value match a known option" pattern as the
    # liquidity preset above -- if last_cargo_m3 exactly matches a saved
    # profile's capacity, open the dropdown on that profile; otherwise it
    # falls back to "Custom" (None) so the plain number field is what's in
    # control, same as before this dropdown existed.
    selected_cargo_profile_id = None
    for profile in cargo_profiles:
        if profile["cargo_m3"] == last_cargo_m3:
            selected_cargo_profile_id = profile["id"]
            break

    # Which character the "Ship" dropdown's skill-adjusted cargo figures
    # come from -- the app-wide selected character (the maintainer, 2026-09-03; see
    # SELECTED_CHARACTER_SETTING_KEY near the top of this file). Used to
    # be its own separate per-page setting (2026-08-31); now shares the
    # same selection as Production and the new Overview-page widget, so
    # picking a character anywhere applies here too. Listed characters
    # drive the "Skills from" dropdown; selected_skill_character_id is
    # which one is currently picked (falls back to the primary character,
    # same pattern as the liquidity preset / cargo profile selections
    # above).
    skill_characters, selected_skill_character_id, _ = _app._selected_character_context()

    # Resolved (skill-adjusted, see market_universe.resolve_*) preset
    # ships/holds for the "Ship" dropdown, scoped to the character picked
    # above. Computed fresh per page load (not cached) since it depends
    # on that character's currently synced skills, which change over
    # time -- these functions are cheap (a couple of indexed local DB
    # queries), not an ESI call.
    resolved_ship_presets = market_universe.resolve_ship_cargo_presets(character_id=selected_skill_character_id)
    resolved_hold_presets = market_universe.resolve_specialized_hold_presets(character_id=selected_skill_character_id)

    # Same matching pattern as the liquidity preset / cargo profile above
    # -- if the saved hold_category_names matches a known specialized
    # hold's own category_names (order-independent), re-select that
    # option on reload; otherwise the dropdown falls back to whatever
    # cargo_profile/ship matching already applies (a hold-restricted scan
    # was not what produced the currently-saved state).
    selected_hold_key = None
    if last_hold_category_names:
        last_set = set(last_hold_category_names)
        for faction_holds in resolved_hold_presets.values():
            for hold in faction_holds:
                if set(hold["category_names"]) == last_set:
                    selected_hold_key = hold["key"]
                    break
            if selected_hold_key:
                break

    results_by_hub = _app.SCAN_RESULTS
    routes, routes_found = _all_routes(results_by_hub, last_origin_hub, by_volume=not last_freight_mode)
    return render_template(
        "arbitrage.html",
        active_page="arbitrage",
        results_by_hub=results_by_hub,
        routes=routes,
        routes_found=routes_found,
        not_checked=sum(data.get("not_checked") or 0 for data in (results_by_hub or {}).values()),
        scan_error=scan_error,
        cargo_m3=last_cargo_m3,
        origin_hub=last_origin_hub,
        hub_names=all_hubs,
        all_hubs=all_hubs,
        selected_target_hubs=selected_target_hubs,
        both_ways=last_both_ways,
        scan_progress=_app.SCAN_PROGRESS,
        min_profit_margin_pct=last_min_margin_pct,
        min_order_count=last_min_order_count,
        min_isk_depth=last_min_isk_depth,
        min_fill_value_isk=last_min_fill_value_isk,
        liquidity_presets=market_universe.LIQUIDITY_PRESETS,
        selected_liquidity_preset=selected_liquidity_preset,
        cargo_profiles=cargo_profiles,
        selected_cargo_profile_id=selected_cargo_profile_id,
        ship_cargo_presets=resolved_ship_presets,
        hold_presets=resolved_hold_presets,
        skill_characters=skill_characters,
        selected_skill_character_id=selected_skill_character_id,
        selected_hold_key=selected_hold_key,
        selected_hold_category_names_csv=",".join(last_hold_category_names) if last_hold_category_names else "",
        hub_cache_status=get_hub_cache_status(),
        freight_mode=last_freight_mode,
        hauling_service_m3=hauler_config.get_hauler_rates()["max_cargo_m3"],
        exit_mode=last_exit_mode,
        exit_sell_order=_app.EXIT_SELL_ORDER,
        isk_budget=last_isk_budget,
        max_units_days_of_volume=last_days_of_volume,
    )


@_app.app.route("/cargo-profiles/add", methods=["POST"])
def cargo_profiles_add():
    """
    Saves (or renames-in-place, via ON CONFLICT) a named cargo profile from
    the Arbitrage page's "Manage ships" mini-form. Plain POST + redirect
    back to the referring page, same pattern as /refresh -- this is just
    local data management, not worth an AJAX round trip.
    """
    name = (request.form.get("name") or "").strip()
    try:
        # int, not float -- cargo_m3 is treated as a whole number
        # everywhere else in this app (the raw scan-form field, and
        # arbitrage_scan()'s int(request.form.get("cargo_m3"))), and the
        # cargo_profiles table's column type matches. See Schema.sql's
        # comment on cargo_profiles for why a float here caused a real bug.
        cargo_m3 = int(float(request.form.get("cargo_m3")))
    except (TypeError, ValueError):
        cargo_m3 = None

    if name and cargo_m3 and cargo_m3 > 0:
        conn = get_connection()
        conn.execute(
            """
            INSERT INTO cargo_profiles (name, cargo_m3) VALUES (?, ?)
            ON CONFLICT(name) DO UPDATE SET cargo_m3 = excluded.cargo_m3
            """,
            (name, cargo_m3),
        )
        conn.commit()
        conn.close()

    return redirect(url_for("arbitrage"))


@_app.app.route("/cargo-profiles/delete/<int:profile_id>", methods=["POST"])
def cargo_profiles_delete(profile_id):
    conn = get_connection()
    conn.execute("DELETE FROM cargo_profiles WHERE id = ?", (profile_id,))
    conn.commit()
    conn.close()
    return redirect(url_for("arbitrage"))


@_app.app.route("/arbitrage/status")
def arbitrage_status():
    with _app.SCAN_LOCK:
        payload = {
            "status": _app.SCAN_PROGRESS["status"],
            "percent": _app.SCAN_PROGRESS["percent"],
            "step": _app.SCAN_PROGRESS["step"],
            "message": _app.SCAN_PROGRESS["message"],
            "eta_seconds": _app.SCAN_PROGRESS["eta_seconds"],
            "total_steps": _app.SCAN_PROGRESS["total_steps"],
            "completed_steps": _app.SCAN_PROGRESS["completed_steps"],
            "hub_total": _app.SCAN_PROGRESS["hub_total"],
            "hub_done": _app.SCAN_PROGRESS["hub_done"],
            "started_at": _app.SCAN_PROGRESS["started_at"],
            "updated_at": _app.SCAN_PROGRESS["updated_at"],
            # How many hubs there is something to show for. The routes
            # themselves are on the page: this is asked every second.
            "hubs_ready": len(_app.SCAN_RESULTS or {}),
        }
    return jsonify(payload)


@_app.app.route("/arbitrage/scan", methods=["POST"])
def arbitrage_scan():
    # Same "parse, fall back to the default on garbage input" pattern as
    # every other numeric field below (and as cargo_profiles_add already
    # does for this same field) -- previously a missing/blank/non-numeric
    # cargo_m3 (e.g. a cleared form field) raised an unhandled ValueError
    # here and turned into a 500 instead of falling back like the rest of
    # this form does.
    try:
        cargo_m3 = int(float(request.form.get("cargo_m3", _app.DEFAULT_CARGO_M3)))
    except (TypeError, ValueError):
        cargo_m3 = _app.DEFAULT_CARGO_M3
    cargo_m3 = max(1, cargo_m3)
    origin_hub = request.form.get("origin_hub", _app.get_default_hub())

    # The hubs ticked, the one he is at among them if it is: the scan leaves
    # that one out, and the page has to open with it still ticked. It came
    # back unticked, so picking another hub to start from next left Dodixie
    # out of the comparison without a word (2026-12-26).
    target_hubs = [hub for hub in TRADE_HUBS if hub in request.form.getlist("target_hubs")] or list(TRADE_HUBS)

    try:
        min_profit_margin_pct = float(request.form.get("min_profit_margin_pct", _app.DEFAULT_MIN_PROFIT_MARGIN_PCT))
    except (TypeError, ValueError):
        min_profit_margin_pct = _app.DEFAULT_MIN_PROFIT_MARGIN_PCT
    min_profit_margin_pct = max(0.0, min_profit_margin_pct)
    min_profit_margin = min_profit_margin_pct / 100.0

    # Liquidity/fill thresholds -- same "parse, clamp to a sane floor,
    # fall back to the default on garbage input" pattern as
    # min_profit_margin_pct above. Floored at 0 (not the module defaults)
    # so a user can deliberately zero these out to see literally
    # everything that clears the margin/net-profit bars, same as setting
    # min_profit_margin_pct to 0 already lets them do.
    try:
        min_order_count = int(request.form.get("min_order_count", _app.DEFAULT_MIN_ORDER_COUNT))
    except (TypeError, ValueError):
        min_order_count = _app.DEFAULT_MIN_ORDER_COUNT
    min_order_count = max(0, min_order_count)

    try:
        min_isk_depth = float(request.form.get("min_isk_depth", _app.DEFAULT_MIN_ISK_DEPTH))
    except (TypeError, ValueError):
        min_isk_depth = _app.DEFAULT_MIN_ISK_DEPTH
    min_isk_depth = max(0.0, min_isk_depth)

    try:
        min_fill_value_isk = float(request.form.get("min_fill_value_isk", _app.DEFAULT_MIN_FILL_VALUE_ISK))
    except (TypeError, ValueError):
        min_fill_value_isk = _app.DEFAULT_MIN_FILL_VALUE_ISK
    min_fill_value_isk = max(0.0, min_fill_value_isk)

    # Set by the "Ship" dropdown's JS when a specialized-hold preset
    # (Kryos/Epithal/Miasmos -- see market_universe.SPECIALIZED_HOLD_PRESETS)
    # is selected -- a comma-separated list of market group names to
    # restrict this scan to. Empty/absent (the normal case) means no
    # restriction, same as before this feature existed.
    hold_category_names_param = (request.form.get("hold_category_names") or "").strip()
    hold_category_names = [n for n in hold_category_names_param.split(",") if n] or None

    # A plain checkbox -- present in the submitted form data at all (any
    # value) means checked; browsers omit it entirely when unchecked.
    freight_mode = "freight_mode" in request.form

    # How the trade exits at the far end (the maintainer, 2026-10-05). Anything the
    # form doesn't recognise falls back to the default rather than
    # erroring -- it arrives from a browser, same reasoning as the
    # unrecognised ?profit_range= on the Overview.
    exit_mode = request.form.get("exit_mode", _app.DEFAULT_EXIT_MODE)
    if exit_mode not in _app.EXIT_MODES:
        exit_mode = _app.DEFAULT_EXIT_MODE

    # Budget and patience. Both floored at 0, where 0 means "no limit" --
    # not "nothing", which is what a clamp to some minimum would quietly
    # turn an empty box into.
    try:
        isk_budget = float(request.form.get("isk_budget") or 0)
    except (TypeError, ValueError):
        isk_budget = 0.0
    isk_budget = max(0.0, isk_budget)

    try:
        max_units_days_of_volume = float(request.form.get("max_units_days_of_volume") or 0)
    except (TypeError, ValueError):
        max_units_days_of_volume = _app.DEFAULT_MAX_UNITS_DAYS_OF_VOLUME
    max_units_days_of_volume = max(0.0, max_units_days_of_volume)

    started = _app.start_background_scan(
        cargo_m3, origin_hub, target_hubs=target_hubs, both_ways="both_ways" in request.form,
        min_profit_margin=min_profit_margin,
        min_order_count=min_order_count,
        min_isk_depth=min_isk_depth, min_fill_value_isk=min_fill_value_isk,
        hold_category_names=hold_category_names, freight_mode=freight_mode,
        exit_mode=exit_mode, isk_budget=isk_budget, max_units_days_of_volume=max_units_days_of_volume,
    )
    if not started:
        return jsonify({
            "status": _app.SCAN_PROGRESS["status"],
            "step": _app.SCAN_PROGRESS["step"],
            "message": _app.SCAN_PROGRESS["message"],
            "percent": _app.SCAN_PROGRESS["percent"],
            "eta_seconds": _app.SCAN_PROGRESS["eta_seconds"],
        })

    return jsonify({
        "status": "started",
        "step": _app.SCAN_PROGRESS["step"],
        "message": _app.SCAN_PROGRESS["message"],
        "percent": _app.SCAN_PROGRESS["percent"],
        "eta_seconds": _app.SCAN_PROGRESS["eta_seconds"],
    })
