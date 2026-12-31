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

from datetime import date

import market_universe

from . import decryptors as _decryptors
from . import pricing as _pricing
from . import substitution as _substitution
from .costing import _find_inventor_blueprint_type_id, get_invention_amortization
from .pricing import estimate_install_cost
from .skills import get_invention_probability, get_material_requirements
from .constants import HUB_SYSTEM_IDS


def _blueprint_for_product(cur, product_type_id):
    cur.execute("SELECT blueprint_type_id, quantity FROM sde_blueprint_products "
                "WHERE product_type_id = ? AND activity_id = 1", (product_type_id,))
    return cur.fetchone()


def _product_sell_price(hub_caches, hub_name, product_type_id, allow_live=False):
    """
    (price, reason, asking) -- what this product sells for at hub_name's
    own trade-hub station, or None with the reason why. asking as
    pricing.sale_price has it.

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
        except market_browser.RateLimited:
            # NOT a fact about the item. The old wording ("couldn't fetch a
            # price for this item") invited exactly the wrong conclusion
            # when the real answer was "ask again in a minute".
            return None, ("ESI's market-orders rate limit refused this -- "
                          "about request volume, not this item"), None
        except Exception as exc:
            _pricing._report_failed_lookups({product_type_id: exc}, 1, hub_name)
            return None, f"couldn't fetch a price for this item at {hub_name}", None
        entry = {"liquid": True, "sell": (live or {}).get("sell_orders") or []}
    else:
        entry = (hub_caches.get(hub_name) or {}).get(product_type_id) if hub_caches else None
    if not entry:
        return None, "no market data for this item at " + hub_name, None
    # A thin market is NOT a skip. An illiquid item still has a price; what
    # it lacks is confidence.
    price, asking = _pricing.sale_price(entry.get("sell"), hub_name, product_type_id)
    if price is None:
        return None, f"nothing listed for sale at {hub_name} right now", None
    return price, None, asking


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
        region_id = market_universe.HUBS.get(hub_name)
        history = market_history.peek_history(region_id, out["type_id"], days=8) \
            if region_id else None
    except Exception:
        history = None
    if history and len(history) >= 2:
        # "average", which is what market_history calls it. This asked for
        # "average_price", the name of the database column, got None every
        # time, and so never once showed a change (found 2026-12-22).
        recent = history[-1].get("average")
        earlier = history[0].get("average")
        if recent and earlier and earlier > 0:
            out["change_pct"] = (recent - earlier) / earlier * 100
            out["change_days"] = (date.fromisoformat(history[-1]["date"])
                                  - date.fromisoformat(history[0]["date"])).days
    return out


def product_build_economics(cur, product_type_id, hub_name, runs=1,
                            material_efficiency=0, hub_caches=None,
                            character_id=None, location_id=None,
                            system_id=None, allow_live=False, decryptor_key=None,
                            sell_hub=None):
    """
    What one batch of this product costs to build and what it would sell
    for, today. location_id is the station it is built at: whose hangar
    counts for the second figure, which blueprints he has to hand, and what
    a job costs. decryptor_key is the one it is to be invented with. sell_hub is
    where it is sold when that isn't hub_name, which is always where the
    materials are bought.

    Returns a dict that ALWAYS carries `priced`. When False, `reason`
    says what stopped it in words a person can act on -- never an empty
    result and never a silently-zeroed cost, because a missing figure on
    this page will be read as a pass. Either way it has home_price: what one
    sells for at hub_name itself, or None when nobody has any up there.

    When True:
      sell_price          per unit, at the station of "sold_at", the hub
      asking_price        what the lowest order there asks, when that is more
                          than people pay and so isn't sell_price
      none_for_sale       names of what goes into it that nobody is selling at
                          hub_name now. Each counts at what people have lately
                          paid for it there (pricing.price_materials)
      units               what `runs` actually produces
      revenue_net         after broker fee, sales tax and repricing
      at_normal           pricing.at_normal_price: None unless the price is
                          unusually high
      material_cost       REPLACEMENT -- today's market, hangar ignored
      material_cost_basis what he actually paid, where he holds stock
      install_cost, invention_cost, build_cost, build_cost_basis
      built_parts         the T1 item and the components in it that are built
                          and not bought. Their jobs are in install_cost.
      made_in_batches     names of the parts counted at their share of a run
      margin, margin_pct          the headline, on replacement cost
      margin_basis, margin_basis_pct
      breakeven_price     per unit, fees and repricing included
      material_lines      per-material costs, so a caller can name the
                          one that moved
    """
    blueprint = _blueprint_for_product(cur, product_type_id)
    if blueprint is None:
        return {"priced": False, "reason": "no manufacturing recipe for this item", "home_price": None}
    blueprint_type_id, per_run = blueprint
    per_run = per_run or 1
    runs = max(1, int(runs or 1))
    units = runs * per_run

    sold_at = sell_hub or hub_name
    sell_price, reason, asking_price = _product_sell_price(
        hub_caches, sold_at, product_type_id, allow_live=allow_live)
    # The maintainer, 2026-12-27: "I like that it is giving me the best hub to sell at,
    # but I would also like to see the selected hub price."
    home_price = sell_price if sold_at == hub_name else _product_sell_price(
        hub_caches, hub_name, product_type_id, allow_live=allow_live)[0]
    cannot = lambda why: {"priced": False, "reason": why, "home_price": home_price}
    if sell_price is None:
        return cannot(reason)

    # None means "live-fetch what you need"; {} means "snapshot mode,
    # and the snapshot has nothing" -- which price_materials reports as
    # unavailable rather than going to ESI behind the caller's back.
    material_caches = hub_caches if hub_caches is not None else (
        None if allow_live else {})

    requirements = get_material_requirements(
        blueprint_type_id, runs, material_efficiency)
    if not requirements:
        return cannot("no materials known for this blueprint")

    # Where the JOB runs, which is not where the item is sold. This used to
    # be the hub's system whatever the caller knew: Dodixie, at an index of
    # 7.76%, for everything he builds at Aufay, at 3.49% (2026-12-24).
    system_id = (system_id or _pricing._get_blueprint_system_id(location_id)
                 or HUB_SYSTEM_IDS.get(hub_name))
    # The T1 item in a T2 one and its R.A.M., which he makes himself.
    part_blueprints = _substitution.part_blueprints([blueprint_type_id], location_id, character_id)

    # Replacement cost: the headline. See the module docstring.
    material_lines, material_cost, built_parts = _substitution.price_with_parts_built(
        requirements, hub_name, part_blueprints, system_id, hub_caches=material_caches,
        character_id=character_id, location_id=location_id, ignore_holdings=True)
    unpriceable = [m for m in material_lines if _pricing.unpriced([m])]
    if unpriceable:
        # Named, not counted. "One material can't be priced" is a shrug;
        # "Isogen can't be priced at Jita" is something he can check.
        names = ", ".join(str(m.get("name") or m.get("type_id")) for m in unpriceable[:3])
        more = f" (+{len(unpriceable) - 3} more)" if len(unpriceable) > 3 else ""
        if any(m.get("market_lookup_failed") for m in unpriceable):
            # Not looked at, which is not the same as not for sale.
            return cannot(f"couldn't look up {names}{more} at {hub_name}; try again in a few minutes")
        return cannot(f"nobody is selling {names}{more} at {hub_name}, and the app doesn't know what people usually pay")

    # ...and what he actually paid, for the second line.
    _basis_lines, material_cost_basis, built_basis = _substitution.price_with_parts_built(
        requirements, hub_name, part_blueprints, system_id, hub_caches=material_caches,
        character_id=character_id, location_id=location_id)

    install = estimate_install_cost(blueprint_type_id, runs, system_id)
    if install is None:
        return cannot("job install cost can't be estimated here")
    install_cost = install["total"] + sum(p["install_cost"] for p in built_parts)
    install_cost_basis = install["total"] + sum(p["install_cost"] for p in built_basis)

    # T2: charge for the invention that produced the copy (decision 3).
    # cost_per_expected_success is the only honest way to price a 34%
    # chance; treating copies as free makes every T2 line look good, and
    # T2 is most of what he builds.
    invention_cost = 0.0
    amortization = get_invention_amortization(
        blueprint_type_id, hub_name, system_id, hub_caches=material_caches,
        **({"decryptor_key": decryptor_key} if decryptor_key else {}),
        character_id=character_id)
    if amortization is not None:
        if amortization.get("invention_cost_is_unknown"):
            return cannot("invention cost for this T2 blueprint can't be priced")
        if _pricing.unpriced(amortization.get("material_line_items") or []):
            return cannot("an invention material can't be priced at " + hub_name)
        invention_cost = (amortization.get("cost_per_run") or 0.0) * runs

    build_cost = material_cost + install_cost + invention_cost
    build_cost_basis = material_cost_basis + install_cost_basis + invention_cost
    if build_cost <= 0:
        return cannot("build cost came out as zero")

    # Where it is sold: sell_price is at the hub's own station.
    fee_rate, sales_tax, broker_fee, fee_source = _pricing.get_sell_fee_rate(
        market_universe.HUB_STATIONS.get(sold_at))
    # What keeping the order the cheapest usually costs him (2026-12-25).
    import standing_orders      # it imports this package
    repricing = units * standing_orders.repricing_at(sold_at, product_type_id, sell_price, units)
    kept = 1 - fee_rate - repricing / (sell_price * units)
    revenue_net = sell_price * units * kept
    margin = revenue_net - build_cost
    margin_basis = revenue_net - build_cost_basis
    # What he would have to sell at, per unit, to come out level after
    # fees. More actionable than a percentage: "-21%" is a mood, "you'd
    # need 1.24M and it's going for 980k" is a decision.
    breakeven_price = build_cost / (units * kept) if kept > 0 else None

    return {
        "priced": True,
        "reason": None,
        "product_type_id": product_type_id,
        "blueprint_type_id": blueprint_type_id,
        "hub_name": hub_name,
        "sold_at": sold_at,
        "runs": runs,
        "units": units,
        "sell_price": sell_price,
        "asking_price": asking_price,
        "home_price": home_price,
        "none_for_sale": [m["name"] for m in material_lines + ((amortization or {}).get("material_line_items") or [])
                          if m.get("market_unavailable")],
        "fee_rate": fee_rate,
        "sales_tax_rate": sales_tax,
        "broker_fee_rate": broker_fee,
        "fee_source": fee_source,
        "repricing": repricing,
        "at_normal": _pricing.at_normal_price(sold_at, product_type_id, sell_price, units, build_cost, kept),
        "revenue_net": revenue_net,
        "material_cost": material_cost,
        "material_cost_basis": material_cost_basis,
        "install_cost": install_cost,
        # Kept in the cached payload, so without their long lists of minerals.
        "built_parts": [{k: v for k, v in part.items() if k != "requirements"} for part in built_parts],
        "made_in_batches": [m["name"] for m in material_lines if m.get("from_batches_of")],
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


def decryptor_orders(hub_name):
    """
    What is for sale of each decryptor at one hub, asked for one by one: for
    best_decryptor, without the shared snapshot. None when one couldn't be asked.
    """
    import market_browser
    try:
        return {d["type_id"]: {"sell": (market_browser.get_item_order_book(d["type_id"], hub_name) or {}).get("sell_orders") or []}
                for d in _decryptors.DECRYPTORS.values()}
    except Exception as exc:
        _pricing._report_failed_lookups({"decryptors": exc}, 1, hub_name)
        return None


def best_decryptor(cur, product_type_id, hub_name, hub_caches=None, location_id=None, sell_hub=None, orders=None):
    """
    (known, key): the decryptor worth its price for inventing this product, or
    None for none. known is False when that can't be told now, because there are
    no prices or something that goes into it has none.

    Which one, and when it is worth it, is decryptors', as on Potential
    inventions: that guesses the best and has the last word once it is priced
    in full. With no hub_caches everything is asked for live, except the
    decryptors: orders are decryptor_orders' then. What each comes to is product_build_economics', like every other
    figure on the Build Plan, over all the runs of one invented copy.
    """
    import db

    blueprint = _blueprint_for_product(cur, product_type_id)
    inventor = blueprint and _find_inventor_blueprint_type_id(blueprint[0])
    if inventor is None:
        return True, None

    def priced(key):
        like = get_invention_probability(inventor, db.get_primary_character_id(), **({"decryptor_key": key} if key else {}))
        if not like or not like.get("chance") or not like.get("final_runs"):
            return None, None
        found = product_build_economics(
            cur, product_type_id, hub_name, runs=like["final_runs"], material_efficiency=like["final_me"],
            hub_caches=hub_caches, location_id=location_id, allow_live=hub_caches is None, decryptor_key=key, sell_hub=sell_hub)
        return like, found if found["priced"] else None

    like, without = priced(None)
    orders = orders if hub_caches is None else hub_caches.get(hub_name)
    if without is None or not orders:
        return False, None
    runs = without["runs"]
    key = _decryptors.best_guess(
        orders, hub_name, like["chance"], runs, without["invention_cost"] * like["chance"],
        without["material_cost"] / runs, without["install_cost"] / runs, without["revenue_net"] / runs)
    with_it = priced(key)[1] if key else None
    return True, key if with_it and _decryptors.is_better(with_it["per_unit_margin"], without["per_unit_margin"]) else None


def economics_for_products(product_type_ids, hub_name, me_by_product=None,
                           max_age_seconds=600, allow_live=False,
                           character_id=None, location_by_product=None, decryptor_by_product=None,
                           sell_hub_by_product=None):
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

    location_by_product is {product_type_id: the station it is built at},
    decryptor_by_product the one each is to be invented with, if any, and
    sell_hub_by_product the hub each is made for, when that isn't hub_name.
    """
    import db
    import station_trading

    ids = [int(t) for t in dict.fromkeys(product_type_ids or [])]
    if not ids:
        return {}
    me_by_product = me_by_product or {}
    location_by_product = location_by_product or {}
    decryptor_by_product = decryptor_by_product or {}
    sell_hub_by_product = sell_hub_by_product or {}

    cached = db.get_build_economics(ids, hub_name)
    stale = [t for t in ids
             if t not in cached or cached[t].get("age_seconds", 0) > max_age_seconds
             # worked out for another station than the one it is planned at now
             or cached[t].get("location_id") != location_by_product.get(t)
             # or for another decryptor
             or cached[t].get("decryptor") != decryptor_by_product.get(t)
             # or to be sold at another hub
             or cached[t].get("sell_hub") != sell_hub_by_product.get(t)]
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
                    location_id=location_by_product.get(product_type_id),
                    decryptor_key=decryptor_by_product.get(product_type_id),
                    sell_hub=sell_hub_by_product.get(product_type_id),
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
                    "home_price": None,
                }
            economics["location_id"] = location_by_product.get(product_type_id)
            economics["decryptor"] = decryptor_by_product.get(product_type_id)
            economics["sell_hub"] = sell_hub_by_product.get(product_type_id)
            db.save_build_economics(product_type_id, hub_name, economics)
    finally:
        conn.close()
    return db.get_build_economics(ids, hub_name)
