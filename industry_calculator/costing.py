"""
industry_calculator.costing -- the orchestrator layer: full build-vs-buy
comparisons for manufacturing, research, and invention jobs on one owned
blueprint instance, plus folding an invented BPC's own invention cost
into the manufacturing job that consumes it. Pulled out of the original
flat industry_calculator.py during the 2026-09 package split (see
PACKAGING_PLAN.md) -- purely a physical move, no behavior changed.

`import industry_calculator as _ic` below is NOT for reaching sibling
submodules (those are plain `from .other import name`) -- it exists so
calls to the small set of names regression tests monkeypatch directly on
the package (e.g. `ic.price_materials = fake_fn`,
`ic.check_activity_skills = fake_fn`) still see the patched value, even
though the real function now lives in a different submodule (pricing.py
/ skills.py) than this file. Patching `industry_calculator.X` only
rewrites the `__init__.py` re-export copy of X, not the defining
submodule's own module-global -- callers everywhere must go through the
package namespace for a patch to be observed. Only the names confirmed
via `grep -rn "ic\\.[A-Za-z_]* *=" regression_tests/` are qualified this
way; everything else is an ordinary unqualified call, since nothing tests
it via monkeypatching today.
"""
import db
from db import get_connection, get_primary_character_id
import report
from . import blueprints as _blueprints
from . import job_time
from . import substitution as _substitution
import market_browser
import market_universe

import industry_calculator as _ic
from .constants import (
    MANUFACTURING_ACTIVITY_ID,
    MATERIAL_EFFICIENCY_ACTIVITY_ID,
    INVENTION_ACTIVITY_ID,
    DECRYPTORS,
)
from .pricing import estimate_install_cost, estimate_research_job_cost, at_normal_price, sale_price

# ---------------------------------------------------------------------------
# Orchestrator
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# CORP-OWNED BLUEPRINT LOOKUP (the maintainer, 2026-10-02: corp hangars)
#
# The three cost functions below each look a blueprint up by item_id. They
# all read character_blueprints, which meant that once corp blueprints
# started appearing in the Production page's dropdowns, PICKING one would
# find nothing and render "That blueprint couldn't be found -- it may not
# be synced anymore". Listable but not selectable: the worst kind of
# half-feature, and exactly what test_production_page_multichar.py caught.
# ---------------------------------------------------------------------------


def _blueprint_lookup_source(cur, for_character_id=None):
    """
    (sql_fragment, params) for a by-item_id blueprint lookup, aliased `cb`
    -- the single-row counterpart to blueprints._owned_blueprint_source.

    Deliberately NOT filtered to one character on the character half. A
    lookup here is always already pinned to one item_id, and these three
    functions have always resolved whichever character owns that
    blueprint rather than requiring the caller to know -- adding a
    character filter now would break selecting an alt's blueprint, which
    works today.

    The corp half IS scoped, via report._corp_ids_in_scope(for_character_id):
    with a selected character, only that character's own corp's blueprints
    resolve. That's what stops a hand-edited ?blueprint_item_id= pointing
    at a different corp's blueprint from quietly costing out a build the
    selected character couldn't actually start. With the toggle off, no
    corp blueprint resolves at all, which is the same "couldn't be found"
    path as an unsynced one.
    """
    return _blueprints._owned_blueprint_source(
        None, report._corp_ids_in_scope(cur, for_character_id)
    )


def _acting_character_id(owning_character_id, for_character_id):
    """
    Which character's materials and skills a job should be computed
    against.

    For a personally-owned blueprint that's its owner, unchanged since
    2026-09-07 -- a shopping list has to answer "can THIS character build
    it", not "could the account collectively" (see
    report._get_reconciled_holdings_by_type for the 229,301-Tritanium
    discrepancy that established this).

    A corp-owned blueprint has no owning character at all, so it falls
    back to the character the page is scoped to. That's the right answer
    rather than a convenient one: a corp blueprint is usable by anyone in
    the corp, so "whose skills and materials" is genuinely a question
    about who's looking at it, and the Production page's Character picker
    is where that's already been answered.

    Returns None only when both are None -- a corp blueprint viewed with
    no character selected -- which price_materials and
    check_activity_skills already treat as "pooled across everything",
    their documented default.
    """
    return owning_character_id if owning_character_id is not None else for_character_id


def get_build_vs_buy(blueprint_item_id, runs, hub_name, install_cost_override=None,
                     for_character_id=None, to_get=None):
    """
    Full build-vs-buy comparison for one owned blueprint INSTANCE
    (character_blueprints.item_id -- not blueprint_type_id, since two
    copies of the same blueprint can have different ME/TE), priced at
    hub_name (materials + product sell price) over `runs` production
    runs. See price_materials/estimate_install_cost for each piece's
    pricing methodology. Returns None if item_id isn't a currently-owned
    blueprint with a manufacturing recipe imported.

    install_cost_override, if given, is used for build_cost/margin
    INSTEAD of the estimated install cost -- ESI has no endpoint that
    exposes a structure's real manufacturing tax rate (not even for
    structures your own corp owns), so if the user actually knows their
    real job cost, there's no better option than letting them type it in
    directly. The estimate is still computed and returned either way
    (install_cost_breakdown) so the page can show both side by side --
    only install_cost/build_cost/margin/margin_pct (the numbers actually
    used for the build-vs-buy verdict) switch to the override.

    A T2 item's T1 version, and any other part of it, is built too when that
    is cheaper: built_parts then says what each costs and saves, what it is
    made of is in material_line_items, and its own job is in build_cost, as
    parts_install_cost, but NOT in install_cost, which is this job's alone and
    is what install_cost_override replaces.

    When this blueprint is itself produced via invention (a T2 item --
    see get_invention_amortization), build_cost also folds in an
    estimated invention_cost: what a FRESH, no-decryptor invention
    attempt would cost, amortized across the `runs` being priced here.
    Without this, a T2 blueprint's stock looked exactly as cheap to build
    as if the BPC had simply appeared for free -- the invention job that
    actually produced it was never priced anywhere. is_invented /
    invention_amortization / invention_cost / invention_cost_is_unknown
    let the page show and explain this piece separately from the
    manufacturing job's own material/install cost.

    to_get is blueprints_to_get.candidate's answer, for a blueprint he doesn't
    have, and is then looked at instead of blueprint_item_id. The materials are
    at today's prices, whatever he holds.
    """
    conn = get_connection()
    cur = conn.cursor()
    source, source_params = _blueprint_lookup_source(cur, for_character_id)
    cur.execute(f"""
        SELECT cb.type_id, cb.material_efficiency, cb.location_id, bp_item.name,
               cb.quantity, cb.time_efficiency,
               sbp.product_type_id, prod_item.name, sbp.quantity,
               cb.character_id, c.name, cb.corporation_id, co.name
        FROM {source}
        JOIN items bp_item ON cb.type_id = bp_item.type_id
        JOIN sde_blueprint_products sbp
            ON sbp.blueprint_type_id = cb.type_id AND sbp.activity_id = ?
        LEFT JOIN items prod_item ON sbp.product_type_id = prod_item.type_id
        LEFT JOIN characters c ON c.character_id = cb.character_id
        LEFT JOIN corporations co ON co.corporation_id = cb.corporation_id
        WHERE cb.item_id = ?
    """, (*source_params, MANUFACTURING_ACTIVITY_ID, blueprint_item_id))
    row = cur.fetchone()
    conn.close()

    if to_get is not None:
        row = (to_get["type_id"], to_get["material_efficiency"], to_get["location_id"], to_get["blueprint_name"],
               -1 if to_get["is_bpo"] else -2, 0, to_get["product_type_id"], to_get["product_name"],
               to_get["product_quantity"], None, None, None, None)
    if row is None:
        return None

    (blueprint_type_id, material_efficiency, location_id, blueprint_name,
     blueprint_quantity, time_efficiency,
     product_type_id, product_name, product_qty_per_run,
     owning_character_id, owning_character_name,
     owning_corporation_id, owning_corporation_name) = row
    acting_character_id = _acting_character_id(owning_character_id, for_character_id)

    requirements = _ic.get_material_requirements(blueprint_type_id, runs, material_efficiency)
    # character_id=owning_character_id (the maintainer, 2026-09-07): "already have
    # it" material availability is scoped to the character who actually
    # owns THIS blueprint instance, not pooled across every synced
    # character -- a Production shopping list showed 229,301 Tritanium
    # "in stock" (correct pooled across 6 characters, wrong for "can this
    # one build it") before this. See report._get_reconciled_holdings_by_type's
    # docstring for the full story.
    system_id = _ic._get_blueprint_system_id(location_id)
    system_id_is_estimated = system_id is None
    if system_id is None:
        system_id = _ic.HUB_SYSTEM_IDS[hub_name]  # best-effort fallback -- see _get_blueprint_system_id

    material_line_items, material_cost, built_parts = _substitution.price_with_parts_built(
        requirements, hub_name,
        {**_substitution.part_blueprints([blueprint_type_id], report.station_of(location_id), acting_character_id),
         **(to_get or {}).get("parts", {})},
        system_id, character_id=acting_character_id, ignore_holdings=to_get is not None)
    parts_install_cost = sum(part["install_cost"] for part in built_parts)

    install_cost_breakdown = estimate_install_cost(blueprint_type_id, runs, system_id)
    install_cost_is_override = install_cost_override is not None
    # estimate_install_cost() returns None to mean "couldn't be determined"
    # (missing cost index or unpriced materials), NOT "free" -- collapsing
    # that into 0.0 here used to make build_cost/margin quietly understate
    # the real cost of building, sometimes turning a build that's actually
    # a loss into one that LOOKS profitable. install_cost_is_unknown lets
    # the page flag that this number is incomplete instead of presenting a
    # 0-cost install as fact; the 0.0 fallback itself is kept only so
    # build_cost/margin still have SOME number to show for those flagged
    # rows (same pattern as system_id_is_estimated below).
    install_cost_is_unknown = (not install_cost_is_override) and install_cost_breakdown is None
    if install_cost_is_override:
        install_cost = install_cost_override
    else:
        install_cost = install_cost_breakdown["total"] if install_cost_breakdown else 0.0

    total_units_produced = product_qty_per_run * runs
    product_book = market_browser.get_item_order_book(product_type_id, hub_name)
    # Station-only, same rule as materials -- get_item_order_book's own
    # best_sell is region-wide (see market_browser.fetch_region_order_book),
    # which isn't hub_name's own trade-hub station. The maintainer, 2026-08-30.
    sell_price_per_unit, asking_price = sale_price(product_book.get("sell_orders"), hub_name, product_type_id)
    revenue = (sell_price_per_unit * total_units_produced) if sell_price_per_unit is not None else None

    # Fold in what a fresh invention attempt for THIS blueprint would
    # cost, amortized over the runs being priced -- see
    # get_invention_amortization's docstring for the full reasoning and
    # why it's always an estimate (no decryptor provenance to look up).
    # is_invented (found an inventor blueprint at all) is tracked
    # separately from invention_cost_is_unknown (found one, but couldn't
    # price its invention job) so the page can tell "this is a T1 item,
    # there's nothing to amortize" apart from "this IS invented, but the
    # estimate is incomplete" -- same distinction install_cost_is_unknown
    # already draws for the manufacturing job itself.
    invention_amortization = get_invention_amortization(
        blueprint_type_id, hub_name, system_id, character_id=acting_character_id,
        **({"ignore_holdings": True} if to_get else {}))
    is_invented = invention_amortization is not None
    invention_cost_is_unknown = is_invented and invention_amortization["invention_cost_is_unknown"]
    invention_cost = (invention_amortization["cost_per_run"] * runs) if is_invented else 0.0

    # What the COPY itself cost, for a copy that wasn't invented.
    #
    # Only ever applies to a BPC: an original has unlimited runs and no
    # per-copy price to spread, so charging it one would invent a cost.
    # And only when the copy wasn't invented, because an invented one is
    # already carrying get_invention_amortization's figure above --
    # applying both would count the same acquisition twice.
    #
    # The maintainer, 2026-11-26: he buys Dominix Navy Issue and Vexor Navy Issue
    # BPCs with loyalty points. Until now those builds were costed as if
    # the blueprint were free, which both overstated their margin and
    # made them outrank invented blueprints in the same table for no
    # reason other than that nobody had priced them.
    is_bpc = not _blueprints.is_blueprint_original(blueprint_quantity)
    acquisition = (db.get_blueprint_acquisition_cost(blueprint_type_id)
                   if (is_bpc and not is_invented) else None)
    lp_isk_rate = db.get_lp_isk_rate()
    acquisition_cost = 0.0
    acquisition_lp = 0.0
    if acquisition and acquisition["runs_per_copy"] > 0:
        per_copy = acquisition["isk_cost"] + acquisition["lp_cost"] * lp_isk_rate
        acquisition_cost = per_copy / acquisition["runs_per_copy"] * runs
        acquisition_lp = acquisition["lp_cost"] / acquisition["runs_per_copy"] * runs
    # A BPC that was neither invented nor priced is the gap this table
    # exists to close, so it is FLAGGED rather than quietly treated as
    # free. Absent is not zero -- the page can say "this copy's cost
    # isn't recorded" instead of showing a margin that assumes it was a
    # gift.
    acquisition_cost_is_unknown = bool(is_bpc and not is_invented and acquisition is None)

    build_cost = material_cost + install_cost + parts_install_cost + invention_cost + acquisition_cost
    margin = (revenue - build_cost) if revenue is not None else None
    # The maintainer, 2026-09-27: the same margin after sales tax and broker fee, kept
    # ALONGSIDE the gross one rather than replacing it -- see
    # _ic.get_sell_fee_rate for why both fee components apply to something
    # you manufactured and then list yourself. net_revenue and the rates are
    # returned too, so the page can show the fee bite as its own line and
    # name the rates it used instead of leaving the reader to derive both
    # from a pair of margins.
    sell_fee_rate, sales_tax_rate, broker_fee_rate, fee_source = _ic.get_sell_fee_rate(
        market_universe.HUB_STATIONS.get(hub_name))
    # And what keeping the order the cheapest usually costs him, as on every
    # page that prices something to build (2026-12-25).
    import standing_orders      # it imports this package
    repricing = 0.0 if not revenue else total_units_produced * standing_orders.repricing_at(
        hub_name, product_type_id, sell_price_per_unit, total_units_produced)
    net_revenue = _ic.apply_sell_fees(revenue, sell_fee_rate)
    net_revenue = net_revenue - repricing if net_revenue is not None else None
    net_margin = (net_revenue - build_cost) if net_revenue is not None else None
    at_normal = at_normal_price(
        hub_name, product_type_id, sell_price_per_unit, total_units_produced, build_cost,
        1 - sell_fee_rate - repricing / revenue) if revenue else None

    return {
        "blueprint_name": blueprint_name,
        "product_name": product_name,
        "product_type_id": product_type_id,
        "runs": runs,
        "material_efficiency": material_efficiency,
        "total_units_produced": total_units_produced,
        "hub_name": hub_name,
        "material_line_items": material_line_items,
        "material_cost": material_cost,
        "install_cost_breakdown": install_cost_breakdown,
        "install_cost": install_cost,
        "built_parts": built_parts,
        "parts_install_cost": parts_install_cost,
        "install_cost_is_override": install_cost_is_override,
        "install_cost_is_unknown": install_cost_is_unknown,
        "system_id_is_estimated": system_id_is_estimated,
        "is_invented": is_invented,
        "invention_amortization": invention_amortization,
        "invention_cost": invention_cost,
        "invention_cost_is_unknown": invention_cost_is_unknown,
        "acquisition_cost": acquisition_cost,
        "acquisition_lp": acquisition_lp,
        "acquisition_cost_is_unknown": acquisition_cost_is_unknown,
        "lp_isk_rate": lp_isk_rate,
        "is_bpc": is_bpc,
        "build_cost": build_cost,
        "sell_price_per_unit": sell_price_per_unit,
        "asking_price": asking_price,
        "at_normal": at_normal,
        "repricing": repricing,
        "revenue": revenue,
        "margin": margin,
        "margin_pct": (margin / build_cost * 100) if (margin is not None and build_cost > 0) else None,
        "net_revenue": net_revenue,
        "net_margin": net_margin,
        "net_margin_pct": (net_margin / build_cost * 100) if (net_margin is not None and build_cost > 0) else None,
        "sell_fee_rate": sell_fee_rate,
        "sales_tax_rate": sales_tax_rate,
        "broker_fee_rate": broker_fee_rate,
        "fee_source": fee_source,
        **_blueprints._blueprint_owner_fields(
            owning_character_id, owning_character_name,
            owning_corporation_id, owning_corporation_name),
        "time_efficiency": time_efficiency,
        "seconds": job_time.time_job(blueprint_type_id, MANUFACTURING_ACTIVITY_ID, runs,
                                     acting_character_id, time_efficiency),
        "skill_gate": _ic.check_activity_skills(acting_character_id, blueprint_type_id, MANUFACTURING_ACTIVITY_ID),
    }


def get_research_job(blueprint_item_id, target_level, activity_id, hub_name,
                     for_character_id=None):
    """
    ME or TE research cost to take one owned BPO from its CURRENT level
    (already known -- character_blueprints.material_efficiency/
    time_efficiency, synced from ESI on the app's normal refresh) up to
    target_level. See estimate_research_job_cost for the cost formula and
    module docstring for the "BPOs only, no runs, one job per level"
    mechanics this is built on.

    Returns None if item_id isn't a currently-owned blueprint, or isn't a
    BPO (quantity != -1) -- ME/TE research only works on originals; the
    picker (list_owned_blueprints_for_activity) already filters to BPOs
    only, but this guards the case of a stale/hand-typed item_id too.
    """
    conn = get_connection()
    cur = conn.cursor()
    source, source_params = _blueprint_lookup_source(cur, for_character_id)
    cur.execute(f"""
        SELECT cb.type_id, cb.location_id, bp_item.name,
               cb.material_efficiency, cb.time_efficiency, cb.quantity,
               cb.character_id, c.name, cb.corporation_id, co.name
        FROM {source}
        JOIN items bp_item ON cb.type_id = bp_item.type_id
        LEFT JOIN characters c ON c.character_id = cb.character_id
        LEFT JOIN corporations co ON co.corporation_id = cb.corporation_id
        WHERE cb.item_id = ?
    """, (*source_params, blueprint_item_id))
    row = cur.fetchone()
    conn.close()

    if row is None or row[5] != -1:
        return None

    (blueprint_type_id, location_id, blueprint_name, current_me, current_te, _quantity,
     owning_character_id, owning_character_name,
     owning_corporation_id, owning_corporation_name) = row
    acting_character_id = _acting_character_id(owning_character_id, for_character_id)
    # In LEVELS, 0 to 10, for both. ESI gives TE as the percentage it saves,
    # two for each level; compared with a target level as it stood, a
    # blueprint at 5 of 10 read as already there.
    current_level = current_me if activity_id == MATERIAL_EFFICIENCY_ACTIVITY_ID else current_te // 2
    num_levels = max(0, target_level - current_level)

    system_id = _ic._get_blueprint_system_id(location_id)
    system_id_is_estimated = system_id is None
    if system_id is None:
        system_id = _ic.HUB_SYSTEM_IDS[hub_name]  # best-effort fallback -- see _get_blueprint_system_id

    job_cost_breakdown = estimate_research_job_cost(
        blueprint_type_id, system_id, activity_id,
        from_level=min(current_level, target_level), to_level=target_level)
    # Same "None means unknown, not free" reasoning as get_build_vs_buy's
    # install_cost_is_unknown above -- collapsing an unresolved job cost to
    # 0.0 would understate total_cost rather than flag it as incomplete.
    job_cost_is_unknown = job_cost_breakdown is None
    total_cost = job_cost_breakdown["total"] if job_cost_breakdown else 0.0

    return {
        "blueprint_name": blueprint_name,
        "activity_id": activity_id,
        "activity_label": "Material Efficiency" if activity_id == MATERIAL_EFFICIENCY_ACTIVITY_ID else "Time Efficiency",
        "hub_name": hub_name,
        "current_level": current_level,
        "target_level": target_level,
        "num_levels": num_levels,
        "job_cost_breakdown": job_cost_breakdown,
        "job_cost_is_unknown": job_cost_is_unknown,
        "total_cost": total_cost,
        "system_id_is_estimated": system_id_is_estimated,
        **_blueprints._blueprint_owner_fields(
            owning_character_id, owning_character_name,
            owning_corporation_id, owning_corporation_name),
        "seconds": job_time.time_job(blueprint_type_id, activity_id, current_level, target_level,
                                     acting_character_id, how=job_time.research_seconds),
        "skill_gate": _ic.check_activity_skills(acting_character_id, blueprint_type_id, activity_id),
    }


def get_invention_job(blueprint_item_id, attempts, hub_name, decryptor_key=None,
                      for_character_id=None):
    """
    Expected-value invention cost: attempts x (material cost per
    attempt, priced the same cost-basis-first/market-fallback way as
    manufacturing via price_materials) + an install-cost estimate, using
    get_invention_probability's skill-adjusted success chance (falls back
    to the SDE base chance if this character's skills for this blueprint
    can't be resolved).

    decryptor_key, if given, is a DECRYPTORS key -- see
    get_invention_probability/get_invention_materials for what it changes:
    the success chance, the final BPC's runs/ME/TE (probability.final_*),
    and its own purchase cost (folded into material_line_items/
    material_cost as just another line, since it's consumed per attempt
    the same way a datacore is).

    No margin/build-vs-buy framing here, unlike get_build_vs_buy -- the
    "product" of a successful invention is a Tech 2 blueprint COPY, not a
    normal tradeable market good, so this isn't priced as a sale. Instead
    shows total cost for the given attempt count and cost per EXPECTED
    success (total_cost / (attempts * chance)) -- the number that
    actually matters for deciding whether inventing is worth it.

    Returns None if item_id isn't a currently-owned blueprint, or has no
    invention recipe imported (get_invention_materials would be empty).
    """
    conn = get_connection()
    cur = conn.cursor()
    source, source_params = _blueprint_lookup_source(cur, for_character_id)
    cur.execute(f"""
        SELECT cb.type_id, cb.location_id, bp_item.name, cb.quantity, cb.runs,
               cb.character_id, c.name, cb.corporation_id, co.name
        FROM {source}
        JOIN items bp_item ON cb.type_id = bp_item.type_id
        LEFT JOIN characters c ON c.character_id = cb.character_id
        LEFT JOIN corporations co ON co.corporation_id = cb.corporation_id
        WHERE cb.item_id = ?
    """, (*source_params, blueprint_item_id))
    row = cur.fetchone()
    conn.close()
    if row is None:
        return None

    (blueprint_type_id, location_id, blueprint_name, quantity, bpc_runs,
     owning_character_id, owning_character_name,
     owning_corporation_id, owning_corporation_name) = row
    acting_character_id = _acting_character_id(owning_character_id, for_character_id)

    materials = _ic.get_invention_materials(blueprint_type_id, attempts, decryptor_key=decryptor_key)
    if not materials:
        return None
    # character_id=owning_character_id -- same reasoning as get_build_vs_buy's
    # own price_materials call above (the maintainer, 2026-09-07).
    material_line_items, material_cost = _ic.price_materials(materials, hub_name, character_id=acting_character_id)

    probability = _ic.get_invention_probability(blueprint_type_id, acting_character_id, decryptor_key=decryptor_key)

    system_id = _ic._get_blueprint_system_id(location_id)
    system_id_is_estimated = system_id is None
    if system_id is None:
        system_id = _ic.HUB_SYSTEM_IDS[hub_name]

    install_cost_breakdown = estimate_install_cost(
        blueprint_type_id, attempts, system_id, activity_id=INVENTION_ACTIVITY_ID)
    # Same "None means unknown, not free" reasoning as get_build_vs_buy's
    # install_cost_is_unknown -- see that comment.
    install_cost_is_unknown = install_cost_breakdown is None
    install_cost = install_cost_breakdown["total"] if install_cost_breakdown else 0.0

    total_cost = material_cost + install_cost
    chance = probability["chance"] if probability else None
    expected_successes = (attempts * chance) if chance else None
    cost_per_expected_success = (total_cost / expected_successes) if expected_successes else None

    # bpc_runs == -1 means this BPC is one of the rare real "unlimited
    # runs" copies ESI reports (see list_owned_blueprints_for_activity's
    # runs_unlimited note) -- there's no real ceiling to compare `attempts`
    # against in that case, so it's excluded here the same way a BPO
    # (quantity != -2) already is, rather than always reading as
    # "exceeded" (any attempts count is > -1).
    attempts_exceed_available_runs = (
        quantity == -2 and bpc_runs is not None and bpc_runs != -1 and attempts > bpc_runs
    )

    return {
        "blueprint_name": blueprint_name,
        "blueprint_type_id": blueprint_type_id,
        "attempts": attempts,
        "decryptor_key": decryptor_key,
        "bpc_runs_available": bpc_runs,
        "attempts_exceed_available_runs": attempts_exceed_available_runs,
        "hub_name": hub_name,
        "material_line_items": material_line_items,
        "material_cost": material_cost,
        "install_cost_breakdown": install_cost_breakdown,
        "install_cost": install_cost,
        "install_cost_is_unknown": install_cost_is_unknown,
        "system_id_is_estimated": system_id_is_estimated,
        "total_cost": total_cost,
        "probability": probability,
        "expected_successes": expected_successes,
        "cost_per_expected_success": cost_per_expected_success,
        **_blueprints._blueprint_owner_fields(
            owning_character_id, owning_character_name,
            owning_corporation_id, owning_corporation_name),
        "seconds": job_time.time_job(blueprint_type_id, INVENTION_ACTIVITY_ID, attempts, acting_character_id),
        "skill_gate": _ic.check_activity_skills(acting_character_id, blueprint_type_id, INVENTION_ACTIVITY_ID),
    }


# ---------------------------------------------------------------------------
# Folding invention cost into manufacturing cost -- a T2 blueprint didn't
# just appear for free; SOMEONE ran (or paid for) the invention job that
# produced it. get_build_vs_buy/scan_manufacturing_opportunities used to
# only ever price the manufacturing job itself (materials + install cost),
# which understates the true cost of a T2 item's stock exactly as much as
# that invention job cost, silently.
# ---------------------------------------------------------------------------

def _find_inventor_blueprint_type_id(product_blueprint_type_id):
    """
    Reverse lookup: given a blueprint's type_id, finds the T1 blueprint
    whose INVENTION activity produces this exact blueprint as its
    product, if any. sde_blueprint_products rows the invention side the
    same way as manufacturing/research rows -- blueprint_type_id is the
    blueprint being WORKED (the T1 BPC an invention job consumes),
    product_type_id is what a successful attempt yields (a T2 blueprint
    COPY, not the T2 item itself).

    Returns that T1 blueprint_type_id, or None if this blueprint isn't
    produced via invention at all -- a T1/base item's own blueprint, or
    one of the handful of blueprints that were never invented (some
    faction/officer BPOs predate or bypass the invention system
    entirely). LIMIT 1 on the off chance more than one blueprint could
    invent into the same product -- not known to happen in practice, but
    picking one deterministically beats erroring on it.
    """
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT blueprint_type_id FROM sde_blueprint_products
        WHERE product_type_id = ? AND activity_id = ?
        ORDER BY blueprint_type_id
        LIMIT 1
    """, (product_blueprint_type_id, INVENTION_ACTIVITY_ID))
    row = cur.fetchone()
    conn.close()
    return row[0] if row else None


def cost_build_from_type(blueprint_type_id, runs, material_efficiency, hub_name,
                         system_id, hub_caches=None, character_id=None,
                         parts_from=None, ignore_holdings=False):
    """
    What it would cost to run `runs` of a blueprint you may not own.

    get_build_vs_buy answers the same question for an OWNED blueprint
    instance, keyed by character_blueprints.item_id. That is the wrong
    key for anything hypothetical -- an invented copy that doesn't exist
    yet, or a loyalty-store offer you haven't bought -- so those callers
    had been assembling the three steps (requirements, pricing, install
    cost) inline instead.

    Extracted when the LP store comparison needed the same three steps a
    second time. Three inline copies of a cost model is how two screens
    start quietly disagreeing about the same build.

    parts_from is {type_id: blueprint} for materials he can build himself:
    see substitution.price_with_parts_built. `built_parts` has the ones that
    are, and install_cost has their jobs in it. ignore_holdings is
    price_materials': everything at today's prices, whatever he has.

    Returns None when the build can't be priced at all -- a material with
    no price anywhere, or an install cost that can't be estimated. None
    means "can't say", never zero: a build quoted at nothing would rank
    first in anything that sorts by cost.
    """
    requirements = _ic.get_material_requirements(
        blueprint_type_id, runs, material_efficiency)
    material_line_items, material_cost, built_parts = _substitution.price_with_parts_built(
        requirements, hub_name, parts_from, system_id, hub_caches=hub_caches, character_id=character_id,
        ignore_holdings=ignore_holdings)
    if _ic.unpriced(material_line_items):
        return None

    install_cost_breakdown = estimate_install_cost(blueprint_type_id, runs, system_id)
    if install_cost_breakdown is None:
        return None
    install_cost = install_cost_breakdown["total"] + sum(p["install_cost"] for p in built_parts)

    return {
        "material_cost": material_cost,
        "material_line_items": material_line_items,
        "install_cost": install_cost,
        "install_cost_breakdown": install_cost_breakdown,
        "built_parts": built_parts,
        "total": material_cost + install_cost,
    }


def get_invention_amortization(t2_blueprint_type_id, hub_name, system_id, hub_caches=None,
                                install_cost_override=None, character_id=None, decryptor_key=None,
                                ignore_holdings=False):
    """
    Estimates how much of a FRESH invention job's expected cost lands on
    each production run of a T2 blueprint that's produced via invention --
    the number get_build_vs_buy/scan_manufacturing_opportunities need to
    stop treating an invented BPC as if it cost nothing to obtain.

    install_cost_override, if given, is used for the INVENTION job's
    install cost INSTEAD of the estimate -- same reasoning and same
    pattern as get_build_vs_buy's own install_cost_override (ESI has no
    endpoint that exposes a structure's real job tax rate, so a
    known-real number typed in beats the estimate). The estimate is
    still computed and returned either way (install_cost_breakdown) so
    the page can show both; only install_cost/cost_per_expected_success/
    cost_per_run (the numbers actually used downstream) switch to the
    override. The maintainer, 2026-08-28: "For potential inventions[,] can you add
    an option to enter the actual install cost?" -- scoped to the
    invention job specifically (not the resulting BPC's own
    manufacturing job, which already gets the same estimate used
    everywhere else in this app and isn't what a fresh invention
    decision hinges on).

    Deliberately assumes a fresh, NO-DECRYPTOR invention attempt unless
    decryptor_key says which one he means to use, rather than trying to
    guess what a specific owned BPC actually used -- ESI exposes no invention provenance at all (no record of
    which attempt produced a given BPC, what decryptor if any was used,
    or what that attempt cost), so there is no real number to look up
    here, only an estimate of what inventing one FRESH today would cost.
    Always flagged via invention_amortization_is_estimated so callers
    never present it as more precise than that.

    Uses attempts=1 -- cost_per_expected_success (total cost / expected
    successes) is already independent of the attempts value it's computed
    from (it's a per-success EV figure, see get_invention_job's
    docstring), so 1 is just the simplest input, not a real constraint.

    cost_per_expected_success is divided by a fresh invention's
    final_runs (the number of manufacturing runs ONE successful BPC would
    carry, again assuming no decryptor) to get cost_per_run -- the figure
    that actually composes with a manufacturing job's own per-run cost.

    Returns None if this blueprint isn't produced via invention at all
    (nothing to amortize), or if the underlying invention job can't be
    priced (no invention recipe imported for the inventor blueprint, or
    its success chance can't be resolved at all -- see
    get_invention_probability). invention_cost_is_unknown distinguishes
    a resolvable-but-incomplete estimate (install cost alone unavailable,
    still returns a materials-only lower bound) from that outright-None
    case -- same "flag it, don't silently guess" pattern used everywhere
    else install cost can go missing in this module.

    character_id, if given, scopes "already have it" material availability
    for THIS invention job's own materials to just that one character
    (the maintainer, 2026-09-07) -- same reasoning as price_materials' own
    character_id param. Defaults to None (pooled across every synced
    character, the original behavior) since this is a prospective "what
    would a fresh attempt cost" estimate with no single obvious owner in
    every call site (e.g. scan_manufacturing_opportunities/
    scan_potential_inventions pass the specific BPO's own owning
    character; get_build_vs_buy passes the blueprint instance's owner).
    """
    inventor_blueprint_type_id = _find_inventor_blueprint_type_id(t2_blueprint_type_id)
    if inventor_blueprint_type_id is None:
        return None

    # Named only when there is one: most callers and every fake know no such argument.
    with_one = {"decryptor_key": decryptor_key} if decryptor_key else {}
    materials = _ic.get_invention_materials(inventor_blueprint_type_id, attempts=1, **with_one)
    if not materials:
        return None
    material_line_items, material_cost = _ic.price_materials(
        materials, hub_name, hub_caches=hub_caches, character_id=character_id,
        **({"ignore_holdings": True} if ignore_holdings else {}))

    probability = _ic.get_invention_probability(
        inventor_blueprint_type_id, get_primary_character_id(), **with_one)
    chance = probability["chance"] if probability else None
    final_runs = probability["final_runs"] if probability else None
    if not chance or not final_runs:
        # No resolvable success chance (or no product_runs on file at
        # all) -- there's no defensible per-run split without one, so
        # this stays None rather than a guessed denominator.
        return None

    install_cost_breakdown = estimate_install_cost(
        inventor_blueprint_type_id, 1, system_id, activity_id=INVENTION_ACTIVITY_ID,
        invented_blueprint_type_id=t2_blueprint_type_id)
    invention_install_cost_is_override = install_cost_override is not None
    # Same "estimate failure only matters when there's no override"
    # relationship as get_build_vs_buy's install_cost_is_unknown -- an
    # override means the user already has the real number, so an
    # unresolvable estimate underneath it is irrelevant, not a reason to
    # flag/skip this candidate.
    invention_cost_is_unknown = (not invention_install_cost_is_override) and install_cost_breakdown is None
    if invention_install_cost_is_override:
        install_cost = install_cost_override
    else:
        install_cost = install_cost_breakdown["total"] if install_cost_breakdown else 0.0

    cost_per_expected_success = (material_cost + install_cost) / chance
    cost_per_run = cost_per_expected_success / final_runs

    return {
        "inventor_blueprint_type_id": inventor_blueprint_type_id,
        "chance": chance,
        "final_runs": final_runs,
        "material_line_items": material_line_items,
        "material_cost_per_attempt": material_cost,
        "install_cost_per_attempt": install_cost,
        "invention_install_cost_is_override": invention_install_cost_is_override,
        "invention_cost_is_unknown": invention_cost_is_unknown,
        "cost_per_expected_success": cost_per_expected_success,
        "cost_per_run": cost_per_run,
        "invention_amortization_is_estimated": True,
    }


