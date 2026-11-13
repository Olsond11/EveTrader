"""
industry_calculator.substitution -- "build this component instead of
buying it", for the shopping list.

The maintainer, 2026-10-21: "When building a shopping list, if it uses material I
can build, and it is cheaper to build, have the list show the build
materials for those items instead of buying them outright. Make this a
toggle option."

WHAT IT DOES

Given the materials a build needs, each material that
  * you hold a blueprint for, AT the build location, and
  * is cheaper to build than to buy, by at least the configured margin
is replaced in the list by ITS OWN materials, plus the manufacturing job
that turns them back into it. Applied up to MAX_DEPTH times, so a T2
component can resolve into its own components and those into theirs, but
the chain stops before unrolling the entire tree to raw minerals.

THE THREE RULES, AND WHY EACH ONE IS THERE

1. Only what you'd actually BUY is a candidate.
   A material you already hold costs nothing more to use, so there is no
   saving to chase and nothing to decide. Substitution is considered for
   each line's qty_from_market only -- the part the list is telling you
   to go spend ISK on.

2. Blueprint must be owned AND at the build location.
   The maintainer's choice, and the honest one: a plan that needs a BPO hauled in
   first isn't a plan you can act on this evening. Corp blueprints count
   when the corp-assets toggle is on, same as everywhere else.

3. The saving has to clear a floor (default 5%).
   Every substitution costs a job slot, an install fee and your time.
   Swapping a purchase for a build to save 0.4% is a worse deal than the
   number suggests, so the list doesn't propose it.

WHY DECIDE ON MARKET PRICES, THEN RE-PRICE ONCE

Deciding and pricing are deliberately separate passes.

The decision compares like with like: what the market charges for the
component against what the market charges for its ingredients, plus the
install cost. Stock on hand is left out of BOTH sides, because it is the
same stock either way and crediting it to one side would tip a
comparison that should not have moved.

Then the FINAL requirement list -- after every swap -- is priced in ONE
call to price_materials. That matters: price_materials allocates the
stock you already hold against the list it is given, and pricing in
pieces would hand the same 60,000 Tritanium to two different lines and
report you as covered twice. That is exactly the "I was told I own
material I can't use" bug from 2026-10-13, and this is the shape that
cannot reproduce it.

WHAT YOU GET BACK

The swap is reported, never silent: every substituted material comes
back in `substitutions` with what it would have cost to buy, what the
build costs, the job that has to run, and the surplus that falls out of
rounding up to whole runs. The page shows those as jobs you'll need to
start, so "cheaper" never hides "and four more jobs".
"""

import math

import db
from db import get_connection

import industry_calculator as _ic
from .constants import MANUFACTURING_ACTIVITY_ID

# Two levels (the maintainer's choice): deep enough to catch a T2 component and
# what IT is built from, short of unrolling every ship down to raw
# minerals -- which is a different, much longer, job list.
MAX_DEPTH = 2


def price_with_substitutions(requirements, hub_name, build_location_id,
                             character_id=None, substitute_buildable=None,
                             reserved_by_type=None, hub_caches=None,
                             owned_breakdown=None):
    """
    Price a set of requirements and apply the build-instead-of-buy swaps
    -- the ONE implementation both the Production shopping list and the
    Build Plan use.

    The maintainer, 2026-10-25, after finding the plan's copy button telling him to
    buy a Magnetic Field Stabilizer I he could build far cheaper: "I
    think the get_shopping_list should act the same for the planned
    list. The only difference is I don't want to see all the materials I
    need, I just want to be able to import that list into Eve."

    So the difference between those two surfaces is presentation and
    nothing else, and the only way to keep that true is for them to run
    the same code. A second implementation that "does the same thing"
    diverges the first time one of them is touched -- which has already
    happened twice in this codebase today, once in a test that
    reimplemented the function it was testing and once in a diagnostic
    that grew its own copy of a ranking rule.

    Returns (requirements, line_items, total_cost, substitutions, notes).
    `requirements` comes back REWRITTEN when swaps were made, because
    the caller needs the post-swap list for anything it prices next.

    hub_caches, passed through to price_materials, is what keeps this
    affordable on a page that renders it for every plan line: with a
    cache snapshot it reads prices from memory instead of making a live
    ESI call per material.
    """
    owned_breakdown = {} if owned_breakdown is None else owned_breakdown
    line_items, total_cost = _ic.price_materials(
        requirements, hub_name, character_id=character_id,
        location_id=build_location_id, owned_breakdown=owned_breakdown,
        reserved_by_type=reserved_by_type, hub_caches=hub_caches)

    if substitute_buildable is None:
        substitute_buildable = db.is_substitute_buildable_enabled()

    substitutions, notes = [], []
    if substitute_buildable:
        # Rewrites `requirements` BEFORE the final pricing pass rather
        # than editing line items afterwards -- see apply_substitutions
        # for why the whole list has to be priced in one go once the
        # swaps are settled.
        requirements, substitutions, notes = apply_substitutions(
            requirements, line_items, hub_name, build_location_id,
            character_id=character_id, hub_caches=hub_caches)
        if substitutions:
            owned_breakdown.clear()
            line_items, total_cost = _ic.price_materials(
                requirements, hub_name, character_id=character_id,
                location_id=build_location_id, owned_breakdown=owned_breakdown,
                reserved_by_type=reserved_by_type, hub_caches=hub_caches)
    return requirements, line_items, total_cost, substitutions, notes


def _owned_blueprints_for_products(cur, product_type_ids, build_location_id,
                                   character_id=None):
    """
    {product_type_id: blueprint} for products you can actually build AT
    build_location_id right now.

    Returns nothing at all when build_location_id is None. That is not a
    degenerate case to paper over: with a mixed-location selection there
    is no single place the job would run, so "is the blueprint here?"
    has no answer, and guessing it would produce a plan that can't be
    started. The caller says so on the page instead.

    Where two copies of the same blueprint sit at the location, the one
    with the best ME wins -- that is the copy you would actually use.
    """
    if not product_type_ids or build_location_id is None:
        return {}

    import report
    from .blueprints import _owned_blueprint_source

    source, source_params = _owned_blueprint_source(
        None, report._corp_ids_in_scope(cur, character_id))
    placeholders = ",".join("?" * len(product_type_ids))
    cur.execute(f"""
        SELECT sbp.product_type_id, cb.item_id, cb.type_id, cb.material_efficiency,
               sbp.quantity, cb.location_id, cb.quantity AS bp_quantity, cb.runs,
               bp_item.name
        FROM {source}
        JOIN sde_blueprint_products sbp
            ON sbp.blueprint_type_id = cb.type_id AND sbp.activity_id = ?
        LEFT JOIN items bp_item ON bp_item.type_id = cb.type_id
        WHERE sbp.product_type_id IN ({placeholders})
          AND cb.location_id = ?
    """, (*source_params, MANUFACTURING_ACTIVITY_ID,
          *tuple(product_type_ids), build_location_id))

    best = {}
    for (product_type_id, item_id, bp_type_id, me, per_run, location_id,
         bp_quantity, runs_left, bp_name) in cur.fetchall():
        if not per_run or per_run <= 0:
            # A recipe that claims to produce nothing can't be divided
            # by; skip rather than crash on it.
            continue
        current = best.get(product_type_id)
        if current is None or (me or 0) > (current["material_efficiency"] or 0):
            best[product_type_id] = {
                "item_id": item_id,
                "blueprint_type_id": bp_type_id,
                "blueprint_name": bp_name,
                "material_efficiency": me or 0,
                "product_qty_per_run": per_run,
                "location_id": location_id,
                "is_bpo": bp_quantity == -1,
                "runs_available": None if bp_quantity == -1 else runs_left,
            }
    return best


def _market_cost(requirements, hub_name, hub_caches=None):
    """
    What these materials cost bought outright, ignoring stock on hand.

    character_id/location_id are deliberately NOT passed to
    price_materials: this is the "what would the market charge" side of
    the comparison, and crediting owned stock here would make building
    look cheaper purely because you happen to hold the ingredients --
    which is equally true of the thing you'd otherwise buy.

    Returns (cost, unavailable): unavailable is True when any material
    has no price, in which case the cost is incomplete and the caller
    must not compare against it.
    """
    line_items, total = _ic.price_materials(
        requirements, hub_name, hub_caches=hub_caches)
    unavailable = any(li["market_unavailable"] for li in line_items)
    return total, unavailable


def _install_cost_for(blueprint, runs):
    """
    Estimated install fee for one substituted job, or None when it can't
    be estimated (unresolvable system, missing cost index).

    None is NOT treated as zero by the caller. A build whose install cost
    is unknown is a build whose total is unknown, and quietly costing it
    at zero would bias every such comparison toward building.
    """
    system_id = _ic._get_blueprint_system_id(blueprint["location_id"])
    if system_id is None:
        return None
    estimate = _ic.estimate_install_cost(
        blueprint["blueprint_type_id"], runs, system_id)
    if estimate is None:
        return None
    return estimate["total"]


def evaluate_substitution(line_item, blueprint, hub_name, min_saving,
                          hub_caches=None):
    """
    Should this one material be built instead of bought?

    Returns a substitution dict when yes, otherwise None. The dict is
    also what the page renders, so everything needed to explain the
    decision is in it -- including, when the answer is no, nothing at
    all: an un-taken substitution is simply absent rather than reported
    as a near miss nobody asked about.
    """
    qty_needed = line_item.get("qty_from_market") or 0
    if qty_needed <= 0:
        return None

    per_run = blueprint["product_qty_per_run"]
    runs = math.ceil(qty_needed / per_run)
    if runs <= 0:
        return None

    runs_available = blueprint.get("runs_available")
    if runs_available is not None and runs_available >= 0 and runs > runs_available:
        # A BPC with 3 runs left cannot cover a 10-run job. Rather than
        # propose a partial swap (half built, half bought -- a confusing
        # list and a worse deal than either), leave it as a purchase.
        return None

    # What buying it outright costs: this line's market portion only,
    # walked down the real order book by price_materials, not
    # qty x some average.
    buy_cost = line_item["line_cost"] - _non_market_cost(line_item)
    if buy_cost <= 0 or line_item.get("market_unavailable"):
        return None

    sub_requirements = _ic.get_material_requirements(
        blueprint["blueprint_type_id"], runs, blueprint["material_efficiency"])
    if not sub_requirements:
        return None

    materials_cost, unavailable = _market_cost(
        sub_requirements, hub_name, hub_caches=hub_caches)
    if unavailable:
        # One un-priceable ingredient makes the build total a guess.
        # Don't guess.
        return None

    install_cost = _install_cost_for(blueprint, runs)
    if install_cost is None:
        return None

    build_cost = materials_cost + install_cost
    saving = buy_cost - build_cost
    if buy_cost <= 0:
        return None
    saving_fraction = saving / buy_cost
    if saving_fraction < min_saving:
        return None

    produced = runs * per_run
    return {
        "type_id": line_item["type_id"],
        "name": line_item["name"],
        "qty_needed": qty_needed,
        "runs": runs,
        "produced": produced,
        "surplus": produced - qty_needed,
        "blueprint_item_id": blueprint["item_id"],
        "blueprint_name": blueprint["blueprint_name"],
        "material_efficiency": blueprint["material_efficiency"],
        "buy_cost": buy_cost,
        "build_cost": build_cost,
        "materials_cost": materials_cost,
        "install_cost": install_cost,
        "saving": saving,
        "saving_fraction": saving_fraction,
        "requirements": [
            {"type_id": r["type_id"], "name": r["name"],
             "quantity": r["quantity"], "base_quantity": r["quantity"]}
            for r in sub_requirements
        ],
    }


def _non_market_cost(line_item):
    """
    The part of a line's cost that is NOT a market purchase -- stock you
    already hold, valued at what you paid, plus untracked assets.
    Subtracted out so a comparison only ever weighs ISK you would
    actually spend.
    """
    cost_basis = (line_item.get("qty_from_cost_basis") or 0) * \
        (line_item.get("cost_basis_unit_cost") or 0)
    untracked = (line_item.get("qty_from_untracked_assets") or 0) * \
        (line_item.get("untracked_unit_cost") or 0)
    return cost_basis + untracked


def apply_substitutions(requirements, line_items, hub_name, build_location_id,
                        character_id=None, min_saving=None, hub_caches=None,
                        max_depth=MAX_DEPTH):
    """
    The toggle's whole behaviour.

    Takes the requirements and their first pricing pass, and returns
    (new_requirements, substitutions, notes):

      * new_requirements -- what to price and show instead. Substituted
        materials are gone; their ingredients are in, merged by type_id
        so the same mineral needed by three different components is one
        line, not three.
      * substitutions -- one entry per swap, in the order decided, each
        carrying the job it implies and the surplus it produces.
      * notes -- why nothing happened, when nothing did. A toggle that
        silently does nothing is indistinguishable from a broken one;
        this is the same reasoning as the ore comparison's note.

    Returns the inputs unchanged, with a note, whenever the toggle can't
    do its job: no build location, nothing owned, nothing cheap enough.
    """
    notes = []
    if min_saving is None:
        min_saving = db.get_substitute_min_saving()

    if build_location_id is None:
        notes.append(
            "Everything is being built in one place is the assumption here -- with "
            "blueprints selected across different stations there's no single location "
            "to check them against, so nothing was substituted.")
        return requirements, [], notes

    current_requirements = list(requirements)
    current_line_items = list(line_items)
    substitutions = []

    conn = get_connection()
    cur = conn.cursor()
    try:
        for _depth in range(max_depth):
            candidates = {
                li["type_id"]: li for li in current_line_items
                if (li.get("qty_from_market") or 0) > 0
            }
            if not candidates:
                break

            blueprints = _owned_blueprints_for_products(
                cur, list(candidates), build_location_id, character_id=character_id)
            if not blueprints:
                break

            swapped_this_pass = []
            for type_id, blueprint in blueprints.items():
                decision = evaluate_substitution(
                    candidates[type_id], blueprint, hub_name, min_saving,
                    hub_caches=hub_caches)
                if decision is not None:
                    swapped_this_pass.append(decision)

            if not swapped_this_pass:
                break

            substitutions.extend(swapped_this_pass)
            current_requirements = _rebuild_requirements(
                current_requirements, swapped_this_pass)
            # Re-price so the next pass sees what is left to buy after
            # this one's swaps -- a material that was fully covered by
            # stock on hand before might now be short, and vice versa.
            current_line_items, _total = _ic.price_materials(
                current_requirements, hub_name, character_id=character_id,
                location_id=build_location_id, hub_caches=hub_caches)
    finally:
        conn.close()

    if not substitutions:
        notes.append(
            "Nothing was cheaper to build than to buy by the margin you've set -- "
            "either you don't have the blueprint at this station, or buying it wins.")
    return current_requirements, substitutions, notes


def _rebuild_requirements(requirements, swaps):
    """
    Drop each swapped material and fold its ingredients in, merged by
    type_id.

    A substituted material is removed ENTIRELY, not reduced by the
    quantity being built: the swap covers the whole market shortfall for
    that line, and the stock you already hold is still counted by the
    pricing pass that follows -- it never stopped being yours.
    """
    swapped_ids = {s["type_id"] for s in swaps}
    merged = {}
    for r in requirements:
        if r["type_id"] in swapped_ids:
            continue
        merged[r["type_id"]] = dict(r)

    for swap in swaps:
        for ingredient in swap["requirements"]:
            existing = merged.get(ingredient["type_id"])
            if existing is None:
                merged[ingredient["type_id"]] = dict(ingredient)
            else:
                existing["quantity"] += ingredient["quantity"]
                existing["base_quantity"] = existing.get(
                    "base_quantity", 0) + ingredient["quantity"]
    return list(merged.values())
