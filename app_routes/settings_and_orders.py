"""
app_routes.settings_and_orders -- The /settings page, /orders page, and the open-in-game routes.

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
import arbitrage_calculator
from arbitrage_calculator import TRADE_HUBS
import db
import auth
import app_identity
import app_log
import app_window
import my_jobs
import update_check
from arbitrage_calculator import get_default_broker_fee_rate
from arbitrage_calculator import get_default_sales_tax_rate
import backups
import undercut_check
from undercut_check import get_order_statuses, get_orders_cache_status
import hauler_config
import industry_calculator
from flask import jsonify
import math
import time
from esi_client import open_market_details
from flask import redirect
from flask import render_template
from flask import request
import requests
from esi_client import set_autopilot_waypoint
from arbitrage_calculator import set_default_broker_fee_rate
from arbitrage_calculator import set_default_sales_tax_rate
import market_universe
import report
import station_trading
import unlisted
import where_to_sell
from flask import url_for
import app as _app




# ---------------------------------------------------------------------------
# Settings page -- the maintainer, 2026-09-03: "I don't want anyone having to edit the
# source. All settings should have a GUI to set and change them."
# (PACKAGING_PLAN.md item 5.) Every value here is a genuine personal/
# real-world assumption this app can't compute for you (a freight quote,
# your station's own tax rate, a last-resort fee fallback, which hub you
# default to) -- NOT a universal EVE constant or an algorithm-tuning knob,
# and NOT already editable elsewhere (auto-refresh and the Abyssal-exclude
# toggle already have their own GUI controls above; this page deliberately
# doesn't duplicate those). Each module owns its own get/set functions
# (hauler_config, industry_calculator, arbitrage_calculator, and
# get_default_hub/set_default_hub above) -- this route is just the form
# that calls them, same "saved value falls back to a sane default"
# convention used everywhere else in this app.
#
# Percentage fields are STORED as fractions (matching how the calculation
# code already expects them -- see e.g. DEFAULT_MIN_PROFIT_MARGIN_PCT's own
# comment above) but shown/edited here as plain percentages (e.g. "0.25"
# meaning 0.25%, not 0.0025) -- the same convention the rest of this app's
# UI already uses, so this page doesn't introduce a second convention to
# remember.
# ---------------------------------------------------------------------------

def _parse_settings_float(raw, field_label, errors, allow_zero=True):
    """
    Shared validation for every numeric Settings field: must parse as a
    float, and must be non-negative (or strictly positive, when
    allow_zero=False -- used for hauler_max_cargo_m3, since a zero-size
    contract cap is nonsensical, not just unusual). Appends a human-
    readable message to `errors` and returns None on failure rather than
    raising, so the route can collect every field's error at once instead
    of stopping at the first bad one.
    """
    try:
        value = float(raw)
    except (TypeError, ValueError):
        errors.append(f"{field_label} must be a number.")
        return None
    # float("inf")/float("nan") both parse successfully above (Python's
    # own float() accepts them) and neither is caught by the < 0 checks
    # below -- inf passes the non-negative check outright, and every
    # comparison against nan is False, so nan would silently sail through
    # as "not negative" too. Rejected explicitly here rather than relying
    # on the sign checks, since a value that reaches set_hauler_rates/
    # set_facility_tax_rate/etc as inf or nan poisons every downstream
    # calculation that reads it back (install cost, hauler fee, effective
    # fee rate all become nan/inf silently, with no obvious symptom other
    # than "the numbers stopped making sense" until this page is visited
    # again to fix it).
    if not math.isfinite(value):
        errors.append(f"{field_label} must be a finite number.")
        return None
    if allow_zero and value < 0:
        errors.append(f"{field_label} can't be negative.")
        return None
    if not allow_zero and value <= 0:
        errors.append(f"{field_label} must be greater than zero.")
        return None
    return value


def _clean_settings_number(value):
    """
    Formats a stored setting for redisplay in the Settings form -- without
    this, a value that's ever been saved (even once) shows binary-float
    noise forever after: the percent round-trip (x / 100, later * 100) can
    land on e.g. 3.7000000000000006 instead of 3.7, and a plain whole
    number like the hauler base fee redisplays as 2000000.0 instead of
    2000000, since it's read back through get_setting/float() rather than
    staying the original int literal from HAULER_RATES. Rounds away that
    noise and collapses a whole number back to plain int form; the
    validation on save (_parse_settings_float, above) is unaffected by
    this -- it's purely how a value already in app_settings gets shown
    back to the user.
    """
    rounded = round(value, 6)
    return int(rounded) if rounded == int(rounded) else rounded


def _refining_station_rows():
    """
    Configured refining stations with their names resolved, plus every
    station the selected character actually holds blueprints at so there
    is something to pick from without typing a location id (the maintainer,
    2026-10-15 -- he refines at the production station, so that's the
    list that matters).
    """
    configured = {row["location_id"]: row for row in db.list_refining_stations()}

    conn = db.get_connection()
    cur = conn.cursor()
    corp_ids = report._corp_ids_in_scope(cur, None)
    corp_locations = report.resolve_corp_asset_locations(cur, corp_ids)
    cur.execute("SELECT DISTINCT location_id FROM character_blueprints")
    build_locations = {row[0] for row in cur.fetchall()}
    if corp_ids:
        placeholders = ",".join("?" * len(corp_ids))
        cur.execute(f"SELECT DISTINCT location_id FROM corporation_blueprints "
                    f"WHERE corporation_id IN ({placeholders})", list(corp_ids))
        for (office_item_id,) in cur.fetchall():
            resolved = corp_locations.get(office_item_id)
            if resolved and resolved[0]:
                build_locations.add(resolved[0])
    conn.close()

    rows = []
    for location_id in sorted(set(configured) | build_locations):
        if location_id is None:
            continue
        entry = configured.get(location_id)
        rows.append({
            "location_id": location_id,
            "name": market_universe.get_station_name(location_id) or f"Location {location_id}",
            "base_rate_pct": _clean_settings_number((entry["base_rate"] if entry else db.DEFAULT_REFINING_BASE_RATE) * 100),
            "tax_rate_pct": _clean_settings_number((entry["tax_rate"] if entry else 0.0) * 100),
            "implant_bonus_pct": _clean_settings_number((entry["implant_bonus"] if entry else 0.0) * 100),
            "configured": entry is not None,
        })
    rows.sort(key=lambda r: (not r["configured"], r["name"]))
    return rows


def _market_venue_rows():
    """
    Venues worth configuring a broker fee for: every PLAYER STRUCTURE the
    user actually has orders in, plus anything already configured.

    Structures only, on purpose. An NPC station's broker fee is fully
    determined by Broker Relations and standings -- there is nothing to
    set, and offering a box would invite someone to override a number the
    game already tells us exactly (the maintainer, 2026-10-21). The ones EVE has
    charged a fee at are only named, in the last value returned:
    "Dodixie 1.15%, Hek 1.37%".
    """
    configured = {row["location_id"]: row for row in db.list_market_venues()}

    conn = db.get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT DISTINCT co.location_id
        FROM character_orders co
        JOIN stations s ON s.location_id = co.location_id
        WHERE s.is_structure = 1
    """)
    order_venues = {row[0] for row in cur.fetchall()}
    conn.close()

    _tax, skill_broker, _source = arbitrage_calculator.get_effective_fee_components()

    charged = db.list_charged_broker_rates()
    rows = []
    for location_id in sorted(set(configured) | order_venues):
        entry = configured.get(location_id)
        name = market_universe.get_station_name(location_id) or f"Structure {location_id}"
        effective = arbitrage_calculator.get_broker_fee_rate_for(
            location_id, skill_broker_rate=skill_broker)

        def percent(rate):
            return "" if rate is None else _clean_settings_number(round(rate * 100, 4))

        rows.append({
            "location_id": location_id,
            "name": name,
            "owner_rate_pct": percent(effective["owner_rate"]),
            "in_name_pct": percent(arbitrage_calculator.broker_rate_in_name(name)),
            "charged_pct": percent(charged.get(location_id)),
            "effective_pct": percent(effective["rate"]),
            "source": effective["source"],
            "configured": entry is not None,
            "note": (entry or {}).get("note") or "",
        })
    rows.sort(key=lambda r: (not r["configured"], r["name"]))
    stations = sorted((undercut_check.short_station_name(market_universe.get_station_name(place)), rate)
                      for place, rate in charged.items() if place < market_universe.STRUCTURE_ID_THRESHOLD)
    return (rows, _clean_settings_number(skill_broker * 100),
            _clean_settings_number(arbitrage_calculator.SCC_BROKER_SURCHARGE * 100),
            ", ".join(f"{name} {rate * 100:.2f}%" for name, rate in stations))


def _settings_values():
    """The form's own fields, read back from where each one is stored."""
    hauler_rates = hauler_config.get_hauler_rates()
    return {
        "hauler_max_cargo_m3": _clean_settings_number(hauler_rates["max_cargo_m3"]),
        "facility_tax_rate_pct": _clean_settings_number(industry_calculator.get_facility_tax_rate() * 100),
        "scc_surcharge_rate_pct": _clean_settings_number(industry_calculator.get_scc_surcharge_rate() * 100),
        "sales_tax_rate_pct": _clean_settings_number(get_default_sales_tax_rate() * 100),
        "broker_fee_rate_pct": _clean_settings_number(get_default_broker_fee_rate() * 100),
        "default_hub": _app.get_default_hub(),
        "undercut_tolerance_pct": _clean_settings_number(db.get_undercut_tolerance_pct()),
        "alert_respect_floor": db.get_alert_respect_floor(),
    }


def _game_data_date():
    """When the recipes were last downloaded, or None: nothing noted it before 2026-12-22."""
    try:
        when = float(db.get_setting("sde_imported_at", "") or 0)
    except ValueError:
        when = 0
    return time.strftime("%d %B %Y", time.localtime(when)).lstrip("0") if when > 0 else None


def _update_looked_at():
    looked = update_check.state()["checked_at"]
    return time.strftime("%b %d, %Y at %H:%M", time.localtime(looked)) if looked else None


def _settings_context(values=None, error=None, saved=False):
    """
    EVERYTHING settings.html needs, in one place.

    WHY THIS EXISTS (2026-12-12). There were two renders of this
    template: the GET, and the re-render that shows a validation error
    with the user's typed values preserved. The second hand-copied a
    SUBSET of the first's context, so every panel added to this page
    worked on the happy path and raised UndefinedError the moment anyone
    typed a bad number -- a 500 on the one screen whose job is to explain
    what went wrong. The log-file panel hit exactly that, and it was the
    third thing this session to break the same way (see the Opportunities
    band loop, and the update banner's context processor).

    `values` is passed by the error path so the form echoes what was
    typed rather than what is stored; the GET lets it default.
    """
    market_venue_rows, skill_broker_pct, scc_surcharge_pct, charged_stations = _market_venue_rows()
    log_path, log_size = _log_path_display()
    return dict(
        values=values if values is not None else _settings_values(),
        error=error if error is not None else request.args.get("error"),
        saved=saved or request.args.get("saved") == "1",
        hub_names=list(TRADE_HUBS.keys()),
        refining_stations=_refining_station_rows(),
        market_venues=market_venue_rows,
        skill_broker_pct=skill_broker_pct,
        charged_stations=charged_stations,
        scc_surcharge_pct=scc_surcharge_pct,
        refining_default_rate_pct=_clean_settings_number(db.DEFAULT_REFINING_BASE_RATE * 100),
        open_in=db.get_setting(app_window.OPEN_IN_KEY, "window"),
        window_unavailable=app_window.unavailable(),
        tell_when_jobs_finish=my_jobs.is_telling(),
        message_seconds=app_window.MESSAGE_SECONDS,
        game_data_date=_game_data_date(),
        blueprint_costs=db.list_blueprint_acquisition_costs(),
        lp_isk_rate=_clean_settings_number(db.get_lp_isk_rate()),
        # The ID typed HERE, not the effective one -- the box has to show
        # what this screen stored, so clearing it is possible. Which
        # source actually wins is reported separately, just below.
        esi_client_id=db.get_setting(auth.CLIENT_ID_SETTING_KEY, ""),
        esi_client_id_source=auth.effective_client_id_source()[1],
        esi_client_id_configured=bool(auth.effective_client_id()),
        esi_contact=db.get_setting(app_identity.CONTACT_SETTING_KEY, ""),
        esi_user_agent=app_identity.user_agent(),
        esi_callback_url=auth.REDIRECT_URI,
        esi_scope_count=len(auth.SCOPES),
        update_check_enabled=update_check.is_enabled(),
        update_looked_at=_update_looked_at(),
        backup_on=backups.is_on(),
        backup_folder=str(backups.folder()),
        backup_error=backups.last_error(),
        backups=backups.kept(),
        backups_kept=(backups.KEEP_DAILY, backups.KEEP_MONTHLY),
        log_path=log_path,
        log_size=log_size,
        log_name=app_log.LOG_FILENAME,
        active_page="settings",
    )


@_app.app.route("/settings", methods=["GET"])
def settings():
    return render_template("settings.html", **_settings_context())


@_app.app.route("/settings", methods=["POST"])
def settings_save():
    """
    Validates every field before writing anything -- a single bad field
    (e.g. a typo'd non-numeric hauler fee) re-renders the whole form with
    an error banner and every value the user typed preserved (including
    the otherwise-valid ones), rather than either silently discarding the
    bad field or partially applying the rest. Same "collect every field's
    error, only write if all pass" pattern as _parse_settings_float above.
    """
    form = request.form
    # Start from what is stored, and take only what this form sent. There
    # are two forms on the page that come here, each with its own button;
    # a field the other one owns is not a field left blank.
    #
    # Until 2026-12-22 it was. Adding panels had split one form into two
    # and left the only Save button in the second, so pressing it always
    # answered "Hauler max cargo must be a number" and five more like it,
    # and nothing on this page could be saved.
    values = _settings_values()
    values.update({name: form[name] for name in values if name in form})
    if "alerts_submitted" in form:
        # An unchecked checkbox posts nothing at all, so the companion
        # hidden field is what says this form asked.
        values["alert_respect_floor"] = "alert_respect_floor" in form

    errors = []
    hauler_max_cargo_m3 = _parse_settings_float(values["hauler_max_cargo_m3"], "Hauler max cargo (m3)", errors, allow_zero=False)
    facility_tax_rate_pct = _parse_settings_float(values["facility_tax_rate_pct"], "Facility tax rate %", errors)
    scc_surcharge_rate_pct = _parse_settings_float(values["scc_surcharge_rate_pct"], "SCC surcharge rate %", errors)
    sales_tax_rate_pct = _parse_settings_float(values["sales_tax_rate_pct"], "Base sales tax rate %", errors)
    broker_fee_rate_pct = _parse_settings_float(values["broker_fee_rate_pct"], "Base broker fee rate %", errors)
    undercut_tolerance_pct = _parse_settings_float(
        values["undercut_tolerance_pct"], "Undercut alert tolerance %", errors)
    if undercut_tolerance_pct is not None and not (0 <= undercut_tolerance_pct <= 50):
        errors.append("Undercut alert tolerance must be between 0 and 50%.")
    default_hub = values["default_hub"]
    if default_hub not in TRADE_HUBS:
        errors.append("Default trade hub must be one of the listed hubs.")

    if errors:
        # Through the shared builder, so this path can never again be
        # missing a variable the GET has -- see _settings_context.
        return render_template(
            "settings.html",
            **_settings_context(values=values, error=" ".join(errors)))

    hauler_config.set_hauler_rates(
        max_cargo_m3=hauler_max_cargo_m3,
    )
    industry_calculator.set_facility_tax_rate(facility_tax_rate_pct / 100)
    industry_calculator.set_scc_surcharge_rate(scc_surcharge_rate_pct / 100)
    set_default_sales_tax_rate(sales_tax_rate_pct / 100)
    set_default_broker_fee_rate(broker_fee_rate_pct / 100)
    _app.set_default_hub(default_hub)
    db.set_undercut_tolerance_pct(undercut_tolerance_pct)
    db.set_alert_respect_floor(values["alert_respect_floor"])

    return redirect(url_for("settings", saved="1"))


def _backup_answer(work, said):
    """Back to that part of Settings, with what it did or why it couldn't."""
    try:
        work()
    except backups.CantBackUp as exc:
        return redirect(url_for("settings", error=str(exc), _anchor="backups"))
    return redirect(url_for("settings", backup=said, _anchor="backups"))


@_app.app.route("/settings/backups", methods=["POST"])
def settings_backups():
    backups.set_on("on" in request.form)
    return _backup_answer(lambda: backups.set_folder(request.form.get("folder")), "saved")


@_app.app.route("/settings/backups/now", methods=["POST"])
def settings_backups_now():
    return _backup_answer(backups.make, "made")


@_app.app.route("/settings/backups/put_back", methods=["POST"])
def settings_backups_put_back():
    """Not in the middle of a data refresh, which would write into it."""
    def work():
        if not _app._CHARACTER_DATA_LOCK.acquire(timeout=60):
            raise backups.CantBackUp("The app is reading your data from EVE just now. Try again in a minute.")
        try:
            backups.put_back(request.form.get("name", ""))
        finally:
            _app._CHARACTER_DATA_LOCK.release()
    return _backup_answer(work, "back")


@_app.app.route("/orders")
def orders():
    # Same auto-refresh report() (the Overview page) has always had --
    # missing here until now. get_order_statuses() below recomputes
    # Best/Undercut fresh on every view, but it only ever compares against
    # whatever price is ALREADY sitting in character_orders -- and nothing
    # on this page's own view path ever pulled a new one. In practice that
    # meant My Orders only ever looked current if you'd recently loaded
    # Overview (which calls this) or clicked its "Refresh Now" button, or
    # happened to catch the 5-minute background watcher's own schedule;
    # visit My Orders directly (bookmarked, or just navigating straight
    # here, which is the obvious way to use a page called "My Orders") and
    # a reprice or fill made in-game could sit unreflected indefinitely --
    # "the status column is stuck" even after reloading the page, since
    # reloading recomputes Best/Undercut against the same stale price
    # every time rather than ever fetching a new one. Same TTL/backoff/
    # lock as everywhere else this is called, so this doesn't add any new
    # ESI load beyond what Overview already pays for -- it's a no-op if
    # something else already refreshed recently.
    _app.refresh_in_background()

    # Which hubs to put beside each order, on top of its own location
    # (the maintainer, 2026-10-05). Resolved HERE rather than inside undercut_check
    # because the fallback needs the app's default hub, and undercut_check
    # can't import app without a cycle. Never set -> the default hub,
    # which is the one he actually trades out of; explicitly emptied ->
    # genuinely none (see db.get_order_compare_hubs).
    compare_hubs = _resolve_order_compare_hubs()
    statuses = get_order_statuses(compare_hubs=compare_hubs)
    # Reuses station_trading's shared hub-cache status -- this is the same
    # cache undercut_check.get_order_book_for_check() reads from for any
    # order sitting in one of the 5 tracked hub regions (the common case).
    # Orders outside those regions fall back to their own short (60s)
    # cache, which this badge doesn't reflect -- an acceptable
    # simplification since the vast majority of active orders sit in a
    # major hub.
    #
    # Industry-job cross-link (INDUSTRY_PLAN.md's "flag a sell order when
    # you have an open industry job producing this") -- a plain local DB
    # query against character_industry_jobs, not an ESI call, so it's
    # cheap enough to run on every page view same as get_order_statuses.
    jobs_by_product_type_id = industry_calculator.get_active_jobs_by_product_type()
    for status in statuses:
        status["station_short"] = undercut_check.short_station_name(status.get("station_name"))
    return render_template(
        "orders.html",
        statuses=statuses,
        # What ESI itself says about the freshness of this data -- its
        # own cache timer, read off the response rather than assumed.
        # Polling faster than this cannot make a reprice appear sooner,
        # and without it "my orders are stale" has no visible cause.
        orders_cache=get_orders_cache_status(),
        hub_cache_status=station_trading.get_hub_cache_status(),
        jobs_by_product_type_id=jobs_by_product_type_id,
        compare_hubs=compare_hubs,
        all_hub_names=list(station_trading.HUB_STATIONS.keys()),
        active_page="orders",
    )


def _unlisted_hub():
    hub = request.args.get("hub")
    return hub if hub in station_trading.HUB_STATIONS else _app.get_default_hub()


@_app.app.route("/orders/unlisted")
def orders_unlisted():
    """What he could put up for sale and hasn't: unlisted.py."""
    _app.refresh_in_background()
    hub = _unlisted_hub()
    return render_template(
        "unlisted.html",
        unlisted=unlisted.find(hub),
        hub=hub,
        hub_names=list(station_trading.HUB_STATIONS.keys()),
        sold_days=unlisted.SOLD_DAYS,
        soon_days=unlisted.SOON_DAYS,
        active_page="orders",
    )


@_app.app.route("/orders/unlisted/summary")
def orders_unlisted_summary():
    """
    How much of it there is, for the button on My Orders. Asked for by that
    page once it is up: working it out takes a quarter of a second, and My
    Orders is the page he opens all day.
    """
    found = unlisted.find(_unlisted_hub())
    return jsonify({"lines": len(found["rows"]), "worth": found["worth"]})


@_app.app.route("/orders/where")
def orders_where():
    """What he has to sell, at every hub he sells at: where_to_sell.py."""
    _app.refresh_in_background()
    return render_template(
        "where_to_sell.html",
        found=where_to_sell.compare(_app.get_default_hub()),
        all_hub_names=list(station_trading.HUB_STATIONS.keys()),
        hub_cache_status=station_trading.get_hub_cache_status(),
        waiting_costs=where_to_sell.WAITING_COSTS,
        active_page="orders",
    )


@_app.app.route("/orders/where/load")
def orders_where_load():
    """What to take to one hub in one trip: where_to_sell.load."""
    hub = request.args.get("hub")
    if hub not in market_universe.HUBS:
        return redirect(url_for("orders_where"))
    try:
        m3 = float(request.args["m3"])
        if 0 < m3 < 1e9:
            where_to_sell.set_cargo_m3(m3)
    except (KeyError, ValueError):
        pass                            # the last one he filled in, then
    if "leave" in request.args:
        where_to_sell.set_not_going_by({int(s) for s in request.args["leave"].split(",") if s.isdigit()})
    skip = {key for key in request.args.get("skip", "").split(",") if key}
    m3 = where_to_sell.cargo_m3() or float(_app.LAST_SCAN_PARAMS["cargo_m3"])
    home = _app.get_default_hub()
    trip = where_to_sell.load(home, hub, m3, where_to_sell.not_going_by(), skip)
    if trip is None:
        return redirect(url_for("orders_where"))
    _app.refresh_in_background()
    conn = db.get_connection()
    ships = [{"id": i, "name": name, "cargo_m3": size} for i, name, size in conn.execute(
        "SELECT id, name, cargo_m3 FROM cargo_profiles ORDER BY name")]
    conn.close()
    return render_template(
        "where_to_sell_load.html",
        trip=trip, hub=hub, home=home, m3=m3, hub_station=market_universe.HUB_STATIONS[hub],
        cargo_profiles=ships,
        ship_cargo_presets=market_universe.resolve_ship_cargo_presets(character_id=db.get_primary_character_id()),
        hub_cache_status=station_trading.get_hub_cache_status(),
        active_page="orders",
    )


@_app.app.route("/orders/where/hubs", methods=["POST"])
def orders_where_hubs():
    """Which hubs that page compares. None ticked is an answer too."""
    where_to_sell.set_hubs(request.form.getlist("hubs"))
    return redirect(url_for("orders_where"))


def _resolve_order_compare_hubs():
    """
    The saved hub selection, narrowed to hubs that still exist, with the
    app's default hub as the never-set fallback.

    Validated against HUB_STATIONS rather than trusted: this is persisted
    user input, and a hub name that no longer resolves would otherwise
    reach _compare_against_hubs and silently contribute a column of
    nothing. Same "saved value falls back to a sane default" pattern the
    liquidity preset, cargo profile and selected character all use.
    """
    saved = db.get_order_compare_hubs()
    if saved is None:
        return [_app.get_default_hub()]
    return [name for name in saved if name in station_trading.HUB_STATIONS]


@_app.app.route("/settings/order_compare_hubs", methods=["POST"])
def settings_order_compare_hubs():
    """
    Saves the My Orders hub-comparison selection. Unticking every box is a
    real choice, not a missing one -- an empty form here stores an empty
    list, which db.get_order_compare_hubs reports back as [] rather than
    None, so the default-hub fallback above doesn't immediately undo it.
    """
    chosen = [name for name in request.form.getlist("compare_hubs")
              if name in station_trading.HUB_STATIONS]
    db.set_order_compare_hubs(chosen)
    return redirect(url_for("orders", **report.order_filter_from_referrer(request.referrer)))


def _get_primary_token():
    """
    Token for the "open in EVE"/waypoint/route remote-command buttons
    below -- these tell the EVE CLIENT to do something (pop a window, set
    autopilot), which only makes sense for the character actually playing
    right now. The maintainer, 2026-08-29: multi-character support keeps trading
    (and the client actions tied to it) on the one primary character, so
    these stay pinned to that character rather than needing a character
    picker of their own. Raises a clear RuntimeError (caught by each
    route's existing except block, same as any other token failure) if no
    primary character is set up yet.
    """
    primary_character_id = db.get_primary_character_id()
    if primary_character_id is None:
        raise RuntimeError("No primary character set up yet -- log in from the Characters page first.")
    return _app.get_token(primary_character_id)


def _esi_remote_ui_error(exc, action="do that"):
    """
    Shared translation from an ESI /ui/... failure into a message that
    actually tells you what to do -- used by every "remote command the
    client" route (open market window, set waypoint), since they all fail
    the same three ways: missing scope, stale token, or character not
    online.
    """
    if isinstance(exc, requests.exceptions.HTTPError):
        status = exc.response.status_code if exc.response is not None else None
        if status == 403:
            return (
                f"Missing permission to {action} -- the saved login doesn't have the "
                "needed scope yet. Delete token.json and restart the app to log in "
                "again and grant it."
            )
        if status == 401:
            return "Not logged in -- restart the app to re-authenticate."
        return f"EVE didn't {action} (are you logged into the client?): HTTP {status}"
    return str(exc)


@_app.app.route("/open_in_game/market/<int:type_id>", methods=["POST"])
def open_in_game_market(type_id):
    """
    Tells ESI to pop open the market details window for this item inside
    the EVE client -- only works if the character behind the saved token
    is currently logged in and online. Used by the "Open in EVE" buttons
    on the scanner and orders pages.
    """
    try:
        token = _get_primary_token()
        open_market_details(type_id, token)
        return jsonify({"ok": True})
    except Exception as exc:
        return jsonify({"ok": False, "message": _esi_remote_ui_error(exc, "open the market window")}), 502


@_app.app.route("/open_in_game/waypoint/<int:location_id>", methods=["POST"])
def open_in_game_waypoint(location_id):
    """
    Sets autopilot to a single station/structure, replacing any existing
    route. Used by the "Set Waypoint" button on My Orders.
    """
    try:
        token = _get_primary_token()
        set_autopilot_waypoint(location_id, token, clear_other_waypoints=True)
        return jsonify({"ok": True})
    except Exception as exc:
        return jsonify({"ok": False, "message": _esi_remote_ui_error(exc, "set the waypoint")}), 502


@_app.app.route("/open_in_game/route/<int:buy_location_id>/<int:sell_location_id>", methods=["POST"])
def open_in_game_route(buy_location_id, sell_location_id):
    """
    Sets a full buy-then-sell autopilot route for one arbitrage result:
    clears the existing route and sets the buy station as the only stop,
    then appends the sell station as a second stop. Used by the "Set
    Route" button on the scanner results.
    """
    try:
        token = _get_primary_token()
        set_autopilot_waypoint(buy_location_id, token, clear_other_waypoints=True)
        if sell_location_id != buy_location_id:
            set_autopilot_waypoint(sell_location_id, token, add_to_beginning=False, clear_other_waypoints=False)
        return jsonify({"ok": True})
    except Exception as exc:
        return jsonify({"ok": False, "message": _esi_remote_ui_error(exc, "set the route")}), 502


def _settings_with_error(message):
    """
    Back to Settings with a message explaining what didn't save.

    The older POST routes here just redirect on bad input, which is
    survivable when the field is a number -- a blank box is its own
    explanation. It is NOT survivable for a blueprint NAME: typing one
    that doesn't resolve would look identical to saving successfully,
    and the cost would silently never be applied to any build.
    """
    return redirect(url_for("settings", error=message))


@_app.app.route("/settings/blueprint_cost", methods=["POST"])
def settings_blueprint_cost():
    """
    Record, change or remove what one COPY of a blueprint costs to
    obtain -- for copies bought rather than invented (the maintainer, 2026-11-26:
    faction BPCs from loyalty-point stores).

    Keyed by blueprint type, because the copies themselves are consumed
    by the jobs that use them; a record tied to an owned instance would
    vanish at exactly the moment the resulting lot still needed costing.

    The blueprint is identified by name so this doesn't require looking
    up type ids by hand. An ambiguous or unknown name is reported rather
    than guessed at -- picking the first of several matches would
    silently attach a price to the wrong blueprint, and nothing
    downstream would ever reveal it.
    """
    action = request.form.get("action", "save")
    if action == "delete":
        try:
            db.delete_blueprint_acquisition_cost(int(request.form.get("blueprint_type_id")))
        except (TypeError, ValueError):
            pass
        return redirect("/settings?saved=1")

    name = (request.form.get("blueprint_name") or "").strip()
    if not name:
        return _settings_with_error("Enter the blueprint's name.")

    conn = db.get_connection()
    try:
        matches = conn.execute(
            "SELECT type_id, name FROM items WHERE name LIKE ? ORDER BY LENGTH(name), name LIMIT 6",
            (f"%{name}%",)).fetchall()
    finally:
        conn.close()
    exact = [m for m in matches if m[1].lower() == name.lower()]
    if exact:
        matches = exact
    if not matches:
        return _settings_with_error(
            f"No item called {name!r} is known yet -- it has to have been synced or "
            f"imported before its copy cost can be recorded.")
    if len(matches) > 1:
        names = ", ".join(m[1] for m in matches)
        return _settings_with_error(
            f"{name!r} matches more than one item ({names}). Use the full name.")

    type_id, resolved = matches[0]
    try:
        db.set_blueprint_acquisition_cost(
            type_id,
            lp_cost=float(request.form.get("lp_cost") or 0),
            isk_cost=float(request.form.get("isk_cost") or 0),
            runs_per_copy=int(request.form.get("runs_per_copy") or 0),
            # Defaulted to 0 because bought copies usually are, and
            # because ME 0 costs MORE than any other value -- so the
            # default errs toward understating profit rather than
            # overstating it.
            material_efficiency=int(request.form.get("material_efficiency") or 0),
            source=(request.form.get("source") or "").strip() or None)
    except (TypeError, ValueError) as exc:
        return _settings_with_error(f"Couldn't save {resolved}: {exc}")
    return redirect("/settings?saved=1")


@_app.app.route("/settings/lp_rate", methods=["POST"])
def settings_lp_rate():
    """
    How many ISK one loyalty point is worth, for cost basis only.

    Stored rather than hardcoded because it is a judgement, not a fact,
    and because lp_cost is kept separate from isk_cost -- so changing
    this re-costs every affected build instead of leaving figures that
    were only right on the day they were typed.
    """
    try:
        rate = float(request.form.get("lp_isk_rate"))
    except (TypeError, ValueError):
        return _settings_with_error("ISK per LP must be a number.")
    if rate < 0:
        return _settings_with_error("ISK per LP can't be negative.")
    db.set_lp_isk_rate(rate)
    return redirect("/settings?saved=1")


def _log_path_display():
    """
    (path as text, size in bytes or None) for the Settings panel.

    Size is None when the file does not exist yet, which is a real state
    on a first run -- the log is created at the next startup, not by
    looking at this page. Any failure resolving it degrades to a readable
    answer rather than a 500: a diagnostics panel that crashes the page
    is a poor sort of diagnostics.
    """
    try:
        path = app_log.log_path()
    except Exception:
        return "(unavailable)", None
    try:
        return str(path), path.stat().st_size
    except OSError:
        return str(path), None


@_app.app.route("/settings/open_in", methods=["POST"])
def settings_open_in():
    """Its own window, or the browser. Read when the app starts: see app_window.why_not."""
    choice = request.form.get("open_in")
    if choice in ("window", "browser"):
        db.set_setting(app_window.OPEN_IN_KEY, choice)
    return redirect("/settings?saved=1")


@_app.app.route("/settings/update_check", methods=["POST"])
def settings_update_check():
    """
    Turn the daily "is there a newer version" check on or off.

    An unchecked checkbox sends no field at all, which is why this reads
    presence rather than a value -- the usual HTML form trap, and the
    reason a missing field here means OFF rather than "leave it alone".

    Or, from its second button, look now. The maintainer, 2026-12-28, had put a release
    out and started the app ten minutes before it was due to look again.
    """
    if request.form.get("now"):
        update_check.check_now(force=True)
        return redirect("/settings?looked=1")
    update_check.set_enabled(bool(request.form.get("update_check_enabled")))
    return redirect("/settings?saved=1")


@_app.app.route("/settings/esi_identity", methods=["POST"])
def settings_esi_identity():
    """
    The EVE application (ESI) ID this app logs in with, and the contact it
    identifies itself by.

    ITS OWN ROUTE rather than fields on the main /settings form: that form
    validates a block of numbers together and re-renders everything on a
    single bad entry, and these two are free text with nothing to
    validate numerically. Same reasoning as settings_lp_rate above.

    NO FORMAT VALIDATION ON THE ID, deliberately. CCP's application IDs
    are opaque strings and the format is not documented anywhere this app
    could rely on, so a regex here would eventually reject a legitimate
    ID and there would be no way around it. A wrong ID fails at the login
    attempt with EVE's own error, which is a better place to find out than
    a guess made here.

    Blank clears, rather than storing an empty string -- see
    auth.set_client_id and db.delete_setting for why those differ.
    """
    auth.set_client_id(request.form.get("esi_client_id", ""))

    contact = (request.form.get("esi_contact") or "").strip()
    if contact:
        db.set_setting(app_identity.CONTACT_SETTING_KEY, contact)
    else:
        db.delete_setting(app_identity.CONTACT_SETTING_KEY)
    # The User-Agent is memoised, so without this the next request would
    # keep sending the old contact until a restart -- which is exactly the
    # "I changed it and nothing happened" puzzle this whole screen is
    # meant to avoid.
    app_identity.invalidate()

    return redirect("/settings?saved=1")


@_app.app.route("/settings/refining_station", methods=["POST"])
def settings_refining_station():
    """
    Saves one station's refining setup, or clears it back to the default.

    Per-station rather than one global number because the maintainer refines at
    whichever station he's building in, and the difference between a
    plain NPC station and a rigged structure is large enough to flip
    whether buying ore beats buying minerals at all. A blank or
    unparseable rate removes the row rather than writing a zero, so
    "forget this one" needs no separate button.
    """
    try:
        location_id = int(request.form.get("location_id", ""))
    except (TypeError, ValueError):
        return redirect(url_for("settings"))

    def _pct(field):
        raw = (request.form.get(field) or "").strip()
        if not raw:
            return None
        try:
            return float(raw.rstrip("%")) / 100.0
        except ValueError:
            return None

    base_rate = _pct("base_rate_pct")
    if base_rate is None or base_rate <= 0:
        db.delete_refining_station(location_id)
        return redirect(url_for("settings"))
    db.set_refining_station(
        location_id, base_rate, _pct("tax_rate_pct") or 0.0, _pct("implant_bonus_pct") or 0.0)
    return redirect(url_for("settings"))


@_app.app.route("/settings/market_venue", methods=["POST"])
def settings_market_venue():
    """
    Saves a structure's posted broker fee, or clears it: back to what EVE
    last charged there, the rate in its name, or the skill-derived default.

    The rate entered is the OWNER'S posted rate -- what the structure
    advertises. The 0.5% SCC surcharge is added when the fee is computed,
    not here, so the number in the box matches the number in the market
    window rather than being a total the user has to work out.
    """
    try:
        location_id = int(request.form.get("location_id", ""))
    except (TypeError, ValueError):
        return redirect(url_for("settings"))

    raw = (request.form.get("broker_fee_pct") or "").strip()
    if not raw:
        db.delete_market_venue(location_id)
        return redirect(url_for("settings", saved="1"))
    errors = []
    rate = _parse_settings_float(raw.rstrip("% ").replace(",", "."), "The owner's rate", errors)
    if errors:
        return _settings_with_error(f"{errors[0]} Type it like 0.3. Nothing was changed.")
    rate /= 100.0
    note = (request.form.get("note") or "").strip() or None
    # The box shows the rate the app found out. Saving that as it is isn't
    # a rate of his own, and storing it would keep it after the owner
    # changes it.
    found_out, _source = arbitrage_calculator.owner_rate_without_typing(location_id)
    if note is None and found_out is not None and abs(rate - found_out) < 1e-9:
        db.delete_market_venue(location_id)
    else:
        db.set_market_venue(location_id, rate, note=note)
    return redirect(url_for("settings", saved="1"))
