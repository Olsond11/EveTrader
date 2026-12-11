"""
industry_calculator.opportunities -- account-wide scanners: "what's
actually worth building right now" across every owned manufacturing
blueprint (scan_manufacturing_opportunities + combine_opportunities_by_blueprint),
"what could I invent from BPOs I already own, and would it be worth it"
(scan_potential_inventions), and the two "shopping list" material-total
helpers used by the Production page's shopping-list buttons. Pulled out
of the original flat industry_calculator.py during the 2026-09 package
split (see PACKAGING_PLAN.md) -- purely a physical move, no behavior
changed.

`import industry_calculator as _ic` below is NOT for reaching sibling
submodules (those are plain `from .other import name`) -- it exists so
calls to the small set of names regression tests monkeypatch directly on
the package (e.g. `ic.price_materials = fake_fn`,
`ic.list_owned_blueprints_for_activity = fake_fn`) still see the patched
value, even though the real function now lives in a different submodule
(pricing.py / blueprints.py / skills.py) than this file. Patching
`industry_calculator.X` only rewrites the `__init__.py` re-export copy of
X, not the defining submodule's own module-global -- callers everywhere
must go through the package namespace for a patch to be observed. Only
the names confirmed via `grep -rn "ic\\.[A-Za-z_]* *=" regression_tests/`
are qualified this way; everything else is an ordinary unqualified call,
since nothing tests it via monkeypatching today.
"""
import time

import db
from db import get_connection
import market_browser
import market_universe

import industry_calculator as _ic
from .constants import (
    MANUFACTURING_ACTIVITY_ID,
    INVENTION_ACTIVITY_ID,
    BASE_INVENTED_ME,
)
from .pricing import (
    estimate_install_cost,
    price_materials_cheapest_hub,
    price_materials_at_hubs,
    _sell_orders_at_hub_station,
)
from .costing import get_invention_amortization, _acting_character_id, cost_build_from_type
from .blueprints import list_owned_bpos_with_invention_potential
from . import blueprints as _blueprints
from . import job_count as _job_count
import report

# ---------------------------------------------------------------------------
# Manufacturing opportunities scanner -- "what's actually worth building
# right now" across every owned manufacturing blueprint at once
# ---------------------------------------------------------------------------

def scan_manufacturing_opportunities(hub_name, exclude_abyssal=False, character_id=None):
    """
    Ranks every owned manufacturing-eligible blueprint (BPO or BPC alike)
    by profitability at 1 run each -- a fair, run-count-independent
    comparison across BPOs (unlimited runs) and BPCs (limited runs);
    runs_available is reported per row so you know which ones are worth
    actually batching. Returns None if the shared market snapshot isn't
    warm (see below) -- never triggers its own ESI fetch.

    Deliberately built around station_trading's shared, already-warm
    5-hub order-book snapshot (station_trading.peek_full_hub_caches())
    instead of live per-item ESI calls -- this is what "linked to the
    market refresh" means in practice, and what makes it safe to scan
    100+ blueprints on demand: looping the single-item Production
    calculator's live-fetch path (market_browser.get_item_order_book)
    across every owned blueprint would mean hundreds of individual ESI
    calls per scan, the exact class of problem that already caused a
    real 429 issue elsewhere in this app (see undercut_check.py's module
    comment) before that feature was fixed the same way this one is
    built from the start: read the shared cache, never build it here.

    IMPORTANT caveat discovered while building this: nothing in the app
    currently keeps that shared cache warm proactively on its own timer
    -- it's only populated when the Station Trading page's own scan last
    ran (5-minute TTL from that point). So this scan is only ever as
    fresh as the last Station Trading scan, not something that
    self-refreshes on a schedule. app.py's /production/opportunities
    route surfaces a "warm the cache now" action for when it's cold --
    see that route's docstring.

    A candidate is skipped (not included at all, not shown as
    unprofitable) only when there is no honest margin to show for it: the
    product has no order-book entry at this hub or no sell order at the
    hub's own station (nothing to compute revenue from), any required
    material can't be priced at all (not held, and no live order in the
    cache), or -- for a blueprint that's itself produced via invention (a
    T2 item, see get_invention_amortization) -- that invention job's own
    cost can't be priced. Silently pricing anything at 0 (a material, or
    the invention cost baked into a T2 blueprint's stock) would show a
    fake margin, worse than omitting the row.

    LOW DEMAND IS NOT A SKIP (the maintainer, 2026-12-11). Every row that CAN be
    costed is returned, and carries sellability -- "sells" / "not checked"
    / "no recorded sales", from standing_orders.sellability, measured on
    traded history rather than on the order book -- plus the daily_volume
    the band came from. The page groups on that band and ranks by margin
    within it, so something nothing buys can't head the table whichever
    margin measure is chosen, and nothing is dropped for being quiet.

    Until that date this function skipped any product the shared cache
    didn't flag "liquid" (market_universe.is_liquid: order count and ISK
    depth). That filter is still read, as thin_order_book on the row, but
    it no longer decides inclusion -- it measures standing orders, not
    sales, so it both hid real candidates and let through the "high margin
    %, never sells" rows that prompted the change. See the comment at the
    call site.

    Because sellability reads only stored history and never fetches, a
    cold history cache bands every row "not checked". The page offers an
    explicit fetch for the rows it is showing (see the
    /production/opportunities/fetch_history route) rather than this scan
    quietly spending ESI's error budget on hundreds of items.

    Each row also carries skill_gate (see check_activity_skills) so the
    page can flag "you can't actually run this" without hiding it from
    the list entirely -- a blueprint can be profitable AND currently
    ungated, both worth knowing.

    exclude_abyssal, if True, drops every Abyssal-Deadspace-sourced
    blueprint before scanning -- see is_abyssal_blueprint's docstring for
    exactly which ones and why this can only be a name match. The maintainer,
    2026-08-28: "add a checkbox under production tab, where I can exclude
    abyssal blueprint copies if I want."

    character_id, if given, restricts the scan to that one character's
    own blueprints (the maintainer, 2026-09-02 -- the whole Production page is now
    scoped to one character at a time). Defaults to None (every synced
    character). See combine_opportunities_by_blueprint for collapsing
    multiple owned copies of the identical blueprint into one row --
    this function itself still returns one row per owned INSTANCE.
    """
    import station_trading  # lazy -- avoids any import-cycle risk, same reasoning as undercut_check.py
    hub_caches = station_trading.peek_full_hub_caches()
    if hub_caches is None:
        return None

    hub_book = hub_caches.get(hub_name, {})
    owned = _ic.list_owned_blueprints_for_activity(
        MANUFACTURING_ACTIVITY_ID, exclude_abyssal=exclude_abyssal, character_id=character_id)

    # Fetched once per scan, not per row -- the rate is the same for every
    # blueprint (it's the selling character's, not the builder's; see
    # _ic.get_sell_fee_rate) and resolving it hits the skills table.
    sell_fee_rate, _sales_tax_rate, _broker_fee_rate, _fee_source = _ic.get_sell_fee_rate()

    # Lazy, and for the same reason station_trading above is: standing_orders
    # imports industry_calculator.pricing, so a module-level import here
    # would close a cycle through this package's own __init__.
    import standing_orders as _standing_orders

    # Region the sellability bands are measured in. .get rather than [] to
    # match hub_book above, which already tolerates an unknown hub name by
    # returning an empty book -- an unknown hub should produce no rows, not
    # an exception from a line that runs before the loop. If it ever were
    # None, sellability() reports UNCHECKED rather than raising.
    hub_region_id = market_universe.HUBS.get(hub_name)

    opportunities = []
    for bp in owned:
        product_type_id = bp["product_type_id"]
        if product_type_id is None:
            continue

        product_entry = hub_book.get(product_type_id)
        if not product_entry:
            continue
        # LIQUIDITY IS NO LONGER A GATE HERE (the maintainer, 2026-12-11). This used
        # to be `or not product_entry.get("liquid"): continue`, which
        # dropped the row with no count, no reason, and nothing on screen to
        # say it had happened.
        #
        # Two things were wrong with that. The first is the silent part: the
        # one table whose job is "what's worth building" was hiding
        # candidates on a basis the user could not see. The second is that
        # the signal does not measure what it was being used to decide.
        # market_universe.is_liquid counts ORDERS and sums ISK depth -- it
        # reads the order book, which is what people are ASKING for, not
        # what anyone has BOUGHT. An item can carry a dozen standing orders
        # and trade nothing for a month, and it passes. Which is exactly
        # The maintainer's complaint -- "There are high margin % items that rarely
        # sell" -- they rarely sell AND they clear this check, because this
        # check was never about selling.
        #
        # So it stays as information rather than as a verdict: a thin book
        # is worth flagging on the row, since a lone stale order is a bad
        # price to trust. The sellability band below, built from traded
        # history, is what decides where the row sits.
        #
        # One asymmetry stays deliberate: no order book AT ALL is still a
        # skip. Without a sell order there is no price to compute revenue
        # from, and a margin is not optional the way a volume figure is --
        # same reasoning as the unpriceable-material and unknown-install-
        # cost skips further down.
        thin_order_book = not product_entry.get("liquid")
        # Same station-only rule as materials (_sell_orders_at_hub_station)
        # applied to the product's own sell price -- "liquid" above is
        # still a region-wide signal (is this even a real, actively-
        # traded item), but the actual number used for revenue has to
        # come from hub_name's own trade-hub station, not any station in
        # its region. The maintainer, 2026-08-30.
        product_sell_orders = _sell_orders_at_hub_station(product_entry.get("sell") or [], hub_name)
        if not product_sell_orders:
            continue
        sell_price = min(o["price"] for o in product_sell_orders)

        requirements = _ic.get_material_requirements(bp["type_id"], 1, bp["material_efficiency"])
        # ACTING CHARACTER for this row -- whose materials and skills this
        # opportunity is judged against.
        #
        # Scope "already have it" to the character who actually owns THIS
        # row's blueprint copy, not pooled across every synced character
        # (the maintainer, 2026-09-07 -- see
        # report._get_reconciled_holdings_by_type's docstring for the
        # Tritanium discrepancy that fixed).
        #
        # 2026-10-03: a CORP-owned row has character_id None by design (see
        # blueprints._blueprint_owner_fields), and passing that straight
        # through silently reintroduced exactly the bug above -- materials
        # pooled across every character AND every corp, understating build
        # cost and pushing those rows to the top of the ranking. It also
        # produced a visible contradiction: check_activity_skills(None, ...)
        # finds no skills at all, so the tab showed a red "Missing skill:
        # Industry (need 1, have 0)" for a character with Industry V, while
        # the Manufacture tab for the same blueprint said OK. costing.py
        # already had the answer for this; it just wasn't applied here.
        acting_character_id = _acting_character_id(bp["character_id"], character_id)
        material_line_items, material_cost = _ic.price_materials(
            requirements, hub_name, hub_caches=hub_caches, character_id=acting_character_id)
        if any(m["market_unavailable"] for m in material_line_items):
            continue

        system_id = _ic._get_blueprint_system_id(bp["location_id"]) or _ic.HUB_SYSTEM_IDS[hub_name]
        install_cost_breakdown = estimate_install_cost(bp["type_id"], 1, system_id)
        # Unlike the single-blueprint detail views (get_build_vs_buy/
        # get_research_job/get_invention_job), this is a RANKED list --
        # there's no per-row flag a user would see before the ranking
        # itself already happened. Collapsing an unknown install cost to
        # 0.0 here doesn't just mislabel one number, it can shove a
        # blueprint whose true cost is unknown (and possibly a real loss)
        # to the top of the list as the best opportunity. Skip it instead,
        # same as the market_unavailable check right above already does
        # for unpriced materials.
        if install_cost_breakdown is None:
            continue
        install_cost = install_cost_breakdown["total"]

        # Same "skip rather than guess" treatment as the material/install
        # cost checks above, applied to invention cost -- see
        # get_build_vs_buy's docstring for why an invented blueprint's
        # build_cost needs this term at all. A ranked list has no per-row
        # caveat the user sees before the ranking already happened, so an
        # invented item whose invention cost can't be priced is left out
        # entirely rather than shown with that whole cost silently
        # treated as zero (which would rank it artificially cheap).
        invention_amortization = get_invention_amortization(
            bp["type_id"], hub_name, system_id, hub_caches=hub_caches, character_id=acting_character_id)
        is_invented = invention_amortization is not None
        if is_invented:
            if invention_amortization["invention_cost_is_unknown"]:
                continue
            if any(m["market_unavailable"] for m in invention_amortization["material_line_items"]):
                continue
        invention_cost = invention_amortization["cost_per_run"] if is_invented else 0.0

        build_cost = material_cost + install_cost + invention_cost
        if build_cost <= 0:
            continue

        # REVENUE IS PER RUN, NOT PER UNIT (2026-10-03 bugfix). build_cost
        # above is the cost of ONE FULL RUN, so revenue has to be one full
        # run's output: a run of ammo/charges/drones makes 100+ units, and
        # comparing one unit's sale price against a whole run's cost reported
        # a ~98% LOSS on blueprints that are in fact strongly profitable.
        # Measured on the maintainer's own data: a 100-unit run costing 50,212 ISK with
        # the product at 1,000 ISK/unit showed -49,317 (-98.2%) here while the
        # Manufacture tab showed +39,287 (+78.2%) for the identical blueprint
        # at the identical run count.
        #
        # Since the figure is a ranked, truncated list, the effect wasn't just
        # a wrong number -- every multi-output blueprint sank to the bottom and
        # never got rendered at all, on the one table whose entire job is
        # "what's worth building". costing.get_build_vs_buy (revenue =
        # sell_price_per_unit * total_units_produced) and
        # scan_potential_inventions both always did this correctly; this scan
        # was the sole outlier.
        units_per_run = bp.get("product_quantity") or 1
        revenue = sell_price * units_per_run

        margin = revenue - build_cost
        margin_pct = margin / build_cost * 100
        # The maintainer, 2026-09-27: the same numbers after sales tax and broker fee.
        # Kept ALONGSIDE the gross figures rather than replacing them -- the
        # sort options, the "Shop for" live rescale and
        # combine_opportunities_by_blueprint all key off margin/margin_pct,
        # and quietly redefining what "Margin" means would be a worse change
        # than adding a column. See _ic.get_sell_fee_rate for why both fee
        # components apply to something you manufactured: you place the sell
        # order yourself, so the broker fee is charged on creation and sales
        # tax on the fill.
        net_margin = _ic.apply_sell_fees(revenue, sell_fee_rate) - build_cost
        net_margin_pct = net_margin / build_cost * 100

        # Does the PRODUCT actually sell, as opposed to being listed? See
        # standing_orders.sellability -- reads stored history only, so this
        # never turns a scan over every owned blueprint into an ESI burst.
        # Measured on the product, not the blueprint: nobody buys the copy
        # here, they buy what it makes.
        sell_detail = _standing_orders.sellability(hub_region_id, product_type_id)

        opportunities.append({
            "item_id": bp["item_id"],
            "blueprint_type_id": bp["type_id"],
            "blueprint_name": bp["blueprint_name"],
            "product_type_id": product_type_id,
            "product_name": bp["product_name"],
            "is_bpo": bp["is_bpo"],
            # None here means "no cap to show" -- covers BOTH a BPO
            # (unlimited by definition) and the rare BPC that ESI itself
            # reports as unlimited-runs (runs == -1, see
            # list_owned_blueprints_for_activity's runs_unlimited note).
            # Passing the raw -1 through used to render literally as
            # "-1" in the Runs left column and as an invalid max="-1" on
            # the Shop-for input (min 1 > max -1), which browsers reject
            # outright -- exactly the bug this fixes.
            "runs_available": None if (bp["is_bpo"] or bp["runs_unlimited"]) else bp["runs"],
            "material_efficiency": bp["material_efficiency"],
            "location_name": bp["location_name"],
            "character_id": bp["character_id"],
            "character_name": bp["character_name"],
            # Corp-owned blueprints (the maintainer, 2026-10-02) have a NULL
            # character_id/character_name, so anything rendering ownership
            # must read owner_name -- see blueprints._blueprint_owner_fields.
            "corporation_id": bp["corporation_id"],
            "corporation_name": bp["corporation_name"],
            "is_corp_owned": bp["is_corp_owned"],
            "owner_name": bp["owner_name"],
            "material_cost": material_cost,
            "install_cost": install_cost,
            "is_invented": is_invented,
            "invention_cost": invention_cost,
            "build_cost": build_cost,
            # sell_price stays PER UNIT -- that's what the "Sell price" column
            # shows and what the live "Shop for" rescale needs. units_per_run
            # and revenue are what the margin figures are actually built from;
            # the template stamps units_per_run on the row so the JS can
            # reproduce the server's arithmetic exactly.
            "sell_price": sell_price,
            "units_per_run": units_per_run,
            "revenue": revenue,
            "margin": margin,
            "margin_pct": margin_pct,
            "net_margin": net_margin,
            "net_margin_pct": net_margin_pct,
            # Sellability. band is what the page groups and ranks on;
            # daily_volume is the figure it came from, shown so "sells" can
            # be told apart from "sells two a week" -- a band is coarse on
            # purpose and would otherwise hide that difference.
            #
            # daily_volume is None for BOTH bottom bands and the two are not
            # interchangeable: volume_checked is what separates "measured,
            # nothing sold" from "never looked". Anything rendering this has
            # to read the band, not test daily_volume for truthiness.
            "sellability": sell_detail["band"],
            "daily_volume": sell_detail["volume"],
            "volume_checked": sell_detail["checked"],
            "volume_days": sell_detail["days"],
            # Order book is thin by market_universe.is_liquid's measure
            # (order count / ISK depth). Until 2026-12-11 this was a silent
            # skip; see the comment where it's computed.
            "thin_order_book": thin_order_book,
            "skill_gate": _ic.check_activity_skills(acting_character_id, bp["type_id"], MANUFACTURING_ACTIVITY_ID),
        })

    return opportunities


def combine_opportunities_by_blueprint(opportunities):
    """
    Collapses scan_manufacturing_opportunities' one-row-per-owned-COPY
    output into one row per owned blueprint TYPE (the maintainer, 2026-09-02: "I
    don't need to see all the copies for opportunities, just seeing one
    line with how many runs I can do might be better").

    Only combines copies that share the exact same (blueprint_type_id,
    material_efficiency) -- the maintainer's explicit choice over blending/
    estimating across different ME levels: a BPO at ME 10% and a BPC at
    ME 8% of the same blueprint price out differently per run (ME feeds
    directly into get_material_requirements), so showing them as one
    blended number would misstate whichever copy actually gets used.
    They stay as two separate rows.

    Within a combined group, per-run economics (material_cost, sell
    price -- and therefore margin/margin_pct) are identical by
    construction, since every row is already priced at exactly 1 run at
    the same ME. install_cost is the one number that CAN differ within a
    group (it depends on the copy's own system, via
    estimate_install_cost's cost-index lookup) -- so the representative
    row kept for every other displayed/shopping-list field is whichever
    copy in the group is cheapest to build (min build_cost), never an
    average: the numbers shown are exactly what you'd pay building from
    that specific copy, not an optimistic blend across copies you might
    not actually use first.

    runs_available is the total across the whole group -- None
    (unlimited) if ANY copy is a BPO or an unlimited-runs BPC, otherwise
    the sum of every copy's own remaining runs (3 BPCs with 2 runs each
    really is 6 queueable runs). location_names/combined_copies are
    added so the page can still show "and N more locations" rather than
    silently hiding where the other copies actually are.
    """
    groups = {}
    order = []
    for o in opportunities:
        key = (o["blueprint_type_id"], o["material_efficiency"])
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(o)

    combined = []
    for key in order:
        group = groups[key]
        best = min(group, key=lambda g: g["build_cost"])
        row = dict(best)

        # A copy locked in a running job is owned but not available, so
        # its runs don't count toward what you can queue (the maintainer,
        # 2026-10-25: "Opportunities appears to be including them as
        # usable when they are currently in a job"). The row still
        # appears -- the opportunity is real, it just isn't startable
        # until the job delivers -- and in_use_copies/in_use_until let
        # the page say so.
        free = [g for g in group if not g.get("in_use")]
        busy = [g for g in group if g.get("in_use")]
        row["in_use_copies"] = len(busy)
        row["in_use_until"] = min(
            (g["in_use_until"] for g in busy if g.get("in_use_until")), default=None)
        # Every copy busy: nothing to queue right now. Reported as 0
        # rather than None, because None here means "unlimited" -- the
        # one value that would turn "you can't build any" into "you can
        # build as many as you like".
        row["all_copies_in_use"] = bool(busy) and not free
        counting = free or group
        if len(group) == 1:
            row["combined_copies"] = 1
            row["location_names"] = [best["location_name"]]
            if not free:
                row["runs_available"] = 0
        else:
            if not free:
                row["runs_available"] = 0
            elif any(g["runs_available"] is None for g in counting):
                row["runs_available"] = None
            else:
                row["runs_available"] = sum(g["runs_available"] for g in counting)
            row["is_bpo"] = any(g["is_bpo"] for g in counting)
            row["combined_copies"] = len(group)
            # Stable order (first-seen), deduplicated -- multiple copies
            # can share a location too (2 BPCs sitting at the same
            # station), which shouldn't show up as "2 locations".
            seen = []
            for g in group:
                if g["location_name"] not in seen:
                    seen.append(g["location_name"])
            row["location_names"] = seen

        # The maintainer, 2026-09-14: pre-render the display string here (rather
        # than the template doing a plain join) so a combined row whose
        # structures are ALL still unresolved doesn't repeat "(no
        # access)" once per structure -- see condense_location_names's
        # own docstring. location_names itself stays the raw list.
        row["location_names_display"] = market_universe.condense_location_names(row["location_names"])

        combined.append(row)

    return combined


# ---------------------------------------------------------------------------
# Potential-inventions scanner -- "what could I invent from BPOs I already
# own, and would it be worth it" -- a DIFFERENT, earlier question than
# scan_manufacturing_opportunities above, which only ranks items already
# owned/invented
# ---------------------------------------------------------------------------

def scan_potential_inventions(hub_name, install_cost_overrides=None, character_id=None):
    """
    For every owned blueprint ORIGINAL with an imported invention recipe
    (list_owned_bpos_with_invention_potential), estimates the full
    cost/profit of: making one copy, running a fresh no-decryptor
    invention attempt from it, and building out every run of the
    resulting Tech 2 BPC -- the "what's worth inventing" counterpart to
    scan_manufacturing_opportunities' "what's worth building." the maintainer,
    2026-08-26: "for anything I have a blueprint original of, [show] a
    list [of] the potential inventions [that] could happen from that
    copy."

    Unlike scan_manufacturing_opportunities (which deliberately prices
    each candidate at exactly 1 run, for a fair BPO-vs-BPC comparison
    regardless of runs remaining), this reports TOTALS for one full
    invented BPC -- there's no owned BPC yet to normalize against here,
    and "invent once, then build out everything that BPC can make" is
    the actual real-world decision this answers. invention_cost is
    get_invention_amortization's cost_per_expected_success (NOT
    cost_per_run) for exactly that reason -- it's already the expected
    total cost of landing one successful BPC (folding in the chance a
    fresh attempt might fail and need to be retried), which composes
    directly with the manufacturing cost of running that BPC's
    final_runs runs, not a per-run figure that would need re-multiplying.

    Same "fresh, no-decryptor" assumption as get_invention_amortization
    throughout -- a decryptor shifts chance/runs/ME/TE and adds its own
    cost, but there's no single "right" decryptor to assume for a job
    that hasn't happened yet, so this sticks to the same base case shown
    by default on the Invention tab. The resulting BPC is assumed to
    manufacture at BASE_INVENTED_ME (2%) accordingly -- see
    get_invention_probability's docstring.

    Reuses the same shared hub order-book snapshot as
    scan_manufacturing_opportunities (station_trading.peek_full_hub_caches)
    for the same reason, just more so -- one candidate here needs to
    price BOTH the invention job's materials AND the resulting Tech 2
    item's manufacturing materials, so a live per-item ESI fetch would be
    even more expensive than the manufacturing-only scan. Returns None if
    that cache isn't warm yet; never triggers its own fetch.

    A candidate is skipped entirely (not shown as unprofitable, same
    "skip rather than guess" policy as scan_manufacturing_opportunities)
    if: its invention success chance/final run count can't be resolved,
    its invention job's own cost can't be priced (no cost index on file,
    or a material with no cost-basis/market price at all), the resulting
    Tech 2 blueprint has no imported manufacturing recipe, any of ITS
    materials can't be priced, its own install cost can't be estimated,
    or its product has no order book / no live sell orders at this hub's
    own station.

    LOW DEMAND IS NOT A SKIP (the maintainer, 2026-12-11), matching
    scan_manufacturing_opportunities: every row that can be costed is
    returned and carries sellability / daily_volume / volume_checked /
    thin_order_book, with the same meanings. Until that date a product
    the shared cache didn't flag "liquid" was dropped silently; that flag
    reads the order book rather than recorded sales, so it screened on a
    different question from the one it appeared to answer.

    One row per DISTINCT owned BPO type_id -- owning the same BPO at two
    locations doesn't need two identical invention estimates (which one
    you'd actually copy/invent from doesn't change the numbers).

    install_cost_overrides, if given, is a {blueprint_original_type_id:
    ISK} dict -- a per-row counterpart to get_build_vs_buy's single
    install_cost_override, needed here because this is a ranked list
    across many DIFFERENT blueprints rather than one detail view (a
    single override value couldn't mean the same thing for two different
    invention jobs). Keyed by the owned BPO's type_id (the same key each
    row is deduped on, and what the page's per-row override input is
    named after) rather than item_id, since which specific copy you'd
    invent from doesn't change the invention job's own install cost
    either. A row with no matching entry falls back to the estimate,
    same as passing None does for a single get_invention_amortization
    call. The maintainer, 2026-08-28: see get_invention_amortization's docstring
    for the full reasoning on why this only covers the invention job's
    install cost, not the resulting BPC's manufacturing install cost.

    character_id, if given, restricts the scan to that one character's
    own owned BPOs (the maintainer, 2026-09-02 -- the whole Production page is now
    scoped to one character at a time). Defaults to None (every synced
    character). Rows are already deduped by type_id regardless (see
    above), so this tab never needed a separate "combine copies" pass --
    scoping to one character just shrinks which BPOs are even candidates.
    """
    import station_trading  # lazy -- same reasoning as scan_manufacturing_opportunities
    hub_caches = station_trading.peek_full_hub_caches()
    if hub_caches is None:
        return None
    hub_book = hub_caches.get(hub_name, {})
    install_cost_overrides = install_cost_overrides or {}

    candidates = list_owned_bpos_with_invention_potential(character_id=character_id)
    # Once per scan -- same rate for every candidate, see the matching
    # comment in scan_manufacturing_opportunities.
    sell_fee_rate, _sales_tax_rate, _broker_fee_rate, _fee_source = _ic.get_sell_fee_rate()
    # Lazy for the same cycle reason as in scan_manufacturing_opportunities.
    import standing_orders as _standing_orders
    hub_region_id = market_universe.HUBS.get(hub_name)
    seen_type_ids = set()
    potential_inventions = []

    for bpo in candidates:
        if bpo["type_id"] in seen_type_ids:
            continue
        seen_type_ids.add(bpo["type_id"])

        # Forward lookup (this owned BPO -> what it invents into), already
        # skill-adjusted -- see get_invention_probability. Distinct from
        # get_invention_amortization's reverse lookup below, which starts
        # from the T2 blueprint instead; both should resolve to the same
        # inventor blueprint for any real invention recipe (1:1 in
        # practice), so using each for what it's best at (probability/
        # runs here, cost pricing there) doesn't risk inconsistency.
        # Same acting-character resolution as the manufacturing scan above --
        # a corp-owned BPO has no owner of its own, and passing None here
        # made get_invention_probability fall back to the un-skill-adjusted
        # SDE base chance, misstating the invention chance and cost for every
        # corp-owned blueprint.
        acting_character_id = _acting_character_id(bpo["character_id"], character_id)
        probability = _ic.get_invention_probability(bpo["type_id"], acting_character_id)
        if probability is None or not probability.get("chance") or not probability.get("final_runs"):
            continue

        t2_blueprint_type_id = probability["product_type_id"]
        final_runs = probability["final_runs"]

        conn = get_connection()
        cur = conn.cursor()
        cur.execute("""
            SELECT sbp.product_type_id, items.name, sbp.quantity
            FROM sde_blueprint_products sbp
            LEFT JOIN items ON items.type_id = sbp.product_type_id
            WHERE sbp.blueprint_type_id = ? AND sbp.activity_id = ?
        """, (t2_blueprint_type_id, MANUFACTURING_ACTIVITY_ID))
        prod_row = cur.fetchone()
        conn.close()
        if prod_row is None:
            # The T2 blueprint invention would produce has no imported
            # manufacturing recipe on file -- nothing to build-cost.
            continue
        product_type_id, product_name, product_qty_per_run = prod_row

        product_entry = hub_book.get(product_type_id)
        if not product_entry:
            continue
        # Liquidity is information, not a gate -- the identical change
        # scan_manufacturing_opportunities got on 2026-12-11, for the
        # identical reason. See the long comment at its own call site: the
        # flag counts standing orders rather than sales, so it was both
        # hiding real candidates and letting through the high-margin,
        # never-sells rows it looked like it was screening out. An absent
        # order book is still a skip, because revenue needs a price.
        #
        # It matters more here, if anything. Invention is a gamble paid for
        # up front, so "will the thing I'm inventing actually sell" is the
        # question the whole tab turns on.
        thin_order_book = not product_entry.get("liquid")
        # Same station-only rule as scan_manufacturing_opportunities --
        # see that function's comment just above its own equivalent check.
        product_sell_orders = _sell_orders_at_hub_station(product_entry.get("sell") or [], hub_name)
        if not product_sell_orders:
            continue
        sell_price = min(o["price"] for o in product_sell_orders)

        system_id = _ic._get_blueprint_system_id(bpo["location_id"]) or _ic.HUB_SYSTEM_IDS[hub_name]

        # character_id=bpo["character_id"] (the maintainer, 2026-09-07): scope
        # "already have it" material availability -- both the invention
        # job's own materials and the resulting T2 item's manufacturing
        # materials -- to the character who actually owns this source BPO,
        # not pooled across every synced character. See
        # report._get_reconciled_holdings_by_type's docstring for the
        # Tritanium discrepancy this fixes.
        invention_amortization = get_invention_amortization(
            t2_blueprint_type_id, hub_name, system_id, hub_caches=hub_caches,
            install_cost_override=install_cost_overrides.get(bpo["type_id"]),
            character_id=acting_character_id)
        if invention_amortization is None or invention_amortization["invention_cost_is_unknown"]:
            continue
        if any(m["market_unavailable"] for m in invention_amortization["material_line_items"]):
            continue
        invention_cost = invention_amortization["cost_per_expected_success"]

        # Shared with the LP store comparison via cost_build_from_type --
        # both are costing a build for a blueprint that isn't owned yet,
        # and keeping one copy of those three steps is what stops the two
        # screens disagreeing about the same numbers.
        build = cost_build_from_type(
            t2_blueprint_type_id, final_runs, BASE_INVENTED_ME, hub_name,
            system_id, hub_caches=hub_caches, character_id=acting_character_id)
        if build is None:
            continue
        material_line_items = build["material_line_items"]
        material_cost = build["material_cost"]
        install_cost_breakdown = build["install_cost_breakdown"]
        install_cost = build["install_cost"]

        total_units_produced = product_qty_per_run * final_runs
        total_revenue = sell_price * total_units_produced
        total_build_cost = invention_cost + material_cost + install_cost
        if total_build_cost <= 0:
            continue

        margin = total_revenue - total_build_cost
        margin_pct = margin / total_build_cost * 100
        # After sales tax + broker fee -- see scan_manufacturing_opportunities'
        # matching comment. Additive; the gross figures keep their meaning.
        net_margin = _ic.apply_sell_fees(total_revenue, sell_fee_rate) - total_build_cost
        net_margin_pct = net_margin / total_build_cost * 100

        # Does the T2 PRODUCT sell? Measured on what the invention
        # eventually makes, not on the source BPO and not on the T2
        # blueprint -- those are means to an end, and the end is what
        # someone has to buy. Stored history only; see
        # standing_orders.sellability.
        sell_detail = _standing_orders.sellability(hub_region_id, product_type_id)

        potential_inventions.append({
            "source_item_id": bpo["item_id"],
            "source_blueprint_type_id": bpo["type_id"],
            "source_blueprint_name": bpo["blueprint_name"],
            "location_name": bpo["location_name"],
            "character_id": bpo["character_id"],
            "character_name": bpo["character_name"],
            "t2_blueprint_type_id": t2_blueprint_type_id,
            "t2_blueprint_name": probability["product_name"],
            "product_type_id": product_type_id,
            "product_name": product_name or f"type_id {product_type_id}",
            "chance": probability["chance"],
            "final_runs": final_runs,
            "final_me": probability["final_me"],
            "final_te": probability["final_te"],
            "invention_cost": invention_cost,
            "invention_install_cost_is_override": invention_amortization["invention_install_cost_is_override"],
            "manufacturing_material_cost": material_cost,
            "manufacturing_install_cost": install_cost,
            "total_units_produced": total_units_produced,
            "sell_price_per_unit": sell_price,
            "total_revenue": total_revenue,
            "total_build_cost": total_build_cost,
            "margin": margin,
            "margin_pct": margin_pct,
            "net_margin": net_margin,
            "net_margin_pct": net_margin_pct,
            # Sellability of the T2 product -- same three fields, same
            # meanings, as scan_manufacturing_opportunities' rows, so the
            # page and the ranking can treat both tabs identically. Read
            # the band, never daily_volume's truthiness: it is None for
            # both bottom bands and volume_checked is what tells them
            # apart.
            "sellability": sell_detail["band"],
            "daily_volume": sell_detail["volume"],
            "volume_checked": sell_detail["checked"],
            "volume_days": sell_detail["days"],
            "thin_order_book": thin_order_book,
            "invention_skill_gate": _ic.check_activity_skills(acting_character_id, bpo["type_id"], INVENTION_ACTIVITY_ID),
            # The T2 blueprint this would invent isn't owned yet -- there's
            # no real per-character skill fact to check for a manufacturing
            # job that hasn't happened, so this is checked against the same
            # character who owns the source BPO (they're the one who'd
            # actually run the invention + build here), same reasoning as
            # invention_skill_gate just above.
            "manufacturing_skill_gate": _ic.check_activity_skills(acting_character_id, t2_blueprint_type_id, MANUFACTURING_ACTIVITY_ID),
        })

    return potential_inventions


def _describe_owned_elsewhere(corp_elsewhere, requirements):
    """
    Turns {type_id: {station_id: qty}} into something a template can render:
    only materials this shopping list actually NEEDS, with station names
    resolved, biggest first.

    Filtered to the requirements on purpose. A corp hangar holds hundreds of
    item types; listing every one of them that happens to sit elsewhere
    would bury the handful that matter for this build.
    """
    needed_type_ids = {r["type_id"]: r["name"] for r in requirements}
    out = []
    for type_id, by_station in corp_elsewhere.items():
        if type_id not in needed_type_ids:
            continue
        locations = [
            {"station": market_universe.get_station_name(station_id) if station_id else "an unresolved location",
             "qty": qty}
            for station_id, qty in sorted(by_station.items(), key=lambda kv: -kv[1])
        ]
        out.append({
            "type_id": type_id,
            "name": needed_type_ids[type_id],
            "total": sum(by_station.values()),
            "locations": locations,
        })
    return sorted(out, key=lambda e: -e["total"])


def _merge_elsewhere(corp_elsewhere, character_excluded):
    """
    One {type_id: {station_id: qty}} map covering BOTH corp stock and
    personal stock that sits at a station other than the build one.

    Merged rather than reported separately because the question it
    answers is the same either way -- "I own this, where is it?" -- and
    splitting it by who technically owns the stack would just make the
    page say the same thing twice.
    """
    merged = {type_id: dict(by_station) for type_id, by_station in corp_elsewhere.items()}
    for type_id, detail in (character_excluded or {}).items():
        for station_id, qty in detail.get("elsewhere", {}).items():
            bucket = merged.setdefault(type_id, {})
            bucket[station_id] = bucket.get(station_id, 0) + qty
    return merged


def _describe_stuck_in_ships(character_excluded, requirements):
    """
    Material that IS at a station you're building from (or anywhere at
    all) but is inside a ship, a container or a fitted slot, plus
    anything sitting in Deliveries or asset safety -- real stock an
    industry job still cannot touch.

    Worth its own line rather than folding into "it's somewhere else",
    because the fix is different: this stuff doesn't need hauling, it
    needs dragging into the hangar.
    """
    needed = {r["type_id"]: r["name"] for r in requirements}
    out = []
    for type_id, detail in (character_excluded or {}).items():
        if type_id not in needed:
            continue
        qty = detail.get("nested", 0) + detail.get("not_in_hangar", 0)
        if qty > 0:
            out.append({"type_id": type_id, "name": needed[type_id], "qty": qty})
    return sorted(out, key=lambda e: -e["qty"])


def _describe_asset_safety(corp_asset_safety, requirements):
    """
    Same shape for stock wrapped in asset safety -- real, owned, and not
    usable until it's delivered and paid for. The maintainer's data had 247 item
    types in wraps being counted as material on hand.
    """
    needed_type_ids = {r["type_id"]: r["name"] for r in requirements}
    return sorted(
        [{"type_id": t, "name": needed_type_ids[t], "qty": q}
         for t, q in corp_asset_safety.items() if t in needed_type_ids],
        key=lambda e: -e["qty"],
    )


def _pooled_bpc_runs(cur, source, source_params, blueprint_type_id,
                     material_efficiency, in_use_item_ids):
    """
    (total_runs, copy_count) across every owned copy of this blueprint at
    this ME that is not currently installed in a job.

    total_runs is None when any copy in the pool has unlimited runs --
    there is no ceiling to report, and returning a number would invent
    one.

    Grouped on ME as well as type for the reason
    combine_opportunities_by_blueprint gives: the materials in this
    shopping list were computed at ONE ME, so runs from a copy at a
    different ME would be runs this list isn't costed for.
    """
    cur.execute(f"""
        SELECT cb.item_id, cb.runs
        FROM {source}
        WHERE cb.type_id = ? AND cb.material_efficiency = ?
          AND cb.quantity = -2
    """, (*source_params, blueprint_type_id, material_efficiency))

    total, copies = 0, 0
    for item_id, runs in cur.fetchall():
        if item_id in in_use_item_ids:
            continue
        copies += 1
        if runs == -1:
            return None, copies
        total += max(0, runs or 0)
    # No free copy at all (every one is in a job): 0 runs, which the
    # caller turns into a visible "you can't start this right now"
    # rather than an unlimited-looking None.
    return total, copies


def get_shopping_list(blueprint_item_ids, hub_name, runs_by_item_id=None, compare_hub=None,
                      character_id=None, substitute_buildable=None,
                      subtract_committed=None):
    """
    Combined, deduped material shopping list for building N runs of EACH
    of the given owned blueprint INSTANCES (character_blueprints.item_id
    -- typically the item_ids a user checked off the opportunities table)
    -- e.g. two different blueprints that both need Tritanium show up as
    ONE Tritanium line with the summed quantity, not two separate lines.

    runs_by_item_id, if given, is {item_id: runs} -- how many runs of
    THAT specific blueprint to shop for (per the maintainer: "increase the amount
    of lines being produced"). Any item_id missing from the dict (or the
    whole dict being None/omitted) defaults to 1 run, same as before this
    option existed. Invalid values (non-numeric, zero, negative) also
    fall back to 1 rather than erroring -- a bad number in one row
    shouldn't break the whole list.

    compare_hub, if given and different from hub_name, adds a direct
    hub_name-vs-compare_hub comparison (see price_materials_at_hubs) to
    the returned dict as "hub_comparison" -- the maintainer, 2026-08-26: "have the
    items in the shopping list compared between 2 hubs." None (the
    default, or compare_hub == hub_name) skips that extra pricing pass
    entirely -- it's a deliberate, opt-in second live-fetch (doubling the
    ESI calls this function makes), not something every shopping list
    build should pay for.

    A BPC's requested runs is NOT capped against what's actually left on
    that copy (character_blueprints.runs) -- the shopping list still
    prices the full requested quantity, but each blueprint's entry in the
    returned "blueprints" list carries runs_exceed_available so the page
    can warn without silently truncating what was asked for (same
    "still compute it, just flag it" pattern as get_invention_job's
    attempts_exceed_available_runs). BPOs have unlimited runs, so this
    never applies to them (runs_available and runs_exceed_available both
    read as None/False).

    Uses the live-fetch price_materials path (hub_caches=None) rather
    than the shared cache -- unlike the scan above, this is a small,
    deliberate action over a handful of SELECTED blueprints (not 100+),
    right before actually going shopping, where live accuracy is worth
    the modest number of ESI calls -- same tradeoff reasoning as the
    single-item Production calculator.

    Returns None if none of the given item_ids resolve to an owned
    manufacturing blueprint. Skipped (invalid/not-found) item_ids are
    just left out rather than raising -- a stale selection (blueprint
    sold/used since the opportunities table was rendered) shouldn't take
    down the whole list.

    character_id, if given, scopes "already have it" material availability
    to just that one character instead of every synced character pooled
    together (the maintainer, 2026-09-07 -- see report._get_reconciled_holdings_by_type's
    docstring for the Tritanium discrepancy this fixes). The Production page
    calls this with its own page-wide selected character, since every
    item_id on offer already comes from that same character's own
    Opportunities table. Defaults to None (pooled, the original behavior).
    """
    runs_by_item_id = runs_by_item_id or {}
    conn = get_connection()
    cur = conn.cursor()
    blueprints = []
    combined_requirements = {}  # type_id -> {"name": ..., "quantity": ...}

    # Corp-owned blueprints resolve here too (2026-10-03 bugfix). Missing
    # this was a real, silent wrong answer: corp blueprints started
    # appearing in the Opportunities table on 2026-10-02, but this query
    # still only read character_blueprints, so every checked corp row fell
    # through the `row is None: continue` below and was dropped WITHOUT a
    # word. The maintainer checked eight rows and got a shopping list for three --
    # "it only takes the last 3 selected", which was simply his three
    # personally-owned blueprints surviving while five corp ones vanished.
    # The materials for those five were missing from the list entirely, so
    # the list was quietly wrong rather than visibly broken.
    corp_ids_in_scope = report._corp_ids_in_scope(cur, character_id)
    source, source_params = _blueprints._owned_blueprint_source(None, corp_ids_in_scope)
    skipped_item_ids = []
    build_location_ids = set()
    # Office item_id -> (root station, in_asset_safety), so a corp
    # blueprint's Office location can be turned into a real station.
    corp_location_map = report.resolve_corp_asset_locations(cur, corp_ids_in_scope)
    in_use_item_ids = set(_blueprints.get_blueprint_item_ids_in_use(cur))

    for item_id in blueprint_item_ids:
        cur.execute(f"""
            SELECT cb.type_id, cb.material_efficiency, bp_item.name, cb.quantity, cb.runs,
                   cb.location_id, cb.corporation_id,
                   sbp.product_type_id, prod_item.name, sbp.quantity
            FROM {source}
            JOIN items bp_item ON cb.type_id = bp_item.type_id
            LEFT JOIN sde_blueprint_products sbp
                ON sbp.blueprint_type_id = cb.type_id AND sbp.activity_id = ?
            LEFT JOIN items prod_item ON prod_item.type_id = sbp.product_type_id
            WHERE cb.item_id = ?
        """, (*source_params, MANUFACTURING_ACTIVITY_ID, item_id))
        row = cur.fetchone()
        if row is None:
            # Still a deliberate skip rather than an error -- a genuinely
            # stale selection (blueprint sold or consumed since the table
            # was rendered) shouldn't take down the whole list. But it's
            # now RECORDED and surfaced, because an unreported skip is
            # exactly what let the bug above look like a working feature.
            skipped_item_ids.append(item_id)
            continue
        (blueprint_type_id, material_efficiency, blueprint_name, quantity,
         bpc_runs_available, bp_location_id, bp_corporation_id,
         product_type_id, product_name, product_per_run) = row
        # A CORP blueprint's location_id is its Office's own item_id, not a
        # station (see report.resolve_corp_asset_locations), so it has to be
        # walked up before it can be compared with anything.
        if bp_corporation_id is not None:
            resolved = corp_location_map.get(bp_location_id)
            bp_location_id = resolved[0] if resolved else None
        build_location_ids.add(bp_location_id)
        is_bpo = _blueprints.is_blueprint_original(quantity)
        # A BPC's runs is almost always a real, decrementing count, but
        # ESI genuinely reports -1 for the rare "unlimited runs" BPC too
        # (some event/tournament-prize copies never expire) -- treat that
        # exactly like a BPO for capping purposes: no real ceiling to
        # compare against, so there's nothing to "exceed" (see
        # list_owned_blueprints_for_activity's runs_unlimited for the
        # same distinction made there).
        runs_unlimited = bpc_runs_available == -1

        # POOL RUNS ACROSS IDENTICAL COPIES (the maintainer, 2026-10-25: "when
        # using copies that are single use that I have multiples of. The
        # shopping list says I am going to be short on copies when I'm
        # not").
        #
        # This query resolves ONE item_id -- the copy whose row he
        # checked -- and used its own `runs` as the ceiling. But the
        # Opportunities table above it pools every copy of the same
        # blueprint at the same ME into one row and shows their runs
        # ADDED UP (combine_opportunities_by_blueprint: "3 BPCs with 2
        # runs each really is 6 queueable runs"). So the table offered 6
        # runs, he asked for 6, and the shopping list -- looking at a
        # single 2-run copy -- told him he was short. Six single-run
        # copies is the version he hit: the table says 6, the list said
        # 1.
        #
        # Pooled on (type_id, material_efficiency), the same grouping the
        # table uses and for the same reason: a copy at a different ME
        # needs different material quantities, so its runs can't be
        # added to a total that was priced at this ME.
        #
        # Copies locked in a job are left out -- see
        # get_blueprint_item_ids_in_use.
        if not is_bpo and not runs_unlimited:
            pooled_runs, pooled_copies = _pooled_bpc_runs(
                cur, source, source_params, blueprint_type_id,
                material_efficiency, in_use_item_ids)
            if pooled_runs is None:
                # An unlimited-runs copy in the pool: no ceiling at all.
                runs_unlimited = True
            else:
                bpc_runs_available = pooled_runs
        else:
            pooled_copies = 1

        try:
            runs = int(runs_by_item_id.get(item_id, 1))
        except (TypeError, ValueError):
            runs = 1
        runs = max(1, runs)

        blueprints.append({
            "item_id": item_id,
            "name": blueprint_name,
            "runs": runs,
            "is_bpo": is_bpo,
            # How many separate copies those runs are spread across, so
            # the page can say "6 runs across 6 copies" rather than
            # implying one copy covers it.
            "pooled_copies": pooled_copies,
            # What this actually MAKES, and how much of it -- so the
            # list can offer to record the build on the plan (step 3),
            # and so its own plan line can be excluded from the
            # committed figure.
            "product_type_id": product_type_id,
            "product_name": product_name,
            "product_quantity": runs * (product_per_run or 1),
            "runs_available": None if (is_bpo or runs_unlimited) else bpc_runs_available,
            "runs_exceed_available": (
                (not is_bpo) and (not runs_unlimited)
                and bpc_runs_available is not None and runs > bpc_runs_available
            ),
        })

        # Materials are costed PER JOB, not per run total. CCP rounds each
        # job up on its own, so N runs installed as several jobs need
        # strictly more material than the same N runs in one -- by 3
        # units on a 3-per-run material at ME 10 over ten 1-run jobs,
        # and more as ME and run count rise. Pricing the run total as a
        # single job is what made this list come up short every time the
        # work was actually split (the maintainer, 2026-11-23).
        #
        # The split is the MINIMUM number of jobs: biggest free copies
        # first, capped by the blueprint's max_production_limit. Running
        # the work as MORE jobs than that needs more material still, so
        # this is a floor -- which is why the page says what it assumed
        # rather than presenting the number as the only possibility.
        cap = _blueprints.max_runs_per_job(cur, blueprint_type_id)
        run_split = _job_count.job_run_split(
            runs,
            [] if (is_bpo or runs_unlimited) else [bpc_runs_available or 0],
            has_unlimited=(is_bpo or runs_unlimited),
            max_runs_per_job=cap,
        )
        blueprints[-1]["job_count"] = len(run_split)
        blueprints[-1]["max_runs_per_job"] = cap
        for r in _ic.get_material_requirements_for_jobs(
                blueprint_type_id, run_split, material_efficiency):
            entry = combined_requirements.setdefault(r["type_id"], {"name": r["name"], "quantity": 0})
            entry["quantity"] += r["quantity"]

    # What these blueprints make, read off the rows above rather than
    # re-queried: a list for 50 Hobgoblins must not be told that its own
    # Hobgoblin plan line has already claimed the minerals.
    planned_products = {b["product_type_id"] for b in blueprints
                        if b["product_type_id"] is not None}
    conn.close()

    if not blueprints:
        return None

    requirements = [
        {"type_id": type_id, "name": e["name"], "quantity": e["quantity"], "base_quantity": e["quantity"]}
        for type_id, e in combined_requirements.items()
    ]
    # Only filter "already owned" by station when every selected blueprint is
    # at the SAME one. With a mixed selection there's no single build location
    # to check against, so filtering would be arbitrary -- in that case nothing
    # is filtered (the behaviour this always had) and the page says so. A None
    # in the set is a location that couldn't be resolved, which also counts as
    # mixed.
    build_location_id = (
        next(iter(build_location_ids))
        if len(build_location_ids) == 1 and None not in build_location_ids
        else None
    )
    # OWNED / COMMITTED / FREE (the maintainer, 2026-10-25: "it doesn't take into
    # account the other times I have used it and haven't finished
    # building everything. I end up being short on items a lot").
    #
    # Resolved BEFORE pricing, because step 2 feeds it into
    # price_materials as stock that isn't there: material promised to a
    # build you haven't started is as unavailable to this list as
    # material sitting at another station.
    #
    # The lines for the products being priced right now are excluded, or
    # a list for 50 Hobgoblins would report that its own plan line has
    # already claimed the minerals it is about to tell him to buy.
    committed_known = False
    try:
        import build_plan
        committed = build_plan.committed_materials(
            exclude_product_type_ids=planned_products)
        committed_known = True
    except Exception:
        # The plan is an extra on this page, not a dependency of it: a
        # shopping list that still prices correctly is worth more than
        # one that 500s because the plan couldn't be read.
        committed = {}

    # OFF by default, and the warnings show either way -- see
    # db.is_subtract_committed_enabled for why this starts as an
    # observation rather than an adjustment.
    if subtract_committed is None:
        subtract_committed = db.is_subtract_committed_enabled()
    reserved_by_type = (
        {type_id: entry["quantity"] for type_id, entry in committed.items()}
        if subtract_committed else {}
    )

    # Pricing + "build the components instead of buying them", via the
    # one implementation the Build Plan's copy buttons also use -- see
    # substitution.price_with_substitutions.
    from .substitution import price_with_substitutions

    owned_breakdown = {}
    if substitute_buildable is None:
        substitute_buildable = db.is_substitute_buildable_enabled()
    (requirements, line_items, total_cost, substitutions,
     substitution_notes) = price_with_substitutions(
        requirements, hub_name, build_location_id, character_id=character_id,
        substitute_buildable=substitute_buildable,
        reserved_by_type=reserved_by_type, owned_breakdown=owned_breakdown)

    # Side-by-side alternative: cheapest hub per material + an estimated
    # courier fee for anything hauled in, vs. the single-hub total above.
    # See price_materials_cheapest_hub's docstring -- None (not a partial
    # result) whenever the shared 5-hub cache isn't warm, since a
    # comparison built on stale/missing data would be worse than not
    # showing one at all; the page falls back to single-hub-only in that
    # case, same "just buy it all at hub_name" number this function has
    # always returned.
    cheapest_hub_option = price_materials_cheapest_hub(
        requirements, hub_name, character_id=character_id, location_id=build_location_id)

    # "Buy the ore and refine it here instead" -- priced off what's left
    # to actually buy (qty_from_market), not the gross recipe, so stock
    # already on hand isn't bought twice. None whenever there's nothing
    # to compare; see price_ore_option.
    # ore_option_note: why there's no comparison, when there isn't one.
    # Six different conditions all produced the same blank space before,
    # so a missing section could mean anything from "ore loses here" to
    # "the one-time --ores import never ran".
    ore_reasons = []
    ore_option = _ic.price_ore_option(
        [{"type_id": li["type_id"], "quantity": li["qty_from_market"]} for li in line_items],
        hub_name, location_id=build_location_id, character_id=character_id,
        reasons=ore_reasons)
    ore_option_note = ore_reasons[0] if (ore_option is None and ore_reasons) else None

    for li in line_items:
        claimed = (committed.get(li["type_id"]) or {}).get("quantity", 0)
        held = (li.get("qty_from_cost_basis") or 0) + \
            (li.get("qty_from_untracked_assets") or 0)
        li["committed_elsewhere"] = claimed
        # What is left of YOUR OWN stock once the open plans have taken
        # their share -- floored at 0, since "minus 12,000 free" means
        # the plans are short too, which is a different statement and
        # not one this column is making.
        li["free_after_commitments"] = max(0, held - claimed)
        # The part of this line that the list counted as already owned
        # but that something else is also counting on. This is the
        # number that turns into a shortage at the bench.
        li["contested_quantity"] = max(0, min(held, claimed))

    # Direct 2-hub comparison -- see price_materials_at_hubs. Opt-in only
    # (compare_hub given and actually different from hub_name) since it's
    # a second live-fetch pass, not something every list build should pay
    # for by default.
    hub_comparison = None
    if compare_hub and compare_hub != hub_name:
        hub_comparison = price_materials_at_hubs(
            requirements, hub_name, compare_hub, character_id=character_id,
            location_id=build_location_id)

    return {
        "blueprints": blueprints,
        # Selections that didn't resolve to an owned blueprint and were
        # therefore left out. Added 2026-10-03 so the page can SAY it
        # dropped something -- see the skip branch above for why a silent
        # drop was worse than an error.
        "skipped_item_ids": skipped_item_ids,
        # Where owned stock is, for the stock that was NOT counted toward
        # "already owned": corp_elsewhere {type_id: {station_id: qty}} is
        # real material sitting at another station, corp_asset_safety
        # {type_id: qty} is wrapped and unusable. Both are returned so the
        # page can say "you do have this, it just isn't here" rather than
        # either silently counting it (the bug the maintainer hit) or silently
        # dropping it (just as misleading).
        "owned_elsewhere": _describe_owned_elsewhere(
            _merge_elsewhere(owned_breakdown.get("corp_elsewhere", {}),
                             owned_breakdown.get("character_excluded", {})),
            requirements),
        "owned_asset_safety": _describe_asset_safety(
            owned_breakdown.get("corp_asset_safety", {}), requirements),
        # Owned, at hand, and still unusable: inside a ship or container,
        # or sitting in Deliveries. Separate from "elsewhere" because the
        # remedy is different -- move it, don't haul it.
        "owned_stuck_in_ships": _describe_stuck_in_ships(
            owned_breakdown.get("character_excluded", {}), requirements),
        "build_location_id": build_location_id,
        "build_location_mixed": len(build_location_ids) > 1,
        "hub_name": hub_name,
        "line_items": line_items,
        "total_cost": total_cost,
        "cheapest_hub_option": cheapest_hub_option,
        "ore_option": ore_option,
        "ore_option_note": ore_option_note,
        # The build-instead-of-buy swaps, and the jobs they imply. Empty
        # when the toggle is off; notes say why when it's on and nothing
        # was swapped.
        "substitutions": substitutions,
        "substitution_notes": substitution_notes,
        "substitute_buildable": substitute_buildable,
        # Read-only for now (the maintainer, 2026-10-25, step 1): what the OPEN
        # build-plan lines have already laid claim to, so the same stock
        # isn't silently credited to two different builds. Attached to
        # the line items below; nothing in this list's own quantities or
        # costs is changed by it.
        "committed_known": committed_known,
        # Whether those commitments were actually taken out of the stock
        # credited above, or merely reported alongside it.
        "subtract_committed": subtract_committed,
        "hub_comparison": hub_comparison,
    }


def get_invention_shopping_list(source_item_ids, hub_name, runs_by_item_id=None, compare_hub=None, character_id=None):
    """
    Combined, deduped INVENTION-materials-only shopping list for N owned
    BLUEPRINT ORIGINALS with invention potential (see
    scan_potential_inventions/list_owned_bpos_with_invention_potential)
    -- the Potential Inventions tab's counterpart to get_shopping_list
    above, same "combine checked rows into one shopping list" shape, just
    reading get_invention_materials instead of get_material_requirements
    since there's no owned BPC to shop MANUFACTURING materials for here
    yet (that's the whole point of this tab -- these are blueprints you
    could invent from, not ones you've invented from already).

    The maintainer, 2026-09-03, on an earlier version of this function that also
    pulled in the resulting Tech 2 item's manufacturing materials and
    rounded invention attempts up from an expected-value chance
    calculation: "I don't need to combine the opportunities. This would
    just show the output for invention, for the amount of runs I
    select." This is the simpler replacement -- invention materials
    only, and the requested count is used exactly as entered rather than
    run through any chance-based rounding.

    runs_by_item_id, if given, is {item_id: attempts} -- how many FRESH
    invention attempts to shop materials for from that specific owned
    BPO, keyed by the BPO's own item_id (the same key scan_potential_
    inventions' rows use as source_item_id, and what the page's per-row
    "Shop for" input is named after). Missing/invalid/non-positive falls
    back to 1, same "bad input falls back to 1" pattern get_shopping_
    list's own runs_by_item_id already uses.

    Each attempt consumes exactly base_quantity of every material,
    unaffected by ME/TE (see get_invention_materials's own docstring) --
    so unlike a manufacturing shopping list, there's no ME-formula
    rounding subtlety here: requested attempts multiplies straight
    through.

    No decryptor is priced in -- matches the same fresh, no-decryptor
    base case already shown elsewhere on this tab (the Chance / Runs /
    ME / TE columns), since there's no single "right" decryptor to
    assume for a job that hasn't happened yet.

    compare_hub -- same direct hub-vs-hub comparison as get_shopping_list.

    Returns None if none of the given item_ids resolve to an owned BPO
    with an invention recipe on file (a stale/invalid selection is just
    left out, same as get_shopping_list).

    character_id -- same "already have it" scoping as get_shopping_list's
    own character_id param (the maintainer, 2026-09-07); defaults to None (pooled
    across every synced character, the original behavior).
    """
    runs_by_item_id = runs_by_item_id or {}
    conn = get_connection()
    cur = conn.cursor()
    blueprints = []
    combined_requirements = {}  # type_id -> {"name": ..., "quantity": ...}

    # Same 2026-10-03 fix as get_shopping_list above -- the Potential
    # Inventions tab lists corp-owned BPOs too, so this had the identical
    # silent-drop bug waiting on it.
    corp_ids_in_scope = report._corp_ids_in_scope(cur, character_id)
    source, source_params = _blueprints._owned_blueprint_source(None, corp_ids_in_scope)
    skipped_item_ids = []
    build_location_ids = set()
    corp_location_map = report.resolve_corp_asset_locations(cur, corp_ids_in_scope)

    for item_id in source_item_ids:
        cur.execute(f"""
            SELECT cb.type_id, bp_item.name, cb.location_id, cb.corporation_id
            FROM {source}
            JOIN items bp_item ON cb.type_id = bp_item.type_id
            WHERE cb.item_id = ? AND {_blueprints.BLUEPRINT_ORIGINAL_SQL}
        """, (*source_params, item_id))
        row = cur.fetchone()
        if row is None:
            skipped_item_ids.append(item_id)
            continue
        inventor_type_id, blueprint_name, bp_location_id, bp_corporation_id = row
        # 2026-10-13: this tab never had a build location at all, so even
        # the 2026-10-03 corp-stock-elsewhere fix couldn't apply here --
        # datacores sitting in another region counted as datacores in
        # hand. Resolved the same way get_shopping_list does (a corp
        # blueprint hangs off an Office, never a station directly).
        if bp_corporation_id is not None:
            resolved = corp_location_map.get(bp_location_id)
            bp_location_id = resolved[0] if resolved else None
        build_location_ids.add(bp_location_id)

        try:
            attempts = int(runs_by_item_id.get(item_id, 1))
        except (TypeError, ValueError):
            attempts = 1
        attempts = max(1, attempts)

        materials = _ic.get_invention_materials(inventor_type_id, attempts=attempts)
        if not materials:
            # No invention recipe imported for this blueprint -- nothing
            # to shop for (same "skip rather than guess" treatment as
            # get_shopping_list's own not-found item_ids).
            continue

        blueprints.append({
            "item_id": item_id,
            "name": blueprint_name,
            "attempts": attempts,
        })

        for r in materials:
            entry = combined_requirements.setdefault(r["type_id"], {"name": r["name"], "quantity": 0})
            entry["quantity"] += r["quantity"]
    conn.close()

    if not blueprints:
        return None

    requirements = [
        {"type_id": type_id, "name": e["name"], "quantity": e["quantity"], "base_quantity": e["quantity"]}
        for type_id, e in combined_requirements.items()
    ]
    # Same single-station rule as get_shopping_list: only filter when every
    # selected blueprint sits at ONE resolved station, since with a mixed
    # selection there's no one hangar the job will run from.
    build_location_id = (
        next(iter(build_location_ids))
        if len(build_location_ids) == 1 and None not in build_location_ids
        else None
    )
    owned_breakdown = {}
    line_items, total_cost = _ic.price_materials(
        requirements, hub_name, character_id=character_id,
        location_id=build_location_id, owned_breakdown=owned_breakdown)
    cheapest_hub_option = price_materials_cheapest_hub(
        requirements, hub_name, character_id=character_id, location_id=build_location_id)

    hub_comparison = None
    if compare_hub and compare_hub != hub_name:
        hub_comparison = price_materials_at_hubs(
            requirements, hub_name, compare_hub, character_id=character_id,
            location_id=build_location_id)

    return {
        "blueprints": blueprints,
        # Selections that didn't resolve to an owned blueprint and were
        # therefore left out. Added 2026-10-03 so the page can SAY it
        # dropped something -- see the skip branch above for why a silent
        # drop was worse than an error.
        "skipped_item_ids": skipped_item_ids,
        "owned_elsewhere": _describe_owned_elsewhere(
            _merge_elsewhere(owned_breakdown.get("corp_elsewhere", {}),
                             owned_breakdown.get("character_excluded", {})),
            requirements),
        "owned_asset_safety": _describe_asset_safety(
            owned_breakdown.get("corp_asset_safety", {}), requirements),
        "owned_stuck_in_ships": _describe_stuck_in_ships(
            owned_breakdown.get("character_excluded", {}), requirements),
        "build_location_id": build_location_id,
        "build_location_mixed": len(build_location_ids) > 1,
        "hub_name": hub_name,
        "line_items": line_items,
        "total_cost": total_cost,
        "cheapest_hub_option": cheapest_hub_option,
        "hub_comparison": hub_comparison,
    }
