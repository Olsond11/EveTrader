"""
app_routes.production_routes -- The /production page and its opportunities/potential-inventions/buildable rendering, warm-cache, and shopping-list routes.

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
import collections
import requests
import db
import report
import blueprints_to_get
import industry_calculator
import esi_client
import market_history
import market_universe
import my_blueprints
import parts_to_make
from flask import jsonify
from flask import redirect
from flask import render_template
from flask import request
from flask import url_for
import station_trading
import restock
import standing_orders
import traceback
import what_to_invent
import what_to_start
import where_to_sell
import app as _app




def _get_job_slots_for_active_characters(character_id=None):
    """
    One get_job_slot_status() dict per active character, each carrying its
    own character_name -- job slots are a genuinely per-character resource
    (the maintainer, 2026-08-29 -- multi-character support; see industry_calculator.
    get_job_slot_status's docstring), so the Production page shows one
    panel per active character rather than a single combined number that
    wouldn't mean anything.

    character_id, if given, restricts this to just that one character
    (the maintainer, 2026-09-02 -- the whole Production page is now scoped to one
    character at a time) -- still returned as a list (0 or 1 entries) so
    the template's existing "{% for js in job_slots %}" loop needs no
    changes either way. Defaults to None (every active character, the
    original all-characters panel).
    """
    characters = db.list_characters(active_only=True)
    if character_id is not None:
        characters = [c for c in characters if c["character_id"] == character_id]
    return [
        {**industry_calculator.get_job_slot_status(c["character_id"]), "character_name": c["name"]}
        for c in characters
    ]

# Production's page-wide character selector (the maintainer, 2026-09-02: "change
# the entire production page to be a character select screen") now just
# reads the app-wide selection (see SELECTED_CHARACTER_SETTING_KEY /
# _selected_character_context near the top of this file) instead of
# keeping its own separate setting -- kept as a thin same-named wrapper
# so the four call sites below didn't all need touching when this was
# unified with Arbitrage's version, 2026-09-03.
def _production_character_context():
    return _app._selected_character_context()


def _corp_sync_health_context(character_id):
    """
    Corp sync state for the Production page, or [] when there's nothing
    worth saying.

    Returns only corps that are FAILING or already excluded -- a healthy
    corp needs no banner, and a banner that's always on is one nobody
    reads. The page uses this to explain an exclusion: dropping a corp
    hangar silently would just trade one confusion ("it says I own material
    I can't find") for another ("it stopped counting material I definitely
    have"). See report.describe_corp_sync_health.
    """
    if not db.is_corp_assets_enabled():
        return []
    try:
        return [h for h in report.describe_corp_sync_health(character_id)
                if h["failures"] > 0 or not h["counted"]]
    except Exception:
        # A banner is never worth taking the page down for.
        return []


def _sell_fee_context(hub_name=None):
    """
    The sell-side fee rates every Production view shows alongside its
    margins (the maintainer, 2026-09-27). Bundled into one dict so adding it to the
    four render_template("production.html", ...) calls below is one kwarg
    each rather than four, and so the template reads `sell_fees.rate`
    instead of juggling four loose variables.

    `source` is "skills", "history" or "default" -- surfaced in the UI so
    the page can say where the rates came from rather than presenting a
    number with unstated precision. See
    industry_calculator.get_sell_fee_rate.
    """
    # Priced for listing at the hub he's pricing against, so a configured
    # structure's broker rate is used instead of the NPC-station one.
    rate, sales_tax_rate, broker_fee_rate, source = industry_calculator.get_sell_fee_rate(
        location_id=station_trading.HUB_STATIONS.get(hub_name) if hub_name else None)
    return {
        "rate": rate,
        "tax": sales_tax_rate,
        "broker": broker_fee_rate,
        "source": source,
    }


def _sort_by_band_then(rows, measure):
    """
    Sellability band first, the chosen margin measure second, descending.

    BOTH Production scanners rank this way (Opportunities and Potential
    Inventions), so it is one function rather than two copies -- two
    copies of a ranking rule is how one tab ends up ordering rows
    differently from the other and neither looks wrong on its own.

    The maintainer, 2026-12-11: "I would still select between margin % and margin
    isk, but have for them to be ranked at sell ability and profit." The
    measure still decides the order of everything compared side by side;
    it just does so within a band instead of across all of them, so no
    choice of measure can put something nothing buys above something that
    sells.

    Not reverse=True: the band ascends (0 = sells) while the measure
    descends, so the measure is negated instead.

    profit_per_day is None for a row with no recorded sales to go by, which
    is every row of the lower bands and none of the first. Those are ranked
    by margin %.
    """
    band_rank = standing_orders.SELLABILITY_ORDER
    unknown_band = len(band_rank)
    return sorted(
        rows,
        key=lambda o: (band_rank.get(o["sellability"], unknown_band),
                       -(o[measure] or 0), -o.get("net_margin_pct", 0)),
    )


def _band_counts(opportunities):
    """
    How many rows fall in each sellability band, in display order.

    Returned as a list of (band, count) rather than a dict so the template
    renders the bands in SELLABILITY_ORDER without re-deriving that order
    itself -- two places deciding which band comes first is exactly how
    the page and the ranking would drift apart.

    Bands with no rows are included, with a count of 0. The page needs to
    be able to say "17 that sell, 0 never looked at" -- an absent band and
    an empty one read identically on screen, and only one of them is a
    statement about the data.

    Any band this module doesn't know about is still counted, under its
    own name, after the known ones. The sum of the counts therefore always
    equals the number of rows scanned -- which is the property the
    "nothing hidden" line on the page depends on. Dropping an unexpected
    band would make that line quietly wrong, which is the same class of
    bug as the silent skip this whole change removed.
    """
    counts = {band: 0 for band in standing_orders.SELLABILITY_ORDER}
    for o in opportunities:
        counts[o.get("sellability")] = counts.get(o.get("sellability"), 0) + 1
    unknown_rank = len(standing_orders.SELLABILITY_ORDER)
    return [(band, counts[band])
            for band in sorted(
                counts,
                key=lambda b: (standing_orders.SELLABILITY_ORDER.get(b, unknown_rank), str(b)))]


def _first(rows, limit):
    """(the first `limit` rows, the limit applied): "all", or a number. Anything
    else is an address somebody edited, and gets the default."""
    if limit == "all":
        return rows, limit
    try:
        return rows[:max(1, int(limit))], limit
    except (TypeError, ValueError):
        return _first(rows, _app.OPPORTUNITIES_DEFAULT_LIMIT)


def _opp_sort(asked):
    """The measure to rank Opportunities by: what was asked for, if it is one of them."""
    known = (*_app.OPPORTUNITIES_SORT_FIELDS, *(("payback",) if blueprints_to_get.shown() != blueprints_to_get.MINE else ()))
    return asked if asked in known else "net_margin_pct"


def _ranked_opportunities(hub, opp_sort, opp_limit, character_id, left_out=None):
    """
    (rows, band_counts, opp_limit) -- the Opportunities table exactly as
    the page shows it: scanned, combined, banded, ranked and truncated.

    rows is None when the shared market snapshot is cold (the scan's own
    "I can't answer" signal), in which case band_counts is empty -- "the
    scan never ran" has to be distinguishable from "it ran and found
    nothing", and a row of confident zeros would not do that.

    opp_limit comes back because an unparseable one is replaced with the
    default here, and the caller has to render the value that was actually
    applied rather than the one that was asked for.

    FACTORED OUT so the fetch-history route below produces the same rows
    this render does. That route's whole job is "fill in the history for
    the rows on screen", which is only true if it computes the same set --
    and a second copy of the scan/sort/truncate sequence would be one
    edit away from quietly disagreeing with what the user is looking at.

    With blueprints_to_get.shown(), also or only the ones he doesn't have.
    left_out, a dict, then gets how many of those aren't among the rows, and
    always how many of his own blueprints_to_get.tech() hides ("mine").
    """
    shown, tech, hidden = blueprints_to_get.shown(), blueprints_to_get.tech(), 0
    opportunities = []
    if shown != blueprints_to_get.OTHERS:
        opportunities = industry_calculator.scan_manufacturing_opportunities(
            hub, exclude_abyssal=_app.is_abyssal_excluded(), character_id=character_id)
        if opportunities is None:
            return None, [], opp_limit
        opportunities, hidden = blueprints_to_get.of_that_tech(
            industry_calculator.combine_opportunities_by_blueprint(opportunities), tech)
    if left_out is not None:
        left_out["mine"] = hidden
    if shown != blueprints_to_get.MINE:
        others, not_among_them = blueprints_to_get.rows(hub, character_id, tech)
        if others is None:
            return None, [], opp_limit
        opportunities += others
        if left_out is not None:
            left_out.update(not_among_them)
        for row in opportunities:
            row["payback"] = 1 / row["pays_back"]["days"] if row.get("pays_back") else 0
    opportunities = _sort_by_band_then(opportunities, opp_sort)
    # Counted over the WHOLE scan, before the Show-N truncation, so the
    # page reports what it found rather than what fits on screen.
    band_counts = _band_counts(opportunities)
    opportunities, opp_limit = _first(opportunities, opp_limit)
    if shown != blueprints_to_get.MINE:
        blueprints_to_get.note_today(opportunities, hub, character_id)
    return opportunities, band_counts, opp_limit


def _ranked_potential_inventions(hub, pi_sort, pi_limit, character_id,
                                 install_cost_overrides=None):
    """
    (rows, band_counts, pi_limit) -- the Potential Inventions table as the
    page shows it: scanned, banded, ranked and truncated.

    The Opportunities twin of this is _ranked_opportunities above, and
    both exist for the same reason: the fetch-history route has to produce
    the same rows the render does, or "fill in the history for the rows on
    screen" is a claim about a different set of rows than the user is
    looking at.

    No combine step here -- scan_potential_inventions already returns one
    row per distinct owned BPO type_id, so this tab never needed the
    copy-collapsing pass the Opportunities one does.
    """
    rows = industry_calculator.scan_potential_inventions(
        hub, install_cost_overrides=install_cost_overrides or {}, character_id=character_id)
    if rows is None:
        return None, [], pi_limit

    rows = _sort_by_band_then(rows, pi_sort)
    # Before the Show-N truncation, so the page reports what the scan
    # found rather than what fits on screen.
    band_counts = _band_counts(rows)
    rows, pi_limit = _first(rows, pi_limit)
    return rows, band_counts, pi_limit


def _render_production_opportunities(hub, opp_sort, opp_limit, shopping_list=None,
                                     error=None, compare_hub=None, plan_notice=None):
    """
    Shared render for the Production page's "Opportunities" tab, used by
    both the plain GET (/production?activity=opportunities) and the
    shopping-list POST below -- both need the same opportunities table
    re-rendered underneath their own result (or lack of one).

    compare_hub is purely for keeping the shopping-list form's "Compare
    against" select showing whatever was just submitted (see
    production_shopping_list below) -- None on a plain GET, where there's
    no shopping list yet to have compared anything for.

    Scoped to the page-wide selected character (see
    _production_character_context/_selected_character_context) -- the
    scan itself is restricted to that character's own blueprints, and
    multiple owned copies of the identical blueprint (same type + ME)
    are then collapsed into one row via
    industry_calculator.combine_opportunities_by_blueprint (the maintainer,
    2026-09-02: "I don't need to see all the copies for opportunities,
    just seeing one line with how many runs I can do might be better").
    """
    opp_sort = _opp_sort(opp_sort)

    exclude_abyssal = _app.is_abyssal_excluded()
    characters, selected_character_id, selected_character_name = _production_character_context()
    left_out = {}
    opportunities, opportunity_band_counts, opp_limit = _ranked_opportunities(
        hub, opp_sort, opp_limit, selected_character_id, left_out)
    cache_cold = opportunities is None

    warm_status = _app.OPPORTUNITIES_WARM_JOB.status_only()

    return render_template(
        "production.html",
        active_page="production",
        sell_fees=_sell_fee_context(hub),
        hub_names=list(TRADE_HUBS.keys()),
        selected_hub=hub,
        activity="opportunities",
        job_slots=_get_job_slots_for_active_characters(selected_character_id),
        opportunities=opportunities,
        opportunity_band_counts=opportunity_band_counts,
        blueprints_shown=blueprints_to_get.shown(),
        blueprints_tech=blueprints_to_get.tech(),
        left_out=left_out,
        normal_price_needs=market_history.NORMAL_PRICE_NEEDS,
        bulk_day=market_history.BULK_DAY,
        sellability_order=standing_orders.SELLABILITY_ORDER,
        cache_cold=cache_cold,
        opp_sort=opp_sort,
        opp_limit=opp_limit,
        hub_cache_status=station_trading.get_hub_cache_status(),
        opportunities_warm_status=warm_status,
        shopping_list=shopping_list,
        compare_hub=compare_hub,
        owned_blueprints=[],
        selected_blueprint_item_id=None,
        runs=1,
        attempts=1,
        target_level=10,
        decryptors=industry_calculator.DECRYPTORS,
        selected_decryptor_key=None,
        actual_install_cost=None,
        result=None,
        potential_inventions=None,
        pi_band_counts=[],
        pi_sort="net_margin_pct",
        pi_limit=_app.OPPORTUNITIES_DEFAULT_LIMIT,
        install_cost_overrides={},
        pi_shopping_list=None,
        production_characters=characters,
        selected_production_character_id=selected_character_id,
        selected_production_character_name=selected_character_name,
        buildable_locations=[],
        selected_buildable_location_id=None,
        selected_buildable_location_name=None,
        buildable_results=[],
        buildable_short_count=0,
        buildable_in_use=None,
        exclude_abyssal_blueprints=exclude_abyssal,
        use_decryptors=industry_calculator.decryptors.are_used(),
        include_corp_assets=db.is_corp_assets_enabled(),
        build_location_stock_only=db.is_build_location_stock_only(),
        substitute_buildable=db.is_substitute_buildable_enabled(),
        substitute_min_saving=db.get_substitute_min_saving(),
        subtract_committed=db.is_subtract_committed_enabled(),
        corp_sync_health=_corp_sync_health_context(selected_character_id),
        plan_notice=plan_notice,
        error=error,
    )


def _render_production_potential_inventions(hub, pi_sort, pi_limit, install_cost_overrides=None,
                                              pi_shopping_list=None, compare_hub=None, error=None,
                                              plan_notice=None):
    """
    Shared render for the Production page's "Potential Inventions" tab --
    same "sort/limit over a shared-cache-backed scan" shape as
    _render_production_opportunities above, but reading
    industry_calculator.scan_potential_inventions instead (owned BPOs'
    NOT-yet-invented potential, rather than owned/already-invented
    blueprints' manufacturing margin). See that function's docstring for
    what a row means and when one is left off the list.

    install_cost_overrides is a {blueprint_original_type_id: ISK} dict,
    parsed by the /production route from per-row "install_cost_<type_id>"
    form fields on the results table -- see
    industry_calculator.scan_potential_inventions's own docstring for why
    this needs to be per-row rather than the single value
    _render_production_opportunities' manufacturing detail view uses.

    Doesn't pass exclude_abyssal through to scan_potential_inventions --
    unlike the Opportunities/Manufacture/Invention lists, this one only
    ever scans owned BLUEPRINT ORIGINALS (BPOs), and every Abyssal-
    Deadspace-sourced family the checkbox covers has no blueprint
    original at all (see is_abyssal_blueprint's module comment -- "there
    are no blueprint originals for Triglavian items"), so there's
    structurally nothing here for it to filter. Still reads the setting
    below just to show the checkbox in its correct state on this tab too.

    Scoped to the page-wide selected character (see
    _production_character_context/_selected_character_context) -- rows
    are already deduped by blueprint type_id regardless of how many
    copies are owned (see scan_potential_inventions' own docstring), so
    this tab never needed a separate "combine copies" pass.

    pi_shopping_list/compare_hub mirror _render_production_opportunities'
    shopping_list/compare_hub above -- both None on a plain GET (nothing
    built yet), populated by production_potential_inventions_shopping_list
    below after its own POST. See industry_calculator.
    get_invention_shopping_list's docstring for why this needed its own
    function (and its own "Shop for" input, keyed by source BPO item_id)
    rather than reusing get_shopping_list: there's no owned BPC to shop
    MANUFACTURING materials for yet on this tab, only a BPO you COULD
    invent from -- this shops for the INVENTION job's own materials only.
    """
    if pi_sort not in _app.OPPORTUNITIES_SORT_FIELDS:
        pi_sort = "net_margin_pct"
    install_cost_overrides = install_cost_overrides or {}
    exclude_abyssal = _app.is_abyssal_excluded()
    characters, selected_character_id, selected_character_name = _production_character_context()

    potential_inventions, pi_band_counts, pi_limit = _ranked_potential_inventions(
        hub, pi_sort, pi_limit, selected_character_id, install_cost_overrides)
    cache_cold = potential_inventions is None

    warm_status = _app.OPPORTUNITIES_WARM_JOB.status_only()

    return render_template(
        "production.html",
        active_page="production",
        sell_fees=_sell_fee_context(hub),
        hub_names=list(TRADE_HUBS.keys()),
        selected_hub=hub,
        activity="potential_inventions",
        job_slots=_get_job_slots_for_active_characters(selected_character_id),
        opportunities=None,
        opportunity_band_counts=[],
        cache_cold=cache_cold,
        opp_sort="net_margin_pct",
        opp_limit=_app.OPPORTUNITIES_DEFAULT_LIMIT,
        hub_cache_status=station_trading.get_hub_cache_status(),
        opportunities_warm_status=warm_status,
        shopping_list=None,
        compare_hub=compare_hub,
        owned_blueprints=[],
        selected_blueprint_item_id=None,
        runs=1,
        attempts=1,
        target_level=10,
        decryptors=industry_calculator.DECRYPTORS,
        selected_decryptor_key=None,
        actual_install_cost=None,
        result=None,
        potential_inventions=potential_inventions,
        pi_band_counts=pi_band_counts,
        plan_notice=plan_notice,
        pi_sort=pi_sort,
        pi_limit=pi_limit,
        install_cost_overrides=install_cost_overrides,
        pi_shopping_list=pi_shopping_list,
        production_characters=characters,
        selected_production_character_id=selected_character_id,
        selected_production_character_name=selected_character_name,
        buildable_locations=[],
        selected_buildable_location_id=None,
        selected_buildable_location_name=None,
        buildable_results=[],
        buildable_short_count=0,
        buildable_in_use=None,
        exclude_abyssal_blueprints=exclude_abyssal,
        use_decryptors=industry_calculator.decryptors.are_used(),
        include_corp_assets=db.is_corp_assets_enabled(),
        build_location_stock_only=db.is_build_location_stock_only(),
        substitute_buildable=db.is_substitute_buildable_enabled(),
        substitute_min_saving=db.get_substitute_min_saving(),
        subtract_committed=db.is_subtract_committed_enabled(),
        corp_sync_health=_corp_sync_health_context(selected_character_id),
        error=error,
    )


def _render_production_buildable(selected_location_id, error=None):
    """
    Shared render for the Production page's "Buildable Now" tab (the maintainer,
    2026-09-01: "show what I can manufacture with the items I currently
    own") -- what can this ONE character build, right now, from
    blueprints AND materials that are BOTH sitting at the SAME station,
    without buying anything. Deliberately per-character and per-station
    (the maintainer's explicit choice, over pooling the way price_materials/
    Opportunities already do for cost purposes) -- a blueprint at Jita
    can't consume ore sitting on an alt in Amarr, so a pooled answer
    would suggest builds that aren't actually possible. See
    industry_calculator.get_buildable_now's docstring for the full
    reasoning (including how it now combines multiple owned copies of
    the identical blueprint into one row) and
    industry_calculator._get_character_holdings_at_location for how
    "materials at this station" is resolved (it has to walk
    container/hangar nesting the same way report.py's own location
    breakdown does, just scoped to one character instead of pooling
    every synced character together).

    The character is now the page-wide selection (see
    _production_character_context/_selected_character_context, the maintainer,
    2026-09-02) rather than this tab's own dropdown -- this function used
    to take selected_character_id as a param and render its own Character
    picker; that's gone now that the whole Production page shares one
    selector. selected_location_id still comes from this tab's own
    Station dropdown (buildable_location_id query param, parsed by the
    /production route below) -- the STATION list is only ever built from
    wherever the SELECTED character actually has manufacturing-eligible
    blueprints synced, not the 5-hub TRADE_HUBS list used for market
    pricing elsewhere on this page. There's no reason a manufacturing
    station has to be a major trade hub, and this tab never touches
    market prices at all.
    """
    exclude_abyssal = _app.is_abyssal_excluded()
    characters, selected_character_id, selected_character_name = _production_character_context()

    # Every distinct (location_id, location_name) this character owns a
    # manufacturing-eligible blueprint at -- built from the same call
    # get_buildable_now itself uses, not a fresh query, so the station
    # picker and the actual results can never disagree about what
    # "this character's stations" means.
    locations_by_id = {}
    blueprints_at = collections.Counter()
    if selected_character_id is not None:
        owned = industry_calculator.list_owned_blueprints_for_activity(
            industry_calculator.MANUFACTURING_ACTIVITY_ID, exclude_abyssal=exclude_abyssal,
            character_id=selected_character_id)
        for bp in owned:
            locations_by_id[bp["location_id"]] = bp["location_name"]
            blueprints_at[bp["location_id"]] += 1
    locations = sorted(
        ({"location_id": loc_id, "location_name": name} for loc_id, name in locations_by_id.items()),
        key=lambda loc: loc["location_name"],
    )

    # Same "saved/submitted value falls back to a sane default if it
    # doesn't match a real option" pattern used elsewhere on this page
    # (liquidity preset, cargo profile, Arbitrage's "Skills from") --
    # here the fallback is the station with the most blueprints
    # (2026-12-23). It was the first by name, which opened the tab on a
    # station with one blueprint and nothing to say about it.
    valid_location_ids = {loc["location_id"] for loc in locations}
    if selected_location_id not in valid_location_ids:
        selected_location_id = max(
            locations, key=lambda loc: blueprints_at[loc["location_id"]])["location_id"] if locations else None
    selected_location_name = next(
        (loc["location_name"] for loc in locations if loc["location_id"] == selected_location_id), None)

    # ONLY WHAT'S ACTUALLY BUILDABLE (the maintainer, 2026-10-04: "I only want it to
    # show what I have all of the items for to build right now, without
    # needing additional materials").
    #
    # get_buildable_now still returns every eligible blueprint at the
    # station, max_runs 0 included -- it's the data layer and other
    # callers/tests want the full picture. The filter lives here because
    # it's a decision about what this TAB shows.
    #
    # max_runs >= 1 is exactly the question he asked: max_runs is the
    # minimum across every material on the recipe, so a single material
    # he's short of drives it to 0. A row surviving this filter therefore
    # has ALL of its materials on hand for at least one run, with nothing
    # left to buy.
    #
    # The ones removed are COUNTED rather than just dropped, so the page
    # can say how many blueprints it's holding back. A blueprint silently
    # vanishing from a list you own is how a filter gets mistaken for a
    # sync failure.
    results = []
    short_count = 0
    # Blueprints held back because they're installed in a job -- same
    # "count it, don't just drop it" rule as short_count above.
    in_use_breakdown = {}
    if selected_character_id is not None and selected_location_id is not None:
        every_blueprint = industry_calculator.get_buildable_now(
            selected_character_id, selected_location_id,
            activity_id=industry_calculator.MANUFACTURING_ACTIVITY_ID,
            exclude_abyssal=exclude_abyssal, in_use_breakdown=in_use_breakdown)
        results = [r for r in every_blueprint if r["max_runs"] > 0]
        short_count = len(every_blueprint) - len(results)

    warm_status = _app.OPPORTUNITIES_WARM_JOB.status_only()

    return render_template(
        "production.html",
        active_page="production",
        sell_fees=_sell_fee_context(_app.get_default_hub()),
        hub_names=list(TRADE_HUBS.keys()),
        selected_hub=_app.get_default_hub(),
        activity="buildable",
        job_slots=_get_job_slots_for_active_characters(selected_character_id),
        opportunities=None,
        opportunity_band_counts=[],
        cache_cold=False,
        opp_sort="net_margin_pct",
        opp_limit=_app.OPPORTUNITIES_DEFAULT_LIMIT,
        hub_cache_status=station_trading.get_hub_cache_status(),
        opportunities_warm_status=warm_status,
        shopping_list=None,
        compare_hub=None,
        owned_blueprints=[],
        selected_blueprint_item_id=None,
        runs=1,
        attempts=1,
        target_level=10,
        decryptors=industry_calculator.DECRYPTORS,
        selected_decryptor_key=None,
        actual_install_cost=None,
        result=None,
        potential_inventions=None,
        pi_band_counts=[],
        pi_sort="net_margin_pct",
        pi_limit=_app.OPPORTUNITIES_DEFAULT_LIMIT,
        install_cost_overrides={},
        pi_shopping_list=None,
        production_characters=characters,
        selected_production_character_id=selected_character_id,
        selected_production_character_name=selected_character_name,
        buildable_locations=locations,
        selected_buildable_location_id=selected_location_id,
        selected_buildable_location_name=selected_location_name,
        buildable_results=results,
        buildable_short_count=short_count,
        buildable_in_use=in_use_breakdown or None,
        exclude_abyssal_blueprints=exclude_abyssal,
        use_decryptors=industry_calculator.decryptors.are_used(),
        include_corp_assets=db.is_corp_assets_enabled(),
        build_location_stock_only=db.is_build_location_stock_only(),
        substitute_buildable=db.is_substitute_buildable_enabled(),
        substitute_min_saving=db.get_substitute_min_saving(),
        subtract_committed=db.is_subtract_committed_enabled(),
        corp_sync_health=_corp_sync_health_context(selected_character_id),
        error=error,
    )


def _render_production_blueprints(hub, view):
    """ "My blueprints": see my_blueprints.py. What is in a job is as old as the last refresh, as on Jobs."""
    _app.refresh_in_background()
    characters, selected_character_id, selected_character_name = _production_character_context()
    return render_template(
        "production.html",
        **_production_context_defaults(
            activity="blueprints",
            selected_hub=hub,
            job_slots=_get_job_slots_for_active_characters(selected_character_id),
            my_blueprints=my_blueprints.listing(view, exclude_abyssal=_app.is_abyssal_excluded()),
            blueprint_views=my_blueprints.VIEWS,
            production_characters=characters,
            selected_production_character_id=selected_character_id,
            selected_production_character_name=selected_character_name,
            corp_sync_health=_corp_sync_health_context(selected_character_id)))


def _production_context_defaults(**overrides):
    """
    Every key production.html expects, with the "not this activity"
    value for each, overridable by keyword.

    The three older _render_production_* helpers each hand-copy this
    list, which is why adding a fourth tab meant either a fourth copy
    or this. They are deliberately left alone -- rewiring the page's
    three working paths to prove a point about duplication is a change
    that deserves its own verification, not a free ride on this one --
    but anything added from here has one place to go.
    """
    context = {
        "active_page": "production",
        "sell_fees": _sell_fee_context(_app.get_default_hub()),
        "hub_names": list(TRADE_HUBS.keys()),
        "selected_hub": _app.get_default_hub(),
        "job_slots": None,
        "opportunities": None,
        "opportunity_band_counts": [],
        "cache_cold": False,
        "opp_sort": "net_margin_pct",
        "opp_limit": _app.OPPORTUNITIES_DEFAULT_LIMIT,
        "hub_cache_status": station_trading.get_hub_cache_status(),
        "opportunities_warm_status": _app.OPPORTUNITIES_WARM_JOB.status_only(),
        "shopping_list": None,
        "compare_hub": None,
        "owned_blueprints": [],
        "selected_blueprint_item_id": None,
        "runs": 1,
        "attempts": 1,
        "target_level": 10,
        "decryptors": industry_calculator.DECRYPTORS,
        "selected_decryptor_key": None,
        "actual_install_cost": None,
        "result": None,
        "potential_inventions": None,
        "pi_band_counts": [],
        "pi_sort": "net_margin_pct",
        "pi_limit": _app.OPPORTUNITIES_DEFAULT_LIMIT,
        "install_cost_overrides": {},
        "pi_shopping_list": None,
        "buildable_locations": [],
        "selected_buildable_location_id": None,
        "selected_buildable_location_name": None,
        "buildable_results": None,
        "buildable_short_count": 0,
        "buildable_in_use": None,
        "exclude_abyssal_blueprints": _app.is_abyssal_excluded(),
        "include_corp_assets": db.is_corp_assets_enabled(),
        "build_location_stock_only": db.is_build_location_stock_only(),
        "use_decryptors": industry_calculator.decryptors.are_used(),
        "substitute_buildable": db.is_substitute_buildable_enabled(),
        "substitute_min_saving": db.get_substitute_min_saving(),
        "subtract_committed": db.is_subtract_committed_enabled(),
        "material_buying": None,
        "material_window_days": 30,
        "lp_result": None,
        "lp_corporations": [],
        "selected_lp_corporation_id": None,
        "selected_lp_corporation_name": None,
        "lp_isk_rate": None,
        "lp_ranked_scan": False,
        "error": None,
    }
    context.update(overrides)
    return context


def _other_hubs_context(hub):
    """The option on What to start, and the hubs it then looks at besides this one."""
    on = what_to_start.other_hubs()
    return {"start_other_hubs": on, "other_hubs": where_to_sell.hubs(hub)[1:] if on else []}


def _render_production_start(hub, spend=None, every_slot=False, shopping_list=None, compare_hub=None,
                             error=None, plan_notice=None):
    """
    "What to start": see what_to_start.py. spend is in millions of ISK, as
    he types it, and None is no limit. every_slot also hands out the ones
    his Build Plan is waiting for.
    """
    characters, selected_character_id, selected_character_name = _production_character_context()
    return render_template(
        "production.html",
        **_production_context_defaults(
            activity="start",
            selected_hub=hub,
            sell_fees=_sell_fee_context(hub),
            job_slots=_get_job_slots_for_active_characters(selected_character_id),
            start=what_to_start.choose(
                hub, character_id=selected_character_id,
                exclude_abyssal=_app.is_abyssal_excluded(),
                isk_limit=spend * 1e6 if spend else None, plan_first=not every_slot),
            spend=spend,
            every_slot=every_slot,
            cover_days=restock.get_target_cover_days(),
            collect_hours=what_to_start.COLLECT_HOURS,
            away_hours=what_to_start.AWAY_HOURS,
            **_other_hubs_context(hub),
            shopping_list=shopping_list,
            compare_hub=compare_hub,
            production_characters=characters,
            selected_production_character_id=selected_character_id,
            selected_production_character_name=selected_character_name,
            corp_sync_health=_corp_sync_health_context(selected_character_id),
            plan_notice=plan_notice,
            error=error))


def _render_production_start_invent(hub, spend=None, every_slot=False, shopping_list=None,
                                    compare_hub=None, error=None, plan_notice=None):
    """The science half of What to start: see what_to_invent.py. The same boxes as the other half."""
    characters, selected_character_id, selected_character_name = _production_character_context()
    return render_template(
        "production.html",
        **_production_context_defaults(
            activity="start",
            side="invent",
            selected_hub=hub,
            sell_fees=_sell_fee_context(hub),
            job_slots=_get_job_slots_for_active_characters(selected_character_id),
            start=what_to_invent.choose(
                hub, character_id=selected_character_id,
                isk_limit=spend * 1e6 if spend else None, plan_first=not every_slot),
            spend=spend,
            every_slot=every_slot,
            cover_days=restock.get_target_cover_days(),
            collect_hours=what_to_start.COLLECT_HOURS,
            away_hours=what_to_start.AWAY_HOURS,
            **_other_hubs_context(hub),
            pi_shopping_list=shopping_list,
            compare_hub=compare_hub,
            production_characters=characters,
            selected_production_character_id=selected_character_id,
            selected_production_character_name=selected_character_name,
            corp_sync_health=_corp_sync_health_context(selected_character_id),
            plan_notice=plan_notice,
            error=error))


def _render_production_start_parts(hub, spend=None, every_slot=False, shopping_list=None, compare_hub=None,
                                   error=None, plan_notice=None):
    """The third side of What to start: see parts_to_make.py."""
    characters, selected_character_id, selected_character_name = _production_character_context()
    return render_template(
        "production.html",
        **_production_context_defaults(
            activity="start",
            side="parts",
            selected_hub=hub,
            job_slots=_get_job_slots_for_active_characters(selected_character_id),
            start=parts_to_make.choose(hub, character_id=selected_character_id, plan_first=not every_slot),
            every_slot=every_slot,
            parts_weeks=parts_to_make.weeks(),
            weeks_to_pick=parts_to_make.WEEKS,
            **_other_hubs_context(hub),
            shopping_list=shopping_list,
            compare_hub=compare_hub,
            production_characters=characters,
            selected_production_character_id=selected_character_id,
            selected_production_character_name=selected_character_name,
            corp_sync_health=_corp_sync_health_context(selected_character_id),
            plan_notice=plan_notice,
            error=error))


@_app.app.route("/production/start/parts", methods=["POST"])
def production_start_parts():
    """
    The parts ticked on What to start, put on the Build Plan as made for his own
    builds. part_<item_id> says what a run of that blueprint makes, how many, and
    its name.
    """
    import build_plan

    hub = request.form.get("hub", _app.get_default_hub())
    if hub not in TRADE_HUBS:
        hub = _app.get_default_hub()
    products = []
    for item_id in request.form.getlist("item_id"):
        try:
            product, a_run, name = request.form.get(f"part_{item_id}", "").split(":", 2)
            products.append({"product_type_id": int(product), "name": name, "own_use": True,
                             "quantity": max(1, request.form.get(f"runs_{item_id}", type=int) or 1) * int(a_run)})
        except ValueError:
            continue
    error = None if products else "Tick at least one row to put it on your Build Plan."
    result = build_plan.add_from_build(products, note="Parts for my own builds") if products else None
    return _render_production_start_parts(
        hub, every_slot=request.form.get("every_slot") == "1", error=error,
        plan_notice=_plan_notice(result) if result else None)


@_app.app.route("/production/start/plan", methods=["POST"])
def production_start_plan():
    """
    The inventions ticked on What to start, put on the Build Plan, which then
    keeps track of each from copying to building.

    A row's plan_<source_item_id> says which product, how many of it its own
    number of attempts was meant for, that number, the decryptor if any, and
    the name. With another number of attempts typed in, it is as many more or
    fewer of the product. sell_hub_<source_item_id> is the hub it is for, when
    that is another than the one at the top.
    """
    import build_plan

    hub = request.form.get("hub", _app.get_default_hub())
    if hub not in TRADE_HUBS:
        hub = _app.get_default_hub()
    products = []
    for item_id in request.form.getlist("source_item_id"):
        try:
            product, units, suggested, decryptor, name = request.form.get(f"plan_{item_id}", "").split(":", 4)
            attempts = request.form.get(f"runs_{item_id}", type=int) or int(suggested)
            products.append({"product_type_id": int(product), "name": name,
                             "decryptor": decryptor if decryptor in industry_calculator.DECRYPTORS else None,
                             "sell_hub": _hub_in_form(f"sell_hub_{item_id}"),
                             "quantity": max(1, round(int(units) * attempts / int(suggested)))})
        except (ValueError, ZeroDivisionError):
            continue
    error = None if products else "Tick at least one row to put it on your Build Plan."
    result = build_plan.add_from_build(products, note="To invent, from What to start") if products else None
    return _render_production_start_invent(
        hub, _spend(request.form), request.form.get("every_slot") == "1", error=error,
        plan_notice=_plan_notice(result) if result else None)


def _render_with_shopping_list(hub, opp_sort, opp_limit, **kw):
    """The tab a shopping list was made on, with the list on it."""
    if request.form.get("tab") == "start":
        render = _render_production_start_parts if request.form.get("side") == "parts" else _render_production_start
        return render(hub, _spend(request.form), request.form.get("every_slot") == "1", **kw)
    return _render_production_opportunities(hub, opp_sort, opp_limit, **kw)


def _hub_in_form(field):
    """The hub in that field of the form, or None."""
    return request.form.get(field) if request.form.get(field) in TRADE_HUBS else None


def _spend(fields):
    """The "Spend up to" box, in millions. None when it is empty or no amount."""
    amount = fields.get("spend", type=float)
    return amount if amount is not None and 0 < amount < float("inf") else None


@_app.app.route("/production/lp_corporations/refresh", methods=["POST"])
def production_lp_corporations_refresh():
    """
    Re-fetch the list of NPC corporations that run loyalty stores.

    ESI has no endpoint for this at all -- /loyalty/stores/ needs an id
    you must already know -- so the list comes from Fuzzwork and is
    stored. A failure here must leave the stored list alone rather than
    blanking a working picker, which is why sync_corporations raises
    instead of returning an empty list.
    """
    import lp_store

    try:
        lp_store.sync_corporations()
    except Exception:
        # Reported on the page rather than as a 500: the stored list is
        # still usable and the user is mid-task.
        return redirect("/production?activity=lp_store&lp_refresh_failed=1")
    return redirect("/production?activity=lp_store")


@_app.app.route("/production/lp_corporations/add", methods=["POST"])
def production_lp_corporations_add():
    """
    Add one loyalty store by corporation id, for a store Fuzzwork does
    not list.

    The maintainer, 2026-12-16: "Can you add 2026 Nexust FreeNet LP Store to the LP
    tab?" Nexus FreeNet is corporation 1000513, the Winter Nexus event
    store, and it is not in Fuzzwork's list -- which left it unreachable
    from BOTH the picker (a select built from that list) and the --lp
    diagnostic (which matches against it), even though the ranking itself
    only ever needed the id. An hour went into "the change isn't working"
    that was really "the id cannot be selected".

    VALIDATED BY ACTUALLY FETCHING THE STORE, not by the id looking
    plausible. A typo'd id would otherwise sit in the picker forever and
    open an empty table, which reads as a broken feature rather than a
    wrong number. The name comes from ESI's public corporation endpoint;
    if that fails the store is still added, under its id, because the
    name is cosmetic and the offers are not.
    """
    import lp_store

    try:
        corporation_id = int(request.form.get("lp_new_corporation_id") or 0)
    except (TypeError, ValueError):
        corporation_id = 0
    if corporation_id <= 0:
        return redirect("/production?activity=lp_store&lp_add_error=id")

    try:
        offers = esi_client.fetch_loyalty_store_offers(corporation_id)
    except Exception:
        return redirect("/production?activity=lp_store&lp_add_error=fetch")
    if not offers:
        # A real corporation that runs no store. Distinct from a failed
        # fetch: nothing is wrong, there is just nothing to rank.
        return redirect("/production?activity=lp_store&lp_add_error=empty")

    name = None
    try:
        info = _app.fetch_corporation_info(corporation_id)
        name = (info or {}).get("name")
    except Exception:
        pass
    db.add_lp_corporation(corporation_id, name or f"corporation {corporation_id}")
    return redirect(f"/production?activity=lp_store&lp_corporation_id={corporation_id}")


@_app.app.route("/production/lp_corporations/remove", methods=["POST"])
def production_lp_corporations_remove():
    """
    Drop a hand-added store. Scoped to manual rows in db itself, so this
    can never delete part of the fetched list. Winter Nexus ends 7 Jan
    2027 and its store should not need a code change to tidy away.
    """
    try:
        corporation_id = int(request.form.get("lp_corporation_id") or 0)
    except (TypeError, ValueError):
        corporation_id = 0
    if corporation_id > 0:
        db.remove_lp_corporation(corporation_id)
    return redirect("/production?activity=lp_store")


@_app.app.route("/production/lp_runs", methods=["POST"])
def production_lp_runs():
    """
    Record how many runs one loyalty-store offer's blueprint copy grants.

    PER OFFER. A store sells the same blueprint as several offers at
    different LP prices granting different run counts, so one figure per
    blueprint would misprice all but one of them.

    The blueprint type is resolved from the live store rather than taken
    from the form. It is already published, and a type id accepted from
    a posted field is a number nothing has checked -- it would write a
    run count against whatever blueprint that id happened to name.
    """
    import lp_store

    # The HUB has to survive the round trip. Redirecting without it
    # sends the user back to the app's DEFAULT hub, which on this
    # machine is not the one they were looking at -- so saving a run
    # count silently re-priced the whole store somewhere else.
    hub = request.form.get("hub") or _app.get_default_hub()
    if hub not in TRADE_HUBS:
        hub = _app.get_default_hub()

    try:
        corporation_id = int(request.form.get("lp_corporation_id") or 0)
        offer_id = int(request.form.get("offer_id") or 0)
        runs = int(request.form.get("runs") or 0)
        me = int(request.form.get("material_efficiency") or 0)
    except (TypeError, ValueError):
        return redirect(f"/production?activity=lp_store&hub={hub}&lp_runs_error=1")

    try:
        offers = lp_store.describe_blueprint_offers(corporation_id)
        match = next((o for o in offers if o["offer_id"] == offer_id), None)
        if match is None:
            return redirect(f"/production?activity=lp_store&hub={hub}"
                            f"&lp_corporation_id={corporation_id}&lp_runs_error=1")
        db.set_lp_offer_runs(corporation_id, offer_id, match["type_id"], runs, me)
    except Exception:
        return redirect(f"/production?activity=lp_store&hub={hub}"
                        f"&lp_corporation_id={corporation_id}&lp_runs_error=1")

    # Straight back to a ranked view: the whole point of recording the
    # runs is to see the offer ranked, and making the user press the
    # button again would be a step with no decision in it.
    return redirect(f"/production?activity=lp_store&hub={hub}"
                    f"&lp_corporation_id={corporation_id}&rank=1")


def _render_production_lp_store(hub, corporation_id, run_scan):
    """
    "Which loyalty-store offer is actually worth buying?" (the maintainer,
    2026-11-26).

    BUTTON, THEN RENDER. Ranking a store prices every offer -- around
    320 for Federation Navy -- and where the shared hub snapshot is cold
    that is a live ESI call each. Seconds, not milliseconds. Doing that
    on navigation would make the tab feel broken and would fire the
    whole scan again every time the hub dropdown changed, so the page
    loads with a picker and ranks only when asked. Same bargain as the
    Calculate buttons elsewhere on this page.

    Best-effort, like the material-buying tab: a store that fails to
    rank costs its own table and an error line, not the page.
    """
    import lp_store

    corporations = db.list_lp_corporations()
    selected_name = None
    if corporation_id is not None:
        match = next((c for c in corporations
                      if c["corporation_id"] == corporation_id), None)
        # NAMED EVEN WHEN UNLISTED. The ranking works from the id alone,
        # so a store reached by URL ranks fine while the heading said
        # "pick a corporation" -- which reads as "nothing happened" on a
        # page that had in fact done the work. The id is a worse label
        # than a name and a far better one than nothing.
        selected_name = match["name"] if match else f"corporation {corporation_id}"

    result, error = None, None
    if run_scan and corporation_id is not None:
        try:
            result = lp_store.evaluate_offers(corporation_id, hub)
        except Exception as exc:
            error = f"Could not rank that store: {type(exc).__name__}: {exc}"
            traceback.print_exc()

    characters, selected_character_id, selected_character_name = \
        _production_character_context()

    return render_template(
        "production.html",
        **_production_context_defaults(
            activity="lp_store",
            selected_hub=hub,
            job_slots=_get_job_slots_for_active_characters(selected_character_id),
            production_characters=characters,
            selected_production_character_id=selected_character_id,
            selected_production_character_name=selected_character_name,
            corp_sync_health=_corp_sync_health_context(selected_character_id),
            lp_result=result,
            lp_corporations=corporations,
            selected_lp_corporation_id=corporation_id,
            selected_lp_corporation_name=selected_name,
            # Read here rather than in the template so the page and the
            # ranking are judged against the same number even if the
            # setting changed between them.
            lp_isk_rate=db.get_lp_isk_rate(),
            lp_ranked_scan=bool(run_scan and corporation_id is not None),
            error=error,
        ))


def _render_production_material_buying(hub, window_days):
    """
    "Which components would a buy order -- or a blueprint -- save me
    most on?" (the maintainer, 2026-11-03).

    The shopping list already substitutes a material for its
    ingredients, but only for blueprints he OWNS, so it can never raise
    the case he actually hit: paying fourteen times the bid for
    something whose blueprint would repay itself in days. This tab is
    that case.

    Best-effort: this is an addition to a page whose other three tabs
    are the reason it exists, and a scan that fails should cost its own
    table rather than the page.
    """
    import material_buying

    characters, selected_character_id, selected_character_name = \
        _production_character_context()

    data, error = None, None
    # Loading the whole market takes a minute, and this is an ordinary link:
    # clicking it left a blank page for that minute (2026-12-22). The page
    # asks for the market the way Opportunities does, and says so meanwhile.
    hub_caches = station_trading.peek_recent_hub_caches()
    try:
        if hub_caches is not None:
            data = material_buying.buy_order_opportunities(
                hub, window_days=window_days, hub_caches=hub_caches)
            material_buying.build_instead_of_buy(hub, data["results"], window_days=window_days,
                                                 hub_caches=hub_caches)
    except Exception as exc:
        error = f"Could not scan material buying: {type(exc).__name__}: {exc}"
        traceback.print_exc()

    return render_template(
        "production.html",
        **_production_context_defaults(
            activity="material_buying",
            selected_hub=hub,
            job_slots=_get_job_slots_for_active_characters(selected_character_id),
            production_characters=characters,
            selected_production_character_id=selected_character_id,
            selected_production_character_name=selected_character_name,
            corp_sync_health=_corp_sync_health_context(selected_character_id),
            material_buying=data,
            cache_cold=hub_caches is None,
            material_window_days=window_days,
            error=error,
        ))


# Where the menu's Production link goes: the page as it was left, so a look at
# My Orders in the middle of something doesn't lose the tab, the hub or the
# blueprint (2026-12-23). An address, and one that is redirected to rather than
# shown under the short one, so Back and a reload stay on what was on screen.
_LAST_VIEW = {"args": {"activity": "opportunities"}}
# Said once, or work somebody asked for once.
_NOT_REMEMBERED = {"rank", "weeks", "blueprints", "tech", "lp_refresh_failed", "lp_runs_error", "lp_add_error"}


@_app.app.route("/production")
def production():
    """
    Industry cost calculator -- INDUSTRY_PLAN.md phase 3, extended (per
    the maintainer, 2026-08-21) to cover four activities via the `activity` param:

    - manufacturing (default): build-vs-buy for one owned BPO/BPC --
      materials priced cost-basis-first/market-fallback via
      industry_calculator.price_materials, an install cost estimate, and
      the resulting margin vs. the product's sell price.
    - me / te: Material/Time Efficiency research cost for one owned BPO
      (research only works on originals) from its current level up to a
      chosen target level. See industry_calculator.get_research_job.
    - invention: expected-value invention cost for one owned BPC (the
      Tech 1 item you're inventing FROM) over N attempts, using this
      character's real trained skills to adjust the success chance where
      possible, plus an optional decryptor (dropdown of all 8) that
      shifts success chance and the resulting BPC's runs/ME/TE, and adds
      its own purchase cost per attempt. See
      industry_calculator.get_invention_job/DECRYPTORS.

    Reactions are explicitly out of scope (the maintainer: "We don't need to worry
    about reaction as I can't do that right now"). See
    industry_calculator.py's module docstring for what's solid here vs.
    approximate in each case.

    actual_install_cost is an optional manual override for the estimated
    manufacturing install cost -- ESI has no endpoint that exposes a
    structure's real manufacturing tax rate (confirmed while adding this:
    not even /corporations/{id}/structures/, which only works for
    structures your OWN corp owns anyway, returns anything tax-related),
    so there's no way to fetch this for real. If the user knows their
    actual job cost (checked in-game, or via the structure's own service
    panel), typing it in here overrides the estimate entirely for
    build_cost/margin -- see industry_calculator.get_build_vs_buy's
    install_cost_override param. Only wired up for manufacturing so far;
    research/invention job costs don't have an override yet (not asked
    for, can be added the same way later if it comes up).
    """
    # First-time SDE import gate (the maintainer, 2026-08-31 -- PACKAGING_PLAN.md item
    # 4). Every other branch below (manufacturing/me/te/invention, plus
    # _render_production_opportunities/_render_production_potential_inventions)
    # eventually queries sde_blueprint_materials/sde_blueprint_products/
    # sde_activity_skills -- without this check, all of those would just
    # silently render as if nothing were owned/available (a JOIN against an
    # empty table returns zero rows, not an error), with nothing telling a
    # fresh install why. Checking here, before any activity branching,
    # protects every path through this one route. start_sde_import_if_needed()
    # is called defensively here too (not just at startup) so a request that
    # somehow arrives before the startup call ran (or after a prior run
    # errored out) still gets the import started rather than showing a
    # progress screen for an import that was never actually kicked off.
    if not _app._sde_data_present():
        _app.start_sde_import_if_needed()
        with _app.SDE_IMPORT_LOCK:
            sde_status = dict(_app.SDE_IMPORT_STATUS)
        return render_template("production_importing.html", active_page="production", sde_status=sde_status)

    if not request.args:
        return redirect(url_for("production", **_LAST_VIEW["args"]))
    if "activity" in request.args:
        _LAST_VIEW["args"] = {k: v for k, v in request.args.items() if k not in _NOT_REMEMBERED}

    hub = request.args.get("hub", _app.get_default_hub())
    if hub not in TRADE_HUBS:
        hub = _app.get_default_hub()

    activity = request.args.get("activity", "manufacturing")
    if blueprints_to_get.set_shown(request.args.get("blueprints")):
        _app.start_times_import_if_needed()     # how long those take to make
    blueprints_to_get.set_tech(request.args.get("tech"))
    if activity == "start":
        if request.args.get("weeks", "").isdigit():
            parts_to_make.set_weeks(int(request.args["weeks"]))
        render = {"invent": _render_production_start_invent, "parts": _render_production_start_parts}.get(
            request.args.get("side"), _render_production_start)
        return render(hub, _spend(request.args), request.args.get("every_slot") == "1")
    if activity == "opportunities":
        opp_sort = request.args.get("opp_sort", "net_margin_pct")
        opp_limit = request.args.get("opp_limit", _app.OPPORTUNITIES_DEFAULT_LIMIT)
        return _render_production_opportunities(hub, opp_sort, opp_limit)
    if activity == "potential_inventions":
        pi_sort = request.args.get("pi_sort", "net_margin_pct")
        pi_limit = request.args.get("pi_limit", _app.OPPORTUNITIES_DEFAULT_LIMIT)
        # Per-row "actual install cost" overrides -- named install_cost_<type_id>
        # on the results table (see production.html's potential_inventions
        # form), one possible per row since each row is a different owned
        # BPO's invention job. Field names aren't known ahead of the scan
        # (they're keyed by whatever's actually owned), so these are
        # collected by scanning request.args for the prefix rather than
        # looked up by a fixed list of keys.
        install_cost_overrides = {}
        for key, value in request.args.items():
            if not key.startswith("install_cost_") or not value:
                continue
            try:
                type_id = int(key[len("install_cost_"):])
                override_value = float(value)
            except (TypeError, ValueError):
                continue
            install_cost_overrides[type_id] = override_value
        return _render_production_potential_inventions(hub, pi_sort, pi_limit, install_cost_overrides)
    if activity == "buildable":
        buildable_location_id = request.args.get("buildable_location_id", type=int)
        return _render_production_buildable(buildable_location_id)
    if activity == "blueprints":
        return _render_production_blueprints(hub, request.args.get("show"))
    if activity == "material_buying":
        try:
            window_days = int(request.args.get("material_window_days", 30))
        except (TypeError, ValueError):
            window_days = 30
        return _render_production_material_buying(hub, max(1, min(365, window_days)))
    if activity == "lp_store":
        corporation_id = request.args.get("lp_corporation_id", type=int)
        # The scan runs only on an explicit ask. "rank" is set by the
        # button, so changing the hub or the corporation re-renders the
        # picker without spending seconds of ESI calls on a store the
        # user may not have meant to select.
        run_scan = request.args.get("rank") == "1"
        return _render_production_lp_store(hub, corporation_id, run_scan)
    if activity not in _app.PRODUCTION_ACTIVITIES:
        activity = "manufacturing"
    activity_id = _app.PRODUCTION_ACTIVITIES[activity]

    blueprint_item_id = request.args.get("blueprint_item_id", type=int)
    # One he doesn't have, and the ME he wants to see it at.
    to_get_type = blueprints_to_get.type_of(request.args.get("blueprint_item_id")) if activity == "manufacturing" else None
    if to_get_type is not None:
        blueprint_item_id = blueprints_to_get.item_id(to_get_type)
    to_get_me = request.args.get(f"me_{blueprint_item_id}", type=int)
    if to_get_me is not None:
        to_get_me = min(10, max(0, to_get_me))

    runs = request.args.get("runs", default=1, type=int)
    if runs is None or runs < 1:
        runs = 1

    attempts = request.args.get("attempts", default=1, type=int)
    if attempts is None or attempts < 1:
        attempts = 1

    decryptor_key = request.args.get("decryptor") or None
    if decryptor_key not in industry_calculator.DECRYPTORS:
        decryptor_key = None

    target_level = request.args.get("target_level", default=10, type=int)
    if target_level is None or target_level < 1:
        target_level = 1
    elif target_level > 10:
        target_level = 10

    actual_install_cost = request.args.get("actual_install_cost", type=float)
    if actual_install_cost is not None and actual_install_cost < 0:
        actual_install_cost = None

    exclude_abyssal = _app.is_abyssal_excluded()
    characters, selected_character_id, selected_character_name = _production_character_context()
    owned_blueprints = industry_calculator.list_owned_blueprints_for_activity(
        activity_id, exclude_abyssal=exclude_abyssal, character_id=selected_character_id)

    shown = blueprints_to_get.shown() if activity == "manufacturing" else blueprints_to_get.MINE
    if shown == blueprints_to_get.OTHERS:
        owned_blueprints = []
    other_blueprints = [] if shown == blueprints_to_get.MINE else blueprints_to_get.names()
    tech, hidden = blueprints_to_get.ANY_TECH, 0
    if activity == "manufacturing":
        tech = blueprints_to_get.tech()
        by_type = lambda row: row["type_id"]
        owned_blueprints, of_his = blueprints_to_get.of_that_tech(owned_blueprints, tech, by_type)
        other_blueprints, of_others = blueprints_to_get.of_that_tech(other_blueprints, tech, by_type)
        hidden = of_his + of_others

    result = None
    error = None
    if blueprint_item_id:
        try:
            if to_get_type is not None:
                to_get = blueprints_to_get.candidate(to_get_type, hub, selected_character_id, to_get_me)
                result = blueprints_to_get.worked_out(to_get, runs, hub, actual_install_cost, selected_character_id)
                if result is None:
                    error = "The app doesn't know that blueprint, or nothing can be invented into it."
            elif activity == "manufacturing":
                # for_character_id (2026-10-02): a CORP-owned blueprint has
                # no owning character, so without this its materials and
                # skills would fall back to "pooled across every synced
                # character" -- the exact per-character scoping bug fixed
                # on 2026-09-07, reintroduced through the corp path. It
                # also confines which corp's blueprints can be selected
                # here at all. Ignored for a personally-owned blueprint,
                # which still resolves its own owner.
                result = industry_calculator.get_build_vs_buy(
                    blueprint_item_id, runs, hub, install_cost_override=actual_install_cost,
                    for_character_id=selected_character_id)
                if result is None:
                    error = ("That blueprint couldn't be found. You may not have it any more (Refresh on "
                             "the Overview checks), or it is new to EVE and the app doesn't know what it makes "
                             "yet (Update game data on the Settings page).")
            elif activity in ("me", "te"):
                result = industry_calculator.get_research_job(
                    blueprint_item_id, target_level, activity_id, hub,
                    for_character_id=selected_character_id)
                if result is None:
                    error = ("That blueprint couldn't be found, isn't synced anymore, or isn't a blueprint "
                             "original -- Material/Time Efficiency research only works on BPOs, never BPCs.")
            elif activity == "invention":
                result = industry_calculator.get_invention_job(
                    blueprint_item_id, attempts, hub, decryptor_key=decryptor_key,
                    for_character_id=selected_character_id)
                if result is None:
                    error = ("That blueprint couldn't be found, isn't synced anymore, or has no invention "
                             "recipe -- only blueprints you can invent a Tech 2 item FROM show up here.")
        except Exception as exc:
            error = f"Couldn't compute cost: {exc}"
            # The page gets the message; the log gets where it came from.
            traceback.print_exc()

    return render_template(
        "production.html",
        active_page="production",
        sell_fees=_sell_fee_context(hub),
        hub_names=list(TRADE_HUBS.keys()),
        selected_hub=hub,
        activity=activity,
        job_slots=_get_job_slots_for_active_characters(selected_character_id),
        owned_blueprints=owned_blueprints,
        blueprints_shown=shown,
        blueprints_tech=tech,
        blueprints_hidden=hidden,
        other_blueprints=other_blueprints,
        selected_blueprint_item_id=blueprint_item_id,
        runs=runs,
        attempts=attempts,
        target_level=target_level,
        decryptors=industry_calculator.DECRYPTORS,
        selected_decryptor_key=decryptor_key,
        actual_install_cost=actual_install_cost,
        result=result,
        potential_inventions=None,
        pi_band_counts=[],
        pi_sort="net_margin_pct",
        pi_limit=_app.OPPORTUNITIES_DEFAULT_LIMIT,
        install_cost_overrides={},
        pi_shopping_list=None,
        opportunities=None,
        opportunity_band_counts=[],
        cache_cold=False,
        opp_sort="net_margin_pct",
        opp_limit=_app.OPPORTUNITIES_DEFAULT_LIMIT,
        hub_cache_status=station_trading.get_hub_cache_status(),
        opportunities_warm_status={},
        shopping_list=None,
        compare_hub=None,
        production_characters=characters,
        selected_production_character_id=selected_character_id,
        selected_production_character_name=selected_character_name,
        buildable_locations=[],
        selected_buildable_location_id=None,
        selected_buildable_location_name=None,
        buildable_results=[],
        buildable_short_count=0,
        buildable_in_use=None,
        exclude_abyssal_blueprints=exclude_abyssal,
        use_decryptors=industry_calculator.decryptors.are_used(),
        include_corp_assets=db.is_corp_assets_enabled(),
        build_location_stock_only=db.is_build_location_stock_only(),
        substitute_buildable=db.is_substitute_buildable_enabled(),
        substitute_min_saving=db.get_substitute_min_saving(),
        subtract_committed=db.is_subtract_committed_enabled(),
        corp_sync_health=_corp_sync_health_context(selected_character_id),
        error=error,
    )


@_app.app.route("/production/opportunities/warm_cache", methods=["POST"])
def production_opportunities_warm_cache():
    """
    Kicks off station_trading.get_or_build_full_hub_caches(force_refresh=
    True) in the background -- see start_opportunities_cache_warm's
    comment for why this is a lighter trigger than a full Station Trading
    scan. The Opportunities tab's JS polls production_opportunities_warm_status
    below and reloads the page once this reports "done".
    """
    started = _app.start_opportunities_cache_warm()
    status = _app.OPPORTUNITIES_WARM_JOB.status_only()
    return jsonify({"started": started, "status": status["status"], "message": status["message"]})


@_app.app.route("/production/opportunities/warm_status")
def production_opportunities_warm_status():
    status = _app.OPPORTUNITIES_WARM_JOB.status_only()
    return jsonify(status)


def _shopping_list_from_form():
    """
    Build the shopping list the posted form describes, and return
    (shopping_list, error, hub, opp_sort, opp_limit, compare_hub).

    Its own function because TWO routes have to produce the same list
    from the same fields: the one that generates it, and the one that
    records the build on the plan and then has to put the SAME list back
    on the page (the maintainer, 2026-10-25 -- see production_shopping_list_to_plan
    for what used to happen instead). A second copy of this parsing would
    drift, and the two lists would quietly disagree about runs,
    substitution or the hub.
    """
    hub = request.form.get("hub", _app.get_default_hub())
    if hub not in TRADE_HUBS:
        hub = _app.get_default_hub()
    opp_sort = request.form.get("opp_sort", "net_margin_pct")
    opp_limit = request.form.get("opp_limit", _app.OPPORTUNITIES_DEFAULT_LIMIT)
    _characters, selected_character_id, _selected_character_name = _production_character_context()

    # Optional direct hub-vs-hub comparison (see industry_calculator.
    # price_materials_at_hubs) -- "-- none --" posts as an empty string,
    # and picking the same hub the list itself is already priced at would
    # just be comparing a hub against itself, so both collapse to None
    # rather than paying for a second, redundant live-fetch pass.
    compare_hub = request.form.get("compare_hub") or None
    if compare_hub not in TRADE_HUBS or compare_hub == hub:
        compare_hub = None

    item_ids = [int(v) for v in request.form.getlist("item_id") if v.isdigit()]

    # Per-row "Runs" input on the Opportunities table (name="runs_<item_id>")
    # -- how many runs of THAT blueprint to shop materials for, not just 1.
    # Missing/blank/garbage falls back to 1 inside get_shopping_list itself,
    # so this just needs to hand over whatever's actually there.
    runs_by_item_id = {}
    for item_id in item_ids:
        raw = request.form.get(f"runs_{item_id}")
        if raw is not None:
            runs_by_item_id[item_id] = raw

    shopping_list = None
    error = None
    if not item_ids:
        error = "No blueprints were selected -- check at least one row's box before building a shopping list."
    else:
        try:
            # "Build the components instead of buying them" -- the
            # checkbox on the form wins for THIS list, and whatever it
            # says is also saved, so the next list keeps the same
            # behaviour rather than silently reverting.
            substitute = request.form.get("substitute_buildable") == "1"
            db.set_substitute_buildable_enabled(substitute)
            # Same pattern for "don't credit me with stock another build
            # already claimed": the form wins for this list, and the
            # choice sticks for the next one.
            subtract = request.form.get("subtract_committed") == "1"
            db.set_subtract_committed_enabled(subtract)
            shopping_list = industry_calculator.get_shopping_list(
                item_ids, hub, runs_by_item_id=runs_by_item_id, compare_hub=compare_hub,
                character_id=selected_character_id, substitute_buildable=substitute,
                subtract_committed=subtract)
            if shopping_list is None:
                error = ("None of the selected blueprints could be found -- they may have been sold, used, "
                          "or no longer synced since this table was last loaded. Try refreshing the page.")
            for bp in (shopping_list or {}).get("blueprints", ()):
                # For the button under it: what is made for another hub goes
                # on the Build Plan as that.
                bp["sell_hub"] = _hub_in_form(f"sell_hub_{bp['item_id']}")
        except Exception as exc:
            error = f"Couldn't build shopping list: {exc}"

    return shopping_list, error, hub, opp_sort, opp_limit, compare_hub


@_app.app.route("/production/shopping_list", methods=["POST"])
def production_shopping_list():
    """
    Combined material shopping list for whichever opportunities-table rows
    got checked off -- see industry_calculator.get_shopping_list. Re-
    renders the same Opportunities tab (same sort/limit/hub the list was
    built from) with the shopping list attached underneath, rather than a
    separate page, so the two stay visually connected.

    Passes the page-wide selected character through to get_shopping_list
    (the maintainer, 2026-09-07) so "already have it" is scoped to that one
    character instead of pooled across every synced character -- every
    item_id on offer here already comes from that same character's own
    Opportunities table (see _render_production_opportunities), so this
    never disagrees with what was actually shown.
    """
    shopping_list, error, hub, opp_sort, opp_limit, compare_hub = _shopping_list_from_form()
    return _render_with_shopping_list(
        hub, opp_sort, opp_limit, shopping_list=shopping_list, error=error, compare_hub=compare_hub)


@_app.app.route("/production/opportunities/fetch_history", methods=["POST"])
def production_opportunities_fetch_history():
    """
    Fill in the sales history behind the "Not checked" band, for the rows
    currently on screen only, then re-render so they re-band.

    WHY THIS IS A BUTTON AND NOT PART OF THE SCAN. The scan reads stored
    history only (standing_orders.sellability -> daily_volume_detail ->
    peek_history), so it can run over every owned blueprint without
    becoming an ESI burst -- the same discipline the rest of this scanner
    already follows for order books. The cost is that a cold history cache
    bands everything "not checked", and the only honest way out is to go
    and ask. Asking is what spends ESI's error budget, so the user starts
    it deliberately and it stops itself.

    BOUNDED THREE WAYS:
      * only the not-checked rows the page is currently showing, so the
        "Show" setting caps the work the same way it caps the table;
      * MAX_HISTORY_FETCH as a hard ceiling regardless of that;
      * the error budget, re-read after every item. ESI answers HTTP 420
        on EVERY endpoint once an app overruns 100 errors in 60 seconds,
        so a bulk loop that spends the budget doesn't just fail itself, it
        takes the rest of the app down with it for the remainder of the
        window. Stopping at ERROR_BUDGET_FLOOR leaves headroom for
        whatever else is mid-flight.

    Partial completion is a normal outcome, not an error, and the notice
    says exactly how far it got: a run that stopped early has told the
    truth about some rows and left the others honestly unmeasured, which
    is the whole point of keeping those two states apart.
    """
    MAX_HISTORY_FETCH = 200

    hub = request.form.get("hub", _app.get_default_hub())
    if hub not in TRADE_HUBS:
        hub = _app.get_default_hub()
    _characters, selected_character_id, _name = _production_character_context()

    # ONE ROUTE FOR BOTH TABS. Opportunities and Potential Inventions have
    # the same gap for the same reason and the budget arithmetic below is
    # the delicate part, so `tab` selects which ranked set to read rather
    # than there being a second copy of this loop to keep in step.
    tab = request.form.get("tab", "opportunities")
    if tab == "potential_inventions":
        pi_sort = request.form.get("pi_sort", "net_margin_pct")
        if pi_sort not in _app.OPPORTUNITIES_SORT_FIELDS:
            pi_sort = "net_margin_pct"
        pi_limit = request.form.get("pi_limit", _app.OPPORTUNITIES_DEFAULT_LIMIT)
        # install_cost_overrides deliberately not carried through: they
        # change cost figures, never which rows exist or which band they
        # land in, and this route only needs the row set.
        rows, _counts, pi_limit = _ranked_potential_inventions(
            hub, pi_sort, pi_limit, selected_character_id)

        def _again(**kw):
            return _render_production_potential_inventions(hub, pi_sort, pi_limit, **kw)
    else:
        opp_sort = _opp_sort(request.form.get("opp_sort"))
        opp_limit = request.form.get("opp_limit", _app.OPPORTUNITIES_DEFAULT_LIMIT)
        rows, _counts, opp_limit = _ranked_opportunities(
            hub, opp_sort, opp_limit, selected_character_id)

        def _again(**kw):
            return _render_production_opportunities(hub, opp_sort, opp_limit, **kw)

    if rows is None:
        return _again(
            error="Market prices haven't been loaded, so there are no rows to look up sales for yet. "
                  "Load them first, then try again.")

    region_id = market_universe.HUBS.get(hub)
    if region_id is None:
        # Can't happen via the UI (hub is validated against TRADE_HUBS
        # above) but it is the difference between a clear message and a
        # stack trace if a hub is ever added to one map and not the other
        # -- the exact half-added-hub failure market_universe.TRADE_HUB_IDS
        # exists to prevent.
        return _again(
            error=f"No region is recorded for {hub}, so its sales history can't be looked up.")

    # Deduplicated: two blueprints can make the same product, and asking
    # ESI the same question twice would spend budget for nothing.
    wanted = []
    for row in rows:
        if row.get("sellability") != standing_orders.SELLABILITY_UNCHECKED:
            continue
        if row["product_type_id"] not in wanted:
            wanted.append(row["product_type_id"])

    if not wanted:
        return _again(
            plan_notice="Every row on screen already has its sales history.")

    capped_at_ceiling = len(wanted) > MAX_HISTORY_FETCH
    wanted = wanted[:MAX_HISTORY_FETCH]

    fetched = 0
    failed = 0
    stopped_on_budget = False
    for type_id in wanted:
        budget = esi_client.error_budget()
        if budget.get("remain") is not None and budget["remain"] <= esi_client.ERROR_BUDGET_FLOOR:
            stopped_on_budget = True
            break
        try:
            market_history.get_history(region_id, type_id, days=standing_orders.VOLUME_WINDOW_DAYS)
            fetched += 1
        except requests.RequestException:
            # Narrow on purpose: a network or HTTP failure is this loop's
            # expected failure and is counted. Anything else is a bug in
            # the code and must not be swallowed into a cheerful "3 of 40
            # fetched" -- see diagnose_blueprint's --find-hub, where a
            # broad except reported a NameError as a missing hub name and
            # cost an afternoon.
            failed += 1

    parts = []
    if fetched:
        parts.append(f"Fetched sales history for {fetched} "
                     f"{'item' if fetched == 1 else 'items'}.")
    if failed:
        parts.append(f"{failed} could not be fetched (network or ESI error); "
                     "those stay in Not checked.")
    if stopped_on_budget:
        parts.append("Stopped early to stay inside ESI's error budget -- run it again in a minute "
                     "to continue.")
    if capped_at_ceiling:
        parts.append(f"Capped at {MAX_HISTORY_FETCH} items per run.")
    if not parts:
        parts.append("Nothing was fetched.")

    return _again(plan_notice=" ".join(parts))


@_app.app.route("/production/shopping_list/plan", methods=["POST"])
def production_shopping_list_to_plan():
    """
    "Record this build on my plan" -- the button under a generated
    shopping list (the maintainer, 2026-10-25, step 3).

    The committed-material figure can only see the build plan, so a
    build run straight off the Opportunities table contributes nothing
    to it and its materials get credited to the next list all over
    again. This closes that gap with one click, at the moment he has
    decided the list is real -- rather than creating plan lines for
    every exploratory pricing he does.

    Posts product_type_id/quantity pairs straight from the rendered
    list. A product that already has an open line is reported, never
    duplicated -- see build_plan.add_from_build for why topping up
    silently would be worse than doing nothing.

    THE LIST SURVIVES THE CLICK (the maintainer, 2026-10-25). This used to
    re-render the Opportunities tab with no shopping list attached, so
    pressing the button destroyed the very list he was about to paste
    into EVE: the page jumped to the top, the materials were gone, and
    the only trace was a one-line notice. Regenerate it and click again
    and it says "already planned", which is how a working button comes
    to look like a broken one. So the form carries its own selection
    (the same item_id / runs_<id> / toggle fields the list was built
    from) and the list is rebuilt here, through the same helper that
    built it the first time.
    """
    import build_plan

    products = []
    for raw in request.form.getlist("plan_product"):
        # "<product_type_id>:<quantity>:<name>" -- name is only for the
        # confirmation message, so a missing or odd one is harmless.
        parts = raw.split(":", 2)
        if len(parts) < 2 or not parts[0].isdigit():
            continue
        try:
            quantity = int(parts[1])
        except ValueError:
            continue
        products.append({
            "product_type_id": int(parts[0]),
            "quantity": quantity,
            "name": parts[2] if len(parts) > 2 else None,
            "sell_hub": _hub_in_form(f"plan_hub_{parts[0]}"),
            "own_use": request.form.get("side") == "parts",
        })

    # Rebuild the list this came from, so it is still on the page
    # afterwards. A selection that no longer resolves just comes back
    # None and the notice stands on its own -- recording the build has
    # already happened by then and must not be undone by a re-pricing
    # that failed.
    shopping_list, list_error, hub, opp_sort, opp_limit, compare_hub = \
        _shopping_list_from_form()
    if not products:
        return _render_with_shopping_list(
            hub, opp_sort, opp_limit, shopping_list=shopping_list,
            compare_hub=compare_hub,
            error="Nothing to add -- this list doesn't name a product to plan.")

    result = build_plan.add_from_build(products, note="From a shopping list")
    return _render_with_shopping_list(
        hub, opp_sort, opp_limit, shopping_list=shopping_list,
        compare_hub=compare_hub, error=list_error,
        plan_notice=_plan_notice(result))


def _plan_notice(result):
    """What build_plan.add_from_build did, in words."""
    added = ", ".join(
        f"{p['name'] or p['product_type_id']} x{p['quantity']:,}" + (f" for {p['sell_hub']}" if p["sell_hub"] else "")
        for p in result["added"])
    already = ", ".join(
        f"{p['name'] or p['product_type_id']} ({p['remaining']:,} still outstanding)"
        for p in result["already_planned"])

    parts = []
    if added:
        parts.append(f"Added to your build plan: {added}.")
    if already:
        parts.append(
            f"Already planned, so nothing was added for: {already}. "
            "Adding a second line would reserve the same material twice -- "
            "edit the existing line on the Build Plan page if you want more.")
    return " ".join(parts)


@_app.app.route("/production/potential_inventions/recost", methods=["POST"])
def production_potential_inventions_recost():
    """
    Recost ONE Potential Inventions row for a typed install cost, as
    JSON, so the page can update in place instead of reloading.

    The maintainer, 2026-11-25: "I was expecting the total to update when I tabbed
    ... Why does it require a separate load?" It didn't need to; the
    overrides were wired as a plain GET form, which reloaded the page
    and threw away his ticked rows and the shopping list with them.

    WHY THIS CALLS THE WHOLE SCAN rather than recomputing one row
    directly: an install cost does not simply add to a total. It feeds
    the invention AMORTISATION -- divided by the success chance, so it
    carries the cost of failed attempts -- which then composes with the
    T2 manufacturing cost and drives margin and net margin. Reproducing
    that chain here, or worse in JavaScript, would be a second
    implementation of the same money arithmetic, drifting from this one
    the first time either changes and showing wrong ISK silently. This
    app has paid for that mistake more than once.

    So it reuses scan_potential_inventions with a one-entry override
    dict and picks the matching row out. That is exactly what the
    existing "Apply install cost overrides" button already does on the
    server, minus rendering the entire Production page -- so it can only
    be faster than the thing it replaces.

    Every figure is returned PRE-FORMATTED, for the same reason: the
    template's price filter and "{:+.1f}%" would otherwise be reimplemented
    in JavaScript and drift in their own smaller way.
    """
    try:
        type_id = int(request.json.get("type_id"))
    except (TypeError, ValueError, AttributeError):
        return jsonify({"error": "bad type_id"}), 400

    raw = request.json.get("install_cost")
    override = None
    if raw not in (None, ""):
        try:
            override = float(raw)
        except (TypeError, ValueError):
            return jsonify({"error": "install cost must be a number"}), 400
        if override < 0:
            return jsonify({"error": "install cost can't be negative"}), 400

    hub = request.json.get("hub") or _app.get_default_hub()
    if hub not in TRADE_HUBS:
        hub = _app.get_default_hub()
    _characters, selected_character_id, _name = _production_character_context()

    try:
        rows = industry_calculator.scan_potential_inventions(
            hub,
            install_cost_overrides=({type_id: override} if override is not None else {}),
            character_id=selected_character_id)
    except Exception as exc:
        return jsonify({"error": f"couldn't recost: {exc}"}), 500

    # None means the shared hub cache has gone cold since the table was
    # drawn. Reported rather than rendered as zeros -- a row that
    # silently reads 0.00 ISK is worse than one that says it can't say.
    if rows is None:
        return jsonify({"error": "Prices need loading again. Reload the page."}), 503

    row = next((r for r in rows if r["source_blueprint_type_id"] == type_id), None)
    if row is None:
        # It was priceable a moment ago and isn't now (a material lost
        # its price, the product stopped being liquid). Saying so beats
        # leaving the old number on screen looking current.
        return jsonify({"error": "this row can no longer be priced"}), 404

    price = _app._format_price
    return jsonify({
        "invention_cost": price(row["invention_cost"]),
        # The marker's text comes from here too: as a literal in the page's
        # script it would be in the HTML whether or not a row had one.
        "override_tag": " (yours)" if row.get("invention_install_cost_is_override") else "",
        "total_build_cost": price(row["total_build_cost"]),
        "total_revenue": price(row["revenue"]),
        "net_margin": price(row["net_margin"]),
        "net_margin_before_fees": price(row["margin"]),
        "net_margin_pct": f"{row['net_margin_pct']:+.1f}%",
        "net_margin_pct_before_fees": f"{row['margin_pct']:+.1f}%",
        "net_margin_good": row["net_margin"] >= 0,
        "net_margin_pct_good": row["net_margin_pct"] >= 0,
        **({"profit_per_day": price(row["profit_per_day"]),
            "profit_per_day_good": row["profit_per_day"] >= 0}
           if row["profit_per_day"] is not None else {"profit_per_day": "\u2014"}),
    })


@_app.app.route("/production/potential_inventions/plan", methods=["POST"])
def production_potential_inventions_plan():
    """
    The ticked inventions, put on the Build Plan, from where the Jobs page hands
    them out: from the table, or from the shopping list made of it, which then
    stays on the page. The maintainer, 2026-12-26: "Does it make sense to have potential
    inventions have the option to add to jobs?"

    A row's invent_<source_item_id> says which product, how many of it a success
    gives, the chance of one, and the name; runs_ and decryptor_ are as for the
    list. The line is for what that many attempts can be expected to give, a
    success at the least. The plan counts in units: one attempt at 44% gives
    nothing you could build.
    """
    import build_plan

    products = []
    for item_id in request.form.getlist("source_item_id"):
        try:
            product, a_copy_makes, chance, name = request.form.get(f"invent_{item_id}", "").split(":", 3)
            successes = int((request.form.get(f"runs_{item_id}", type=int) or 1) * float(chance))
            decryptor = request.form.get(f"decryptor_{item_id}")
            products.append({"product_type_id": int(product), "name": name,
                             "decryptor": decryptor if decryptor in industry_calculator.DECRYPTORS else None,
                             "sell_hub": _hub_in_form(f"sell_hub_{item_id}"),
                             "quantity": max(1, successes) * int(a_copy_makes)})
        except ValueError:
            continue
    if not products:
        return _invention_list_page(make_list=False, error="Tick at least one row to put it on your Build Plan.")
    result = build_plan.add_from_build(products, note="To invent, from Potential inventions")
    notice = _plan_notice(result)
    added = {p["item_id"] for p in result["added"]}
    have_copies = [line["name"] for line in build_plan.get_plan(with_suggestions=False)
                   if line["id"] in added and not any(s["activity_id"] == build_plan.INVENTION for s in line["steps"])]
    if have_copies:
        notice += (f" You have enough Tech 2 copies for {', '.join(have_copies)} already, so nothing has to be "
                   "invented first.")
    return _invention_list_page(make_list=request.form.get("from_list") == "1", plan_notice=notice)


@_app.app.route("/production/potential_inventions/shopping_list", methods=["POST"])
def production_potential_inventions_shopping_list():
    """
    Combined INVENTION material shopping list for whichever Potential
    Inventions table rows got checked off -- same "combine checked rows
    into one shopping list" pattern as production_shopping_list
    (Opportunities tab) just above, but reading industry_calculator.
    get_invention_shopping_list instead of get_shopping_list, since
    there's no owned BPC to shop MANUFACTURING materials for on this tab
    yet -- see that function's docstring. The maintainer, 2026-09-03: "align the
    potential inventions tab with the opportunities tab. Give the option
    to show how many run[s] and generate a shopping list from that,"
    then, on a first version of this that also pulled in the resulting
    Tech 2 item's manufacturing materials with probability-based
    attempt-count rounding: "I don't need to combine the opportunities.
    This would just show the output for invention, for the amount of
    runs I select" -- so this shops for exactly the invention job's own
    materials, at exactly the attempt count entered per row.

    Re-renders the same Potential Inventions tab (same sort/limit/hub/
    install-cost-overrides the list was built from) with the shopping
    list attached underneath, rather than a separate page -- same reason
    as production_shopping_list.

    Same page-wide-selected-character scoping as production_shopping_list
    above (the maintainer, 2026-09-07) -- every source_item_id on offer here already
    comes from that same character's own Potential Inventions table.
    """
    return _invention_list_page()


def _invention_list_page(make_list=True, plan_notice=None, error=None):
    """The tab the form came from again, with the list of what is ticked unless told not to make one."""
    hub = request.form.get("hub", _app.get_default_hub())
    if hub not in TRADE_HUBS:
        hub = _app.get_default_hub()
    _characters, selected_character_id, _selected_character_name = _production_character_context()
    pi_sort = request.form.get("pi_sort", "net_margin_pct")
    pi_limit = request.form.get("pi_limit", _app.OPPORTUNITIES_DEFAULT_LIMIT)

    # Same opt-in hub-vs-hub comparison as production_shopping_list above.
    compare_hub = request.form.get("compare_hub") or None
    if compare_hub not in TRADE_HUBS or compare_hub == hub:
        compare_hub = None

    # Per-row "actual install cost" overrides, carried through as hidden
    # fields from the table's form (see production.html) so they survive
    # this POST and the re-rendered table underneath still reflects them
    # -- same key-scanning approach the /production route's GET handling
    # of these same fields uses, just reading form data instead of query
    # args since this route is a POST.
    install_cost_overrides = {}
    for key, value in request.form.items():
        if not key.startswith("install_cost_") or not value:
            continue
        try:
            type_id = int(key[len("install_cost_"):])
            override_value = float(value)
        except (TypeError, ValueError):
            continue
        install_cost_overrides[type_id] = override_value

    item_ids = [int(v) for v in request.form.getlist("source_item_id") if v.isdigit()]

    # Per-row "Shop for" input on the Potential Inventions table (name=
    # "runs_<source_item_id>") -- how many fresh invention attempts to
    # shop materials for from that specific BPO. Missing/blank/garbage
    # falls back to 1 inside get_invention_shopping_list itself, so this
    # just needs to hand over whatever's actually there.
    runs_by_item_id = {}
    for item_id in item_ids:
        raw = request.form.get(f"runs_{item_id}")
        if raw is not None:
            runs_by_item_id[item_id] = raw

    # The ones the rows were worked out with: see industry_calculator.decryptors.
    decryptor_by_item_id = {
        item_id: request.form[f"decryptor_{item_id}"] for item_id in item_ids
        if request.form.get(f"decryptor_{item_id}") in industry_calculator.DECRYPTORS}

    pi_shopping_list = None
    if not make_list:
        pass
    elif not item_ids:
        error = "No blueprints were selected -- check at least one row's box before building a shopping list."
    else:
        try:
            pi_shopping_list = industry_calculator.get_invention_shopping_list(
                item_ids, hub, runs_by_item_id=runs_by_item_id, compare_hub=compare_hub,
                character_id=selected_character_id, decryptor_by_item_id=decryptor_by_item_id)
            if pi_shopping_list is None:
                error = ("None of the selected blueprint originals could be found, or have no invention recipe "
                          "imported -- they may have been sold, used, or no longer synced since this table was "
                          "last loaded. Try refreshing the page.")
            for bp in (pi_shopping_list or {}).get("blueprints", ()):
                bp["sell_hub"] = _hub_in_form(f"sell_hub_{bp['item_id']}")
        except Exception as exc:
            error = f"Couldn't build shopping list: {exc}"

    if request.form.get("tab") == "start":
        return _render_production_start_invent(
            hub, _spend(request.form), request.form.get("every_slot") == "1",
            shopping_list=pi_shopping_list, compare_hub=compare_hub, error=error, plan_notice=plan_notice)
    return _render_production_potential_inventions(
        hub, pi_sort, pi_limit, install_cost_overrides,
        pi_shopping_list=pi_shopping_list, compare_hub=compare_hub, error=error, plan_notice=plan_notice)
