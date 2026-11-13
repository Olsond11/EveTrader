"""
build_economics.py -- "is this still worth building, today?"

the maintainer, 2026-10-26: "For the build plan. I want it to calculate the
current cost to see if they are profitable before adding them to the
plan. If they are a top selling and are currently unprofitable, show
info on the loss."

The Build Plan page priced nothing. The running-low panel recommended a
batch from how fast something sells and what it EARNED over the last
ninety days -- both historical -- and never asked whether building it
tonight makes money. The better a line used to be, the more insistently
it got suggested, because the 90-day earnings that qualified it are
exactly the history a recent price move has invalidated.

WHY THIS ISN'T scan_manufacturing_opportunities

That scanner computes the same economics and cannot be reused here, for
one structural reason: its unit is an OWNED BLUEPRINT and this one's is
a PRODUCT. It iterates owned blueprints, so the restock case -- "I sold
out and have no copies left" -- is exactly the case it has nothing to
say about. It also SKIPS rather than reports (no order book, illiquid,
unpriceable material, unpriceable invention), which is right for a
ranked table and wrong here: on the Build Plan an item that vanishes
from a profitability check reads as one that passed it.

So this is product-shaped and never silent, and it reuses that
scanner's COSTING -- price_materials, estimate_install_cost,
get_invention_amortization, get_sell_fee_rate -- rather than growing a
second copy of the margin arithmetic. Two copies of a calculation in
this project have drifted already; see restock_scope's note.

THE HEADLINE IS REPLACEMENT COST (decision 1)

Materials are priced twice: at what they would cost to buy today
(ignore_holdings=True) and at what he actually paid. The first is the
decision number, because every unit built has to be replaced at today's
price to keep selling, and judging a line on minerals bought cheap
months ago is how a line stops being viable while still looking
profitable. The second is shown underneath, because "I already own the
minerals" is sometimes the correct reason to build something marginal.

FEES ARE IN FROM THE FIRST VERSION. A pre-fee margin reads as profit and
isn't.
"""

from . import pricing as _pricing
from .costing import get_invention_amortization
from .pricing import estimate_install_cost
from .skills import get_material_requirements
from .constants import HUB_SYSTEM_IDS


def _blueprint_for_product(cur, product_type_id):
    cur.execute("SELECT blueprint_type_id, quantity FROM sde_blueprint_products "
                "WHERE product_type_id = ? AND activity_id = 1", (product_type_id,))
    return cur.fetchone()


def _product_sell_price(hub_caches, hub_name, product_type_id, allow_live=False):
    """
    (price, reason) -- the cheapest sell order for this product at
    hub_name's own trade-hub station, or None with the reason why.

    Station-only, not region-wide, for the reason
    scan_manufacturing_opportunities gives: "liquid" is a region signal,
    but the number used as revenue has to be what it actually sells for
    where he would list it.

    allow_live mirrors price_materials' own two modes: with the shared
    snapshot cold, fetch this one item's order book directly rather than
    reporting no data. Off by default, because the caller -- not this
    function -- is the one that knows whether spending ESI calls is
    wanted right now.
    """
    if hub_caches is None and allow_live:
        import market_browser
        try:
            live = market_browser.get_item_order_book(product_type_id, hub_name)
        except Exception:
            return None, f"couldn't fetch a price for this item at {hub_name}"
        entry = {"liquid": True, "sell": (live or {}).get("sell_orders") or []}
    else:
        entry = (hub_caches.get(hub_name) or {}).get(product_type_id) if hub_caches else None
    if not entry:
        return None, "no market data for this item at " + hub_name
    orders = _pricing._sell_orders_at_hub_station(entry.get("sell") or [], hub_name)
    if not orders:
        return None, f"nothing listed for sale at {hub_name} right now"
    price = min(o["price"] for o in orders)
    if not entry.get("liquid"):
        # NOT a skip. An illiquid item still has a price; what it lacks
        # is confidence, and saying so is more use than saying nothing.
        return price, None
    return price, None


def _cost_driver(material_lines, build_cost, hub_name):
    """
    The one material behind the number, as a sentence.

    The maintainer, 2026-10-26: "Name the material that moved." An underwater line
    is almost never underwater across the board -- it is one input that
    has run away -- and "-41%" tells him how to feel where "Isogen is 78%
    of the build cost, and up 40% in a week" tells him what to do, and
    whether to wait it out rather than abandon the line.

    TWO CLAIMS, AND ONLY ONE OF THEM IS ALWAYS AVAILABLE.

    The SHARE is always computable: it is this pass's own line costs.
    The MOVE needs price history, which the app stores per (region, item)
    only for things the Trends page has synced -- so for most materials
    there is none. peek_history is used rather than get_history because
    it never fetches: this runs while pricing a whole page and must not
    become the thing that triggers a cold sync.

    So the share is stated whenever there is a dominant material, and the
    move is added only when real history backs it. Claiming "up 40%"
    off a comparison the data can't support would be worse than saying
    nothing, because it invites him to wait out a spike that isn't there.
    """
    if not material_lines or build_cost <= 0:
        return None
    biggest = max(material_lines, key=lambda m: m.get("line_cost") or 0)
    line_cost = biggest.get("line_cost") or 0
    if line_cost <= 0:
        return None
    share = line_cost / build_cost
    # Below a third it isn't "the" driver, it is just the biggest of
    # several, and naming it would point him at the wrong thing.
    if share < 0.34:
        return None

    out = {
        "type_id": biggest.get("type_id"),
        "name": biggest.get("name") or f"type_id {biggest.get('type_id')}",
        "line_cost": line_cost,
        "share": share,
        "change_pct": None,
        "change_days": None,
    }

    try:
        import market_history
        import market_universe
        region_id = market_universe.HUBS.get(hub_name)
        history = market_history.peek_history(region_id, out["type_id"], days=8) \
            if region_id else None
    except Exception:
        history = None
    if history and len(history) >= 2:
        recent = history[-1].get("average_price")
        earlier = history[0].get("average_price")
        if recent and earlier and earlier > 0:
            out["change_pct"] = (recent - earlier) / earlier * 100
            out["change_days"] = len(history) - 1
    return out


def product_build_economics(cur, product_type_id, hub_name, runs=1,
                            material_efficiency=0, hub_caches=None,
                            character_id=None, location_id=None,
                            system_id=None, allow_live=False):
    """
    What one batch of this product costs to build and what it would sell
    for, today.

    Returns a dict that ALWAYS carries `priced`. When False, `reason`
    says what stopped it in words a person can act on -- never an empty
    result and never a silently-zeroed cost, because a missing figure on
    this page will be read as a pass.

    When True:
      sell_price          per unit, at hub_name's own station
      units               what `runs` actually produces
      revenue_net         after broker fee and sales tax
      material_cost       REPLACEMENT -- today's market, hangar ignored
      material_cost_basis what he actually paid, where he holds stock
      install_cost, invention_cost, build_cost, build_cost_basis
      margin, margin_pct          the headline, on replacement cost
      margin_basis, margin_basis_pct
      breakeven_price     per unit, fees included
      material_lines      per-material costs, so a caller can name the
                          one that moved
    """
    blueprint = _blueprint_for_product(cur, product_type_id)
    if blueprint is None:
        return {"priced": False, "reason": "no manufacturing recipe for this item"}
    blueprint_type_id, per_run = blueprint
    per_run = per_run or 1
    runs = max(1, int(runs or 1))
    units = runs * per_run

    sell_price, reason = _product_sell_price(
        hub_caches, hub_name, product_type_id, allow_live=allow_live)
    if sell_price is None:
        return {"priced": False, "reason": reason}

    # None means "live-fetch what you need"; {} means "snapshot mode,
    # and the snapshot has nothing" -- which price_materials reports as
    # unavailable rather than going to ESI behind the caller's back.
    material_caches = hub_caches if hub_caches is not None else (
        None if allow_live else {})

    requirements = get_material_requirements(
        blueprint_type_id, runs, material_efficiency)
    if not requirements:
        return {"priced": False, "reason": "no materials known for this blueprint"}

    # Replacement cost: the headline. See the module docstring.
    material_lines, material_cost = _pricing.price_materials(
        requirements, hub_name, hub_caches=material_caches, character_id=character_id,
        location_id=location_id, ignore_holdings=True)
    unpriceable = [m for m in material_lines if m.get("market_unavailable")]
    if unpriceable:
        # Named, not counted. "One material can't be priced" is a shrug;
        # "Isogen can't be priced at Jita" is something he can check.
        names = ", ".join(str(m.get("name") or m.get("type_id")) for m in unpriceable[:3])
        more = f" (+{len(unpriceable) - 3} more)" if len(unpriceable) > 3 else ""
        return {"priced": False,
                "reason": f"no price for {names}{more} at {hub_name}"}

    # ...and what he actually paid, for the second line.
    _basis_lines, material_cost_basis = _pricing.price_materials(
        requirements, hub_name, hub_caches=material_caches, character_id=character_id,
        location_id=location_id)

    if system_id is None:
        system_id = HUB_SYSTEM_IDS.get(hub_name)
    install = estimate_install_cost(blueprint_type_id, runs, system_id)
    if install is None:
        return {"priced": False, "reason": "job install cost can't be estimated here"}
    install_cost = install["total"]

    # T2: charge for the invention that produced the copy (decision 3).
    # cost_per_expected_success is the only honest way to price a 34%
    # chance; treating copies as free makes every T2 line look good, and
    # T2 is most of what he builds.
    invention_cost = 0.0
    amortization = get_invention_amortization(
        blueprint_type_id, hub_name, system_id, hub_caches=material_caches,
        character_id=character_id)
    if amortization is not None:
        if amortization.get("invention_cost_is_unknown"):
            return {"priced": False,
                    "reason": "invention cost for this T2 blueprint can't be priced"}
        if any(m.get("market_unavailable")
               for m in amortization.get("material_line_items") or []):
            return {"priced": False,
                    "reason": "an invention material can't be priced at " + hub_name}
        invention_cost = (amortization.get("cost_per_run") or 0.0) * runs

    build_cost = material_cost + install_cost + invention_cost
    build_cost_basis = material_cost_basis + install_cost + invention_cost
    if build_cost <= 0:
        return {"priced": False, "reason": "build cost came out as zero"}

    fee_rate, sales_tax, broker_fee, fee_source = _pricing.get_sell_fee_rate(location_id)
    revenue_net = sell_price * units * (1 - fee_rate)
    margin = revenue_net - build_cost
    margin_basis = revenue_net - build_cost_basis
    # What he would have to sell at, per unit, to come out level after
    # fees. More actionable than a percentage: "-21%" is a mood, "you'd
    # need 1.24M and it's going for 980k" is a decision.
    breakeven_price = build_cost / (units * (1 - fee_rate)) if fee_rate < 1 else None

    return {
        "priced": True,
        "reason": None,
        "product_type_id": product_type_id,
        "blueprint_type_id": blueprint_type_id,
        "hub_name": hub_name,
        "runs": runs,
        "units": units,
        "sell_price": sell_price,
        "fee_rate": fee_rate,
        "sales_tax_rate": sales_tax,
        "broker_fee_rate": broker_fee,
        "fee_source": fee_source,
        "revenue_net": revenue_net,
        "material_cost": material_cost,
        "material_cost_basis": material_cost_basis,
        "install_cost": install_cost,
        "invention_cost": invention_cost,
        "is_invented": amortization is not None,
        "build_cost": build_cost,
        "build_cost_basis": build_cost_basis,
        "margin": margin,
        "margin_pct": margin / build_cost * 100,
        "margin_basis": margin_basis,
        "margin_basis_pct": margin_basis / build_cost_basis * 100 if build_cost_basis else None,
        "breakeven_price": breakeven_price,
        "underwater": margin < 0,
        # Whether what he paid is far below what replacing it costs --
        # the exact situation where a line looks healthy and isn't.
        "basis_below_replacement": (material_cost_basis < material_cost * 0.9
                                    if material_cost else False),
        "material_lines": material_lines,
        "per_unit_margin": margin / units if units else None,
        # The single material carrying this build's cost, named -- see
        # _cost_driver. Kept in the cached payload (unlike material_lines
        # itself) because it is one small dict and it is the whole point
        # of showing a loss rather than just reporting one.
        "cost_driver": _cost_driver(material_lines, build_cost, hub_name),
    }


def economics_for_products(product_type_ids, hub_name, me_by_product=None,
                           max_age_seconds=600, allow_live=False,
                           character_id=None):
    """
    {product_type_id: economics} for a whole page's worth of products,
    refreshed when that is cheap and left alone when it isn't.

    THE POLICY (BUILD_PROFITABILITY_PLAN.md, decision 5, settled with
    the maintainer on 2026-10-26):

      * read what is already cached, with its age;
      * anything older than max_age_seconds is recomputed IF the shared
        5-hub snapshot happens to be warm, because then it costs
        nothing;
      * if the snapshot is cold, nothing is fetched unless the caller
        passes allow_live -- which is what the "price now" button does.

    So opening the Build Plan never spends ESI calls by itself. It shows
    the last answer and how old it is, and going to the market is
    something he asks for. The alternative -- pricing on every render --
    would put 50-75 live fetches behind a page he opens constantly.

    Priced at ONE RUN each, which is what makes the answers comparable
    across items and stable enough to cache; a batch figure is this
    multiplied by its units, since install and invention costs both
    scale per run.
    """
    import db
    import station_trading

    ids = [int(t) for t in dict.fromkeys(product_type_ids or [])]
    if not ids:
        return {}
    me_by_product = me_by_product or {}

    cached = db.get_build_economics(ids, hub_name)
    stale = [t for t in ids
             if t not in cached or cached[t].get("age_seconds", 0) > max_age_seconds]
    if not stale:
        return cached

    hub_caches = station_trading.peek_full_hub_caches()
    if hub_caches is None and not allow_live:
        # Cold snapshot and nobody asked to pay. Hand back what is known,
        # ages included, and let the page say so.
        return cached

    conn = db.get_connection()
    cur = conn.cursor()
    try:
        for product_type_id in stale:
            try:
                economics = product_build_economics(
                    cur, product_type_id, hub_name, runs=1,
                    material_efficiency=me_by_product.get(product_type_id, 0),
                    hub_caches=hub_caches, character_id=character_id,
                    allow_live=allow_live)
            except Exception as exc:
                # ONE PRODUCT MUST NOT TAKE THE PAGE DOWN. This runs over
                # every line of the Build Plan and every running-low
                # suggestion; a single odd recipe, a missing SDE row or a
                # network blip would otherwise 500 the page he opens most.
                #
                # A catch-all here is deliberate and is NOT the silent
                # kind that hid a NameError in _step_materials: the
                # failure is stored and rendered, with the exception's
                # own words, so a real bug announces itself on the page
                # instead of showing up as a suspiciously missing row.
                economics = {
                    "priced": False,
                    "reason": f"pricing failed: {type(exc).__name__}: {exc}",
                }
            db.save_build_economics(product_type_id, hub_name, economics)
    finally:
        conn.close()
    return db.get_build_economics(ids, hub_name)
