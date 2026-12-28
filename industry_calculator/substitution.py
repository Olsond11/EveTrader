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

WHY DECIDE FIRST, THEN RE-PRICE ONCE

Deciding and pricing are deliberately separate passes.

The decision is what the market charges for the component against what
building it costs him: the install cost, the ingredients he holds at what
he paid, and the market for the rest. That is the build cost the
Manufacture tab shows, and the one he goes by (2026-12-24: he held up
"Build cost 2,640,169, sells for 3,999,000" as the reason to build a T1
item). This used to say stock was left out of both sides. The code never
did that: it counted every character's, whoever was building.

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
from .constants import INVENTION_ACTIVITY_ID, MANUFACTURING_ACTIVITY_ID

# Two levels (the maintainer's choice): deep enough to catch a T2 component and
# what IT is built from, short of unrolling every ship down to raw
# minerals -- which is a different, much longer, job list.
MAX_DEPTH = 2


def price_with_substitutions(requirements, hub_name, build_location_id,
                             character_id=None, substitute_buildable=None,
                             reserved_by_type=None, hub_caches=None,
                             owned_breakdown=None, max_depth=MAX_DEPTH, only=None,
                             even_if_not_on_sale=False):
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

    max_depth, only and even_if_not_on_sale are apply_substitutions'.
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
            character_id=character_id, hub_caches=hub_caches,
            reserved_by_type=reserved_by_type, max_depth=max_depth, only=only,
            even_if_not_on_sale=even_if_not_on_sale)
        if substitutions:
            owned_breakdown.clear()
            line_items, total_cost = _ic.price_materials(
                requirements, hub_name, character_id=character_id,
                location_id=build_location_id, owned_breakdown=owned_breakdown,
                reserved_by_type=reserved_by_type, hub_caches=hub_caches)
    return requirements, line_items, total_cost, substitutions, notes


def _owned_blueprints_for_products(cur, product_type_ids, build_location_id,
                                   character_id=None, even_in_a_job=False):
    """
    {product_type_id: blueprint} for products you can actually build AT
    build_location_id right now.

    Returns nothing at all when build_location_id is None. That is not a
    degenerate case to paper over: with a mixed-location selection there
    is no single place the job would run, so "is the blueprint here?"
    has no answer, and guessing it would produce a plan that can't be
    started. The caller says so on the page instead.

    Where two copies of the same blueprint sit at the location, the one
    with the best ME wins -- that is the copy you would actually use. At
    the same ME an original does, because it never runs out.

    A corp blueprint is stored at its Office and not at a station, so each
    is placed first (report.station_of says what forgetting that did here:
    this found no corp blueprint, ever). One in asset safety is nowhere.

    One that is in a job is left out, as it is everywhere else that asks
    "can I start this" (2026-12-22). A swap takes the component off the
    list of things to buy, so swapping on the strength of an original with
    three weeks of research to go leaves him with neither. even_in_a_job
    counts those too, for a question that isn't about starting anything.
    """
    if not product_type_ids or build_location_id is None:
        return {}

    import report
    from .blueprints import _owned_blueprint_source, get_blueprint_item_ids_in_use

    corp_ids = report._corp_ids_in_scope(cur, character_id)
    source, source_params = _owned_blueprint_source(None, corp_ids)
    offices = report.resolve_corp_asset_locations(cur, corp_ids)
    wraps = report.corp_unusable_container_item_ids(cur, corp_ids) if corp_ids else set()
    placeholders = ",".join("?" * len(product_type_ids))
    cur.execute(f"""
        SELECT sbp.product_type_id, cb.item_id, cb.type_id, cb.material_efficiency,
               sbp.quantity, cb.location_id, cb.quantity AS bp_quantity, cb.runs,
               bp_item.name, cb.corporation_id
        FROM {source}
        JOIN sde_blueprint_products sbp
            ON sbp.blueprint_type_id = cb.type_id AND sbp.activity_id = ?
        LEFT JOIN items bp_item ON bp_item.type_id = cb.type_id
        WHERE sbp.product_type_id IN ({placeholders})
    """, (*source_params, MANUFACTURING_ACTIVITY_ID, *tuple(product_type_ids)))

    best = {}
    rows = cur.fetchall()
    in_use = get_blueprint_item_ids_in_use(cur) if rows else {}
    for (product_type_id, item_id, bp_type_id, me, per_run, location_id,
         bp_quantity, runs_left, bp_name, corporation_id) in rows:
        if corporation_id is not None:
            wrapped = location_id in wraps
            location_id, wrapped_higher_up = offices.get(location_id, (location_id, False))
            if wrapped or wrapped_higher_up:
                continue
        if location_id != build_location_id or (item_id in in_use and not even_in_a_job):
            continue
        if not per_run or per_run <= 0:
            # A recipe that claims to produce nothing can't be divided
            # by; skip rather than crash on it.
            continue
        current = best.get(product_type_id)
        if current is None or (me or 0, bp_quantity == -1) > (
                current["material_efficiency"], current["is_bpo"]):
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


def part_blueprints(blueprint_type_ids, build_location_id, character_id=None):
    """
    {part: his blueprint for it at build_location_id}, for the parts of what
    these blueprints make that he would make himself. For
    price_with_parts_built. Three kinds:

    * THE T1 ITEM in a T2 one, marked "is_t1", most of what many of them
      cost. The maintainer, 2026-12-24: "How does potential inventions weigh t2 items
      when I can create the t1 cheaper?", and then yes to the same on every
      page. Not while its blueprint is in a job, like any other.
    * WHAT COMES IN BATCHES, marked "in_batches": a R.A.M., 100 to a run.
      "Yes price R.A.M as built", when the Build Plan couldn't price an item
      because nobody was selling the one it needs. In a job or not: this is
      about what one costs, not about starting it now.

    * ANY OTHER PART, a component mostly, while "Build parts that save 10%"
      is on for the shopping lists and the Build Plan. "I know it take T1 if
      those are profitable to build, but what about smaller components?"
      (2026-12-27). Until then only those two pages built them, so the same
      gun cost less on the plan than on the list he picked it from.
    """
    ids = list(dict.fromkeys(blueprint_type_ids))
    if not ids:
        return {}
    these = ",".join("?" * len(ids))
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(f"""
        SELECT DISTINCT makes.product_type_id
        FROM sde_blueprint_products invents
        JOIN sde_blueprint_products makes
            ON makes.blueprint_type_id = invents.blueprint_type_id AND makes.activity_id = ?
        WHERE invents.activity_id = ? AND invents.product_type_id IN ({these})
    """, (MANUFACTURING_ACTIVITY_ID, INVENTION_ACTIVITY_ID, *ids))
    t1_items = [row[0] for row in cur.fetchall()]
    cur.execute(f"""
        SELECT DISTINCT makes.product_type_id, makes.quantity > 1
        FROM sde_blueprint_materials needs
        JOIN sde_blueprint_products makes
            ON makes.product_type_id = needs.material_type_id AND makes.activity_id = needs.activity_id
        WHERE needs.activity_id = ? AND needs.blueprint_type_id IN ({these})
    """, (MANUFACTURING_ACTIVITY_ID, *ids))
    parts = cur.fetchall()
    found = _owned_blueprints_for_products(
        cur, [part for part, several in parts if several], build_location_id, character_id, even_in_a_job=True)
    found = {part: {**blueprint, "in_batches": True} for part, blueprint in found.items()}
    if db.is_substitute_buildable_enabled():
        found.update(_owned_blueprints_for_products(
            cur, [part for part, several in parts if not several], build_location_id, character_id))
    found.update({part: {**blueprint, "is_t1": True} for part, blueprint in _owned_blueprints_for_products(
        cur, t1_items, build_location_id, character_id).items()})
    conn.close()
    return found


def price_with_parts_built(requirements, hub_name, parts_from, system_id, hub_caches=None,
                           character_id=None, location_id=None, ignore_holdings=False):
    """
    price_materials, with the parts he has a blueprint for built where that
    saves as much as he asks of the shopping list's swaps, or where there
    is none on sale. The one place that does it, for every page that prices
    a T2 item.

    parts_from is {type_id: blueprint}, as part_blueprints gives it.
    system_id is where the parts' jobs run.

    Returns (line_items, total_cost, built_parts).

    A part is taken off the list and its ingredients put on, and
    built_parts has what evaluate_substitution says about it. ITS INSTALL
    COST IS NOT IN total_cost: every caller has one of its own to put it
    with.

    One that comes in batches stays on the list, at its share of a run,
    install cost and all: an item uses one R.A.M., and would otherwise be
    charged for the 99 it leaves. Its line has the size of the batch in
    "from_batches_of". What it is made of counts at today's prices, never
    out of stock, so that no stock is counted twice.

    One he holds, that nobody sells and nobody has bought lately, is worth
    what it costs him to make.
    """
    parts_from = parts_from or {}
    price = lambda wanted: _ic.price_materials(
        wanted, hub_name, hub_caches=hub_caches, character_id=character_id,
        location_id=location_id, ignore_holdings=ignore_holdings)
    build = lambda line, **how: evaluate_substitution(
        line, parts_from[line["type_id"]], hub_name, db.get_substitute_min_saving(),
        hub_caches=hub_caches, character_id=character_id, location_id=location_id,
        system_id=system_id, even_if_not_on_sale=True, **how)
    in_batches = lambda line: parts_from[line["type_id"]].get("in_batches")

    line_items, total_cost = price(requirements)
    built_parts = [part for part in (
        build(line, ignore_holdings=ignore_holdings) for line in line_items
        if line["type_id"] in parts_from and not in_batches(line)) if part]
    built_parts.sort(key=lambda part: not part["is_t1"])        # the rest in the recipe's order
    if built_parts:
        # All in one go, so that no stock is counted twice.
        line_items, total_cost = price(rebuild_requirements(requirements, built_parts))

    for index, line in enumerate(line_items):
        if line["type_id"] not in parts_from:
            continue
        if line.get("untracked_price_unavailable"):
            held = line["qty_from_untracked_assets"]
            made = build({**line, "qty_from_market": held, "market_unavailable": True}, ignore_holdings=True, only_its_share=True)
            if made:
                line_items[index] = line = {
                    **line, "untracked_price_unavailable": False, "untracked_unit_cost": made["build_cost"] / held,
                    "line_cost": line["line_cost"] + made["build_cost"]}
                total_cost += made["build_cost"]
        if not in_batches(line):
            continue
        part = build(line, ignore_holdings=True, only_its_share=True)
        if part is None:
            continue
        line_items[index] = made = {
            **line, "line_cost": _non_market_cost(line) + part["build_cost"],
            "market_unit_cost": part["build_cost"] / part["qty_needed"],
            "market_price_tiers": [], "market_depth_short": 0, "market_unavailable": False, "usual_unit_cost": None,
            "from_batches_of": parts_from[line["type_id"]]["product_qty_per_run"]}
        total_cost += made["line_cost"] - line["line_cost"]
    return line_items, total_cost, built_parts


def _ingredients_cost(requirements, hub_name, hub_caches=None, character_id=None,
                      location_id=None, ignore_holdings=False):
    """
    What these ingredients cost the character who would build with them:
    what they hold (at location_id, if it is given) at what was paid for
    it, and the rest at the market. All at the market with ignore_holdings.

    Returns (cost, unavailable): unavailable is True when any material
    has no price, in which case the cost is incomplete and the caller
    must not compare against it, or when nobody is selling one: then it
    can't be built today, so there is no swap to make.
    """
    line_items, total = _ic.price_materials(
        requirements, hub_name, hub_caches=hub_caches, character_id=character_id,
        location_id=location_id, ignore_holdings=ignore_holdings)
    return total, any(li["market_unavailable"] for li in line_items) or bool(_ic.unpriced(line_items))


def _install_cost_for(blueprint, runs, system_id=None):
    """
    Estimated install fee for one substituted job, or None when it can't
    be estimated (unresolvable system, missing cost index).

    None is NOT treated as zero by the caller. A build whose install cost
    is unknown is a build whose total is unknown, and quietly costing it
    at zero would bias every such comparison toward building.
    """
    system_id = system_id or _ic._get_blueprint_system_id(blueprint["location_id"])
    if system_id is None:
        return None
    estimate = _ic.estimate_install_cost(
        blueprint["blueprint_type_id"], runs, system_id)
    if estimate is None:
        return None
    return estimate["total"]


def evaluate_substitution(line_item, blueprint, hub_name, min_saving,
                          hub_caches=None, character_id=None, location_id=None,
                          system_id=None, even_if_not_on_sale=False, ignore_holdings=False,
                          only_its_share=False):
    """
    Should this one material be built instead of bought?

    character_id and location_id say whose stock the ingredients come out
    of, and where. system_id is where the job runs, if the caller knows
    better than the blueprint's own location. even_if_not_on_sale builds a
    material that can't be bought at all; buy_cost, saving and
    saving_fraction are then None. ignore_holdings prices the ingredients as
    price_materials' own does, for a line that was priced that way too.
    only_its_share counts the part of the runs that this line uses, and not
    what they make on top of it.

    Returns a substitution dict when yes, otherwise None. The dict is
    also what the page renders, so everything needed to explain the
    decision is in it -- including, when the answer is no, nothing at
    all: an un-taken substitution is simply absent rather than reported
    as a near miss nobody asked about.
    """
    qty_needed = line_item.get("qty_from_market") or 0
    if qty_needed <= 0:
        return None
    if line_item.get("market_lookup_failed"):
        # Nobody knows whether there is any for sale, or for how much.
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
    if line_item.get("market_unavailable") and even_if_not_on_sale:
        buy_cost = None
    elif buy_cost <= 0 or line_item.get("market_unavailable"):
        return None

    sub_requirements = _ic.get_material_requirements(
        blueprint["blueprint_type_id"], runs, blueprint["material_efficiency"])
    if not sub_requirements:
        return None

    materials_cost, unavailable = _ingredients_cost(
        sub_requirements, hub_name, hub_caches=hub_caches,
        character_id=character_id, location_id=location_id, ignore_holdings=ignore_holdings)
    if unavailable:
        # One un-priceable ingredient makes the build total a guess.
        # Don't guess.
        return None

    install_cost = _install_cost_for(blueprint, runs, system_id)
    if install_cost is None:
        return None

    produced = runs * per_run
    if only_its_share:
        materials_cost *= qty_needed / produced
        install_cost *= qty_needed / produced
    build_cost = materials_cost + install_cost
    saving = saving_fraction = None
    if buy_cost is not None:
        saving = buy_cost - build_cost
        saving_fraction = saving / buy_cost
        if saving_fraction < min_saving:
            return None

    return {
        "type_id": line_item["type_id"],
        "name": line_item["name"],
        "qty_needed": qty_needed,
        "runs": runs,
        "produced": produced,
        "surplus": produced - qty_needed,
        "blueprint_item_id": blueprint["item_id"],
        "blueprint_type_id": blueprint["blueprint_type_id"],
        "blueprint_name": blueprint["blueprint_name"],
        "material_efficiency": blueprint["material_efficiency"],
        "is_t1": bool(blueprint.get("is_t1")),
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
                        max_depth=MAX_DEPTH, reserved_by_type=None, only=None,
                        even_if_not_on_sale=False):
    """
    The toggle's whole behaviour.

    Takes the requirements and their first pricing pass, and returns
    (new_requirements, substitutions, notes):

      * new_requirements -- what to price and show instead. What would
        have been bought of a substituted material is gone; its
        ingredients are in, merged by type_id so the same mineral needed
        by three different components is one line, not three.
      * substitutions -- one entry per swap, in the order decided, each
        carrying the job it implies and the surplus it produces.
      * notes -- why nothing happened, when nothing did. A toggle that
        silently does nothing is indistinguishable from a broken one;
        this is the same reasoning as the ore comparison's note.

    only is the type_ids that may be swapped, None for any.
    even_if_not_on_sale swaps what nobody is selling too, as
    evaluate_substitution has it.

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
                if (li.get("qty_from_market") or 0) > 0 and (only is None or li["type_id"] in only)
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
                    hub_caches=hub_caches, character_id=character_id,
                    location_id=build_location_id, even_if_not_on_sale=even_if_not_on_sale)
                if decision is not None:
                    swapped_this_pass.append(decision)

            if not swapped_this_pass:
                break

            substitutions.extend(swapped_this_pass)
            current_requirements = rebuild_requirements(
                current_requirements, swapped_this_pass)
            # Re-price so the next pass sees what is left to buy after
            # this one's swaps -- a material that was fully covered by
            # stock on hand before might now be short, and vice versa.
            current_line_items, _total = _ic.price_materials(
                current_requirements, hub_name, character_id=character_id,
                location_id=build_location_id, hub_caches=hub_caches,
                reserved_by_type=reserved_by_type)
    finally:
        conn.close()

    if not substitutions:
        notes.append(
            "Nothing was cheaper to build than to buy by the margin you've set -- "
            "either you don't have the blueprint at this station, or buying it wins.")
    return current_requirements, substitutions, notes


def rebuild_requirements(requirements, swaps):
    """
    Take what is being built off each swapped material and fold its
    ingredients in, merged by type_id.

    What he ALREADY HOLDS of it stays on the list. The line used to be
    removed entirely, on the reasoning that "the stock you already hold is
    still counted by the pricing pass that follows" -- but that pass only
    counts stock against lines it is given. So for a build needing 100
    with 40 in the hangar, the 40 cost nothing in the total, and the next
    line of the Build Plan was told the same 40 were free (2026-12-22).
    """
    building = {s["type_id"]: s["qty_needed"] for s in swaps}
    merged = {}
    for r in requirements:
        held = r["quantity"] - building.get(r["type_id"], 0)
        if held <= 0:
            continue
        merged[r["type_id"]] = r = dict(r)
        if r["type_id"] in building:
            r["quantity"] = r["base_quantity"] = held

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
