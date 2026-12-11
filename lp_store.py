"""
lp_store.py -- "which loyalty-point offer is actually worth buying?"

the maintainer, 2026-11-26: "I have enough points to buy more of these, but I have
no way to compare which would be more profitable overall." The two
blueprints in question -- Dominix Navy Issue, Vexor Navy Issue -- came
from NPC loyalty-point stores, which is the only way to get them; there
is no BPO to copy.

THE METRIC IS ISK PER LP, NOT MARGIN. Margin ranks by how efficiently
ISK is used, and ISK is not what is scarce here. A 40% margin item
costing 50,000 LP can easily be a worse use of a loyalty balance than a
12% margin item costing 3,000 LP. Everything below exists to produce one
honest number: ISK of profit per loyalty point spent.

WHERE THE DATA COMES FROM, and why it is split between two sources:

  * OFFERS come from ESI's /loyalty/stores/{corporation_id}/offers/ --
    public, no scope, no login, refreshed daily. Authoritative.
  * The LIST OF CORPORATIONS that have a store comes from Fuzzwork,
    because ESI has no endpoint for it at all: /loyalty/stores/ needs a
    corporation id you must already know. It is fetched once and stored,
    so the feature keeps working when that site doesn't, and nothing
    load-bearing depends on a third party.

Fuzzwork also publishes its own ISK/LP figures, and they are
deliberately NOT used. It states its assumptions plainly -- prices are
"a simulated 5% buy from the Jita market" and blueprints assume
"production efficiency 5" -- while this app knows the real hub, the real
ME and the real fee rates. Importing their number would put two
different answers to the same question on the same screen, and the worse
one would be the one on display.

WHAT ESI WILL NOT TELL US. An offer gives type_id, quantity, lp_cost,
isk_cost and required_items -- but NOT how many runs a blueprint copy
grants, nor its ME. Fuzzwork doesn't have it either, which is good
evidence CCP simply doesn't publish it. So those two figures come from
the user's own blueprint_acquisition_costs record, and an offer without
one is listed as UNRANKABLE rather than assumed to be a 1-run copy.
Guessing there would be the difference between a good buy and a bad one.
"""
import requests

import db
import esi_client
import industry_calculator as _ic
import market_universe as _market_universe
import public_contracts
import standing_orders
import station_trading
from db import get_connection
from industry_calculator import MANUFACTURING_ACTIVITY_ID
from industry_calculator.build_economics import _product_sell_price
import app_identity as _app_identity

FUZZWORK_CORPORATIONS_URL = "https://www.fuzzwork.co.uk/lpstore/api.php?list=corporations"

# Fuzzwork caches its own responses for an hour and states no rate
# limit; this is a once-in-a-while call either way, so the timeout is
# the only thing worth setting.
FUZZWORK_TIMEOUT = 20


def sync_corporations():
    """
    Fetch and store the list of NPC corporations that run LP stores.

    Returns the number stored. Raises on a network or parse failure
    rather than returning an empty list -- "the fetch failed" and "there
    are no corporations" need different responses from the caller, and
    collapsing them into 0 would silently blank a working list.
    """
    # Identified for the same reason the ESI calls are (app_identity):
    # Fuzzwork is one person's community site doing this as a favour, and
    # an unidentified scraper is the thing most likely to get blocked.
    resp = requests.get(FUZZWORK_CORPORATIONS_URL, timeout=FUZZWORK_TIMEOUT,
                        headers=_app_identity.request_headers())
    resp.raise_for_status()
    payload = resp.json()
    rows = []
    for entry in payload:
        try:
            rows.append({"corporation_id": int(entry["corporationID"]),
                         "name": str(entry["Corporation"])})
        except (KeyError, TypeError, ValueError):
            # One malformed entry shouldn't cost the other 180.
            continue
    if not rows:
        raise ValueError("the corporation list came back empty or unreadable")
    return db.store_lp_corporations(rows)


def _required_item_cost(required_items, hub_name, hub_caches, character_id):
    """
    (cost, unpriceable_names) for the items an offer demands alongside
    LP and ISK.

    Priced the same way build materials are, so a tag or a hull you have
    to hand over is valued consistently with everything else. Anything
    that can't be priced is NAMED and returned, not silently skipped --
    an offer whose true cost is partly unknown must not be ranked as if
    that part were free.
    """
    if not required_items:
        return 0.0, []
    requirements = []
    for item in required_items:
        try:
            requirements.append({"type_id": int(item["type_id"]),
                                 "name": None,
                                 "quantity": int(item["quantity"]),
                                 "base_quantity": int(item["quantity"])})
        except (KeyError, TypeError, ValueError):
            continue
    if not requirements:
        return 0.0, []
    line_items, total = _ic.price_materials(
        requirements, hub_name, hub_caches=hub_caches, character_id=character_id)
    unpriceable = [li.get("name") or f"type_id {li['type_id']}"
                   for li in line_items if li.get("market_unavailable")]
    return total, unpriceable


def _blueprint_product(cur, blueprint_type_id):
    """
    (product_type_id, product_name, qty_per_run) for a blueprint, or
    None if it has no imported manufacturing recipe -- which is how an
    offer for an implant or a skill book is told apart from one for
    something buildable.
    """
    row = cur.execute("""
        SELECT sbp.product_type_id, items.name, sbp.quantity
        FROM sde_blueprint_products sbp
        LEFT JOIN items ON items.type_id = sbp.product_type_id
        WHERE sbp.blueprint_type_id = ? AND sbp.activity_id = ?
    """, (blueprint_type_id, MANUFACTURING_ACTIVITY_ID)).fetchone()
    if row is None:
        return None
    return {"product_type_id": row[0],
            "product_name": row[1] or f"type_id {row[0]}",
            "product_qty_per_run": row[2]}


def describe_blueprint_offers(corporation_id):
    """
    Every blueprint offer in one store with the fields that DISTINGUISH
    one offer from another, and no pricing at all.

    Why this exists. A store sells the same blueprint as several
    separate offers at different LP prices which grant different numbers
    of runs, and some of which demand items turned in alongside the LP
    (the maintainer, 2026-11-26). Before deciding how runs are stored, the
    difference between two same-named offers has to be visible.

    ESI publishes offer_id, quantity, lp_cost, isk_cost, ak_cost and
    required_items, but NOT runs. This dumps the fields it does publish,
    grouped so duplicates sit together. Deliberately prices nothing and
    touches no market data: it is a question about the store, not about
    profit, so it must not depend on a warm cache or spend ESI calls on
    order books.
    """
    offers = esi_client.fetch_loyalty_store_offers(corporation_id)
    conn = get_connection()
    cur = conn.cursor()
    rows = []
    for offer in offers:
        type_id = offer.get("type_id")
        product = _blueprint_product(cur, type_id)
        if product is None:
            continue
        name_row = cur.execute(
            "SELECT name FROM items WHERE type_id = ?", (type_id,)).fetchone()
        required = []
        for item in offer.get("required_items") or []:
            rid = item.get("type_id")
            rname_row = cur.execute(
                "SELECT name FROM items WHERE type_id = ?", (rid,)).fetchone()
            required.append({
                "type_id": rid,
                "name": (rname_row[0] if rname_row else None) or f"type_id {rid}",
                "quantity": item.get("quantity")})
        recorded = db.get_lp_offer_runs(corporation_id, offer.get("offer_id"))
        rows.append({
            "offer_id": offer.get("offer_id"),
            "type_id": type_id,
            "name": (name_row[0] if name_row else None) or f"type_id {type_id}",
            "lp_cost": offer.get("lp_cost") or 0,
            "isk_cost": offer.get("isk_cost") or 0,
            "ak_cost": offer.get("ak_cost"),
            "quantity": offer.get("quantity") or 1,
            "product_name": product["product_name"],
            "required_items": required,
            "recorded_runs": recorded["runs_per_copy"] if recorded else None,
            "recorded_me": recorded["material_efficiency"] if recorded else None})
    conn.close()
    rows.sort(key=lambda r: (r["name"], r["lp_cost"]))
    return rows


# How a ranked row is grouped once ISK per LP has been worked out.
#
# The maintainer, 2026-11-29: "A lot of these are ranked high, but they have
# virtually no sales history, I'm guessing they are mostly not used
# often and so they don't sell."
#
# He is right, and flagging was not enough. ISK per LP is computed from
# the cheapest sell order, which exists whether or not anybody ever buys
# at it -- so the offers that look best are disproportionately the ones
# nobody wants. A note beside such a row does not stop it occupying the
# top of a list that is read downwards.
#
# NOTHING IS HIDDEN AND NOTHING IS RE-SCORED. The ISK/LP figure stands
# as computed; only the grouping changes, and the group is stated. The
# three groups are ordered by what is actually known:
#
#   "trades"            -- recorded sales. Act on these.
#   "not checked"       -- no history stored for this item at all. The
#                          app has never asked, so this is ignorance,
#                          not evidence. Worth investigating, which is
#                          why it sits ABOVE the next group.
#   "no recorded sales" -- history IS stored and shows nothing moving.
#                          This is a measurement, and it says don't.
LIQUIDITY_ORDER = {"trades": 0, "not checked": 1, "no recorded sales": 2}


def _liquidity(detail):
    """Which of the three groups a row belongs in, from its volume detail."""
    if detail.get("volume"):
        return "trades"
    if detail.get("checked"):
        # Measured, and nothing moved.
        return "no recorded sales"
    return "not checked"


def _direct_resale(offer, base, hub_name, hub_caches, allow_live,
                   sell_fee_rate, region_id, character_id):
    """
    Cost an offer that ISN'T a blueprint: buy it, sell it on, keep the
    difference.

    Returns a ranked-shaped row, or the same row carrying "reason" when
    it cannot be scored. Never returns a profit figure it cannot stand
    behind.

    HOW MANY YOU GET MATTERS MORE HERE THAN ANYWHERE ELSE. Loyalty
    stores sell ammo and charges in lots -- 100, 1,000, 5,000 at a time
    -- so quantity multiplies both the proceeds and the market impact.
    Pricing 5,000 rounds at the single cheapest sell order would be
    arithmetic nobody could act on, so the traded volume comes back
    alongside the figure and the caller can see how long the lot would
    take to shift. The profit is NOT silently discounted for that: a
    guess at slippage would be a worse number than an honest one with a
    stated caveat.
    """
    type_id = base["type_id"]
    quantity = base["quantity"]

    sell_price, price_reason = _product_sell_price(
        hub_caches, hub_name, type_id, allow_live=allow_live)
    if sell_price is None:
        return {**base, "reason": price_reason or f"no sell price at {hub_name}"}

    required_cost, unpriceable = _required_item_cost(
        offer.get("required_items"), hub_name, hub_caches, character_id)
    if unpriceable:
        return {**base, "reason": "this offer also demands "
                + ", ".join(unpriceable[:3]) + ", which can't be priced here"}

    revenue = sell_price * quantity
    net_revenue = revenue * (1 - sell_fee_rate)
    total_cost = (offer.get("isk_cost") or 0) + required_cost
    profit = net_revenue - total_cost
    lp_cost = base["lp_cost"]

    # peek-only: never the thing that triggers a cold history sync, and
    # the "never checked" case is kept APART from "checked and it does
    # not sell" rather than both arriving as a bare None. See
    # _liquidity for what the ranking does with the difference.
    detail = (standing_orders.daily_volume_detail(region_id, type_id)
              if region_id is not None else {"volume": None, "checked": False,
                                             "days": 0})
    volume = detail["volume"]
    days_of_volume = (quantity / volume) if volume else None

    return {**base,
            "runs_per_copy": None,
            "material_efficiency": None,
            "units": quantity,
            "build_cost": None,
            "required_cost": required_cost,
            "revenue": revenue,
            "net_revenue": net_revenue,
            "profit": profit,
            "build_isk_per_lp": None,
            "resale_price": None,
            "resale_observations": None,
            "resale_profit": None,
            "resale_isk_per_lp": None,
            "resale_spread": None,
            "route": "sell it on",
            "best_profit": profit,
            "isk_per_lp": profit / lp_cost,
            "daily_volume": volume,
            "days_of_volume": days_of_volume,
            "liquidity": _liquidity(detail),
            "volume_days_sampled": detail["days"],
            "breakdown": {
                "sell_price": sell_price,
                "units": quantity,
                "revenue": revenue,
                "sell_fee_rate": sell_fee_rate,
                "net_revenue": net_revenue,
                "material_cost": 0.0,
                "install_cost": 0.0,
                "isk_cost": offer.get("isk_cost") or 0,
                "required_cost": required_cost,
                "total_cost": total_cost,
                "material_line_items": [],
                "resale_proceeds": None,
                "resale_cost": None,
                "resale_broker_fee_excluded": False,
            }}


def evaluate_offers(corporation_id, hub_name, character_id=None, system_id=None):
    """
    Every offer from one corporation's store, costed and ranked.

    Returns {"ranked": [...], "unrankable": [...], "skipped": int}.

    RANKED holds offers whose whole chain could be priced: the copy's
    runs and ME are recorded, every build material has a price, the
    install cost can be estimated and the product sells at this hub.
    Sorted by isk_per_lp, descending.

    UNRANKABLE holds offers that ARE blueprints but can't be scored yet,
    each with a stated reason. They are shown rather than dropped
    because "I can't price this" is useful information when deciding
    where to spend a loyalty balance -- and because an offer silently
    missing from a ranked list looks exactly like an offer that isn't
    worth buying.

    THREE ROUTES are costed, and an offer is ranked on the best of
    whichever apply to it:

      "build it"      -- a blueprint offer, manufactured and the product
                         sold at the hub.
      "sell the copy" -- a blueprint offer, the copy resold by contract.
      "sell it on"    -- anything that is NOT a blueprint: ammo,
                         implants, modules, tags. Bought with LP, ISK
                         and turn-ins, then sold on the market as-is.

    The third route was missing at first, and its absence was the most
    misleading thing on the screen. 300 of Federation Navy's ~320 offers
    are not blueprints, and in a loyalty store those are usually where
    the good ISK per LP is, precisely because nothing has to be built.
    Ranking only the blueprints meant ranking the worst corner of the
    store and reporting the winner as though it were the store's best
    offer -- when the honest answer was "nothing here is worth your
    points, and the app has not looked at the part that might be".

    SKIPPED now counts only offers that cost no LP, which cannot be
    ranked per point by definition.
    """
    offers = esi_client.fetch_loyalty_store_offers(corporation_id)

    # THE SHARED SNAPSHOT IS USED WHEN WARM AND NOT WAITED FOR WHEN COLD.
    # _STATION_HUB_CACHE is a module-level dict living in whichever
    # process built it, so a separate process -- the --lp diagnostic, for
    # one -- always sees it empty no matter how many hub scans the
    # running app has finished. An earlier version of this function
    # reported "cache cold" and gave up, which from a command line was
    # advice to go and do something that could not possibly help.
    #
    # So a cold snapshot falls back to live per-item fetches, exactly as
    # price_materials and the Build Plan page already do. That is the
    # right trade here because this runs on demand for ONE store rather
    # than across every blueprint on a page: the call count is bounded by
    # the offers whose runs are recorded, which is a handful.
    hub_caches = station_trading.peek_full_hub_caches()
    if not hub_caches or hub_name not in hub_caches:
        hub_caches, cache_cold = None, True
    else:
        cache_cold = False
    # allow_live is the mirror of that decision and must track it, or a
    # warm snapshot would still pay for live calls.
    allow_live = cache_cold

    # For traded-volume lookups. market_universe.HUBS is the canonical
    # hub-to-region map in this app; defining another one here is how
    # the two drift apart.
    region_id = _market_universe.HUBS.get(hub_name)
    if system_id is None:
        system_id = _ic.HUB_SYSTEM_IDS[hub_name]

    # Resolved ONCE, outside the loop: it reads the skills table, and
    # the rate is the same for every offer in this list.
    sell_fee_rate, _tax, _broker, _source = _ic.get_sell_fee_rate()

    # THE BENCHMARK. The maintainer, 2026-11-26: "Treat 1LP as 1000isk for
    # conversion." Without it a ranked list is unjudgeable: the first
    # live run produced a top offer at 39 ISK/LP, which looks like a win
    # because it is positive and the best of five, and is in fact about
    # 4% of what he says a loyalty point is worth. Ranking answers
    # "which of these is least bad"; only the benchmark answers "is any
    # of them worth doing", which is the question actually being asked.
    lp_isk_rate = db.get_lp_isk_rate()

    conn = get_connection()
    cur = conn.cursor()
    ranked, unrankable, skipped = [], [], 0
    for offer in offers:
        type_id = offer.get("type_id")
        lp_cost = offer.get("lp_cost") or 0
        product = _blueprint_product(cur, type_id)

        name_row = cur.execute(
            "SELECT name FROM items WHERE type_id = ?", (type_id,)).fetchone()
        name = (name_row[0] if name_row else None) or f"type_id {type_id}"
        base = {"offer_id": offer.get("offer_id"), "type_id": type_id,
                "name": name, "lp_cost": lp_cost,
                "isk_cost": offer.get("isk_cost") or 0,
                "quantity": offer.get("quantity") or 1,
                "product_name": (product["product_name"] if product else name)}

        if not lp_cost:
            # Dividing by it is the whole point of this screen.
            skipped += 1
            unrankable.append({**base, "reason": "the offer costs no LP, so ISK per LP is meaningless"})
            continue

        if product is None:
            # NOT A BLUEPRINT: ammo, implants, modules, tags. Bought and
            # sold on as-is, which makes it the simplest route of the
            # three -- no runs to record, no ME, no build chain -- and
            # usually the most profitable part of a loyalty store.
            row = _direct_resale(offer, base, hub_name, hub_caches, allow_live,
                                 sell_fee_rate, region_id, character_id)
            if row.get("reason"):
                unrankable.append(row)
            else:
                ranked.append(row)
            continue

        # PER OFFER, and deliberately with NO fallback to
        # blueprint_acquisition_costs. The maintainer, 2026-11-26: offers for the
        # same blueprint "would have different run counts". Federation
        # Navy sells the Comet blueprint at 30,000 and at 50,000 LP, so
        # reading runs from a per-BLUEPRINT record would apply one
        # offer's run count to the other and misprice it -- while
        # producing a ranking that looks exactly as trustworthy as a
        # correct one. Unrecorded is reported; it is never inferred from
        # a sibling offer.
        offer_record = db.get_lp_offer_runs(corporation_id, offer.get("offer_id"))
        if offer_record is None:
            unrankable.append({**base, "reason":
                               "runs aren't recorded for this offer -- ESI doesn't publish "
                               "them. Check the offer in game, then: "
                               f"--lp-runs {corporation_id} {offer.get('offer_id')} "
                               "<runs> [ME]"})
            continue

        runs = offer_record["runs_per_copy"]
        me = offer_record["material_efficiency"]
        build = _ic.cost_build_from_type(
            type_id, runs, me, hub_name, system_id,
            hub_caches=hub_caches, character_id=character_id)
        if build is None:
            unrankable.append({**base, "reason":
                               "a build material has no price here, or the install cost "
                               "couldn't be estimated"})
            continue

        required_cost, unpriceable = _required_item_cost(
            offer.get("required_items"), hub_name, hub_caches, character_id)
        if unpriceable:
            unrankable.append({**base, "reason":
                               "this offer also demands " + ", ".join(unpriceable[:3])
                               + ", which can't be priced here"})
            continue

        units = product["product_qty_per_run"] * runs * (offer.get("quantity") or 1)
        # build_economics' own helper rather than a second copy of it.
        # The first draft of this function re-implemented the lookup
        # inline -- station filter, liquidity check, min() over sell
        # orders -- which is two implementations of one piece of
        # arithmetic, and the one on this screen would have been the one
        # that drifted. It also returns the REASON a price is missing,
        # which is what the unrankable list needs.
        sell_price, price_reason = _product_sell_price(
            hub_caches, hub_name, product["product_type_id"], allow_live=allow_live)
        if sell_price is None:
            unrankable.append({**base, "reason":
                               f"{product['product_name']}: "
                               + (price_reason or f"no sell price at {hub_name}")})
            continue

        product_detail = (
            standing_orders.daily_volume_detail(region_id, product["product_type_id"])
            if region_id is not None
            else {"volume": None, "checked": False, "days": 0})

        revenue = sell_price * units
        net_revenue = revenue * (1 - sell_fee_rate)
        copies = offer.get("quantity") or 1
        total_cost = (build["total"] * copies) + (offer.get("isk_cost") or 0) + required_cost
        profit = net_revenue - total_cost

        # THE SECOND EXIT: sell the copies instead of building from them.
        # The maintainer, 2026-11-26: "If these are not profitable to build, they
        # are profitable to sell. They can only be sold with contracts
        # though." Copies are contract-only -- no market order exists
        # for one -- so this price is observed from public contracts and
        # is None whenever nothing comparable has been seen. None stays
        # None: an unscanned region and a copy nobody wants are
        # different facts, and a zero would merge them into "worthless".
        resale = public_contracts.estimate_copy_price(type_id, runs)
        if resale is not None:
            # No build cost and no sell fee: a contract is not a market
            # order. The store's ISK and turn-in items are still paid.
            resale_proceeds = resale["price"] * copies
            resale_cost = (offer.get("isk_cost") or 0) + required_cost
            resale_profit = resale_proceeds - resale_cost
            resale_isk_per_lp = resale_profit / lp_cost
        else:
            resale_proceeds = resale_cost = resale_profit = None
            resale_isk_per_lp = None

        # Ranked on the BETTER of the two routes, because the question
        # is what this offer is worth, not what one particular use of it
        # is worth. The chosen route is named so the figure is never
        # mistaken for the other one.
        if resale_isk_per_lp is not None and resale_isk_per_lp > (profit / lp_cost):
            best_route = "sell the copy"
            best_profit = resale_profit
        else:
            best_route = "build it"
            best_profit = profit

        ranked.append({**base,
                       "runs_per_copy": runs,
                       "material_efficiency": me,
                       "units": units,
                       "build_cost": build["total"] * copies,
                       "required_cost": required_cost,
                       "revenue": revenue,
                       "net_revenue": net_revenue,
                       "profit": profit,
                       "build_isk_per_lp": profit / lp_cost,
                       "resale_price": resale["price"] if resale else None,
                       "resale_observations": resale["observations"] if resale else None,
                       "resale_profit": resale_profit,
                       "resale_isk_per_lp": resale_isk_per_lp,
                       "resale_spread": ((resale["low"], resale["high"])
                                         if resale else None),
                       "route": best_route,
                       "best_profit": best_profit,
                       # Present on every row so callers never have to
                       # ask which route produced it before reading it.
                       # A build or copy-resale row is grouped on what it
                       # would ultimately SELL: the manufactured product
                       # for "build it", and -- for "sell the copy" --
                       # the product too, since a copy nobody can build
                       # profitably is a copy nobody wants to buy.
                       "daily_volume": product_detail["volume"],
                       "days_of_volume": ((units / product_detail["volume"])
                                          if product_detail["volume"] else None),
                       "liquidity": _liquidity(product_detail),
                       "volume_days_sampled": product_detail["days"],
                       # The number this screen exists to produce, now
                       # from whichever route is better.
                       "isk_per_lp": max(
                           profit / lp_cost,
                           resale_isk_per_lp if resale_isk_per_lp is not None
                           else float("-inf")),
                       # EVERY COMPONENT OF THAT NUMBER, carried rather
                       # than recomputed. A ranking the user doesn't
                       # believe is worth nothing, and the only way to
                       # settle "is this a bad deal or a bug?" is to
                       # show the arithmetic. Recomputing it in a second
                       # function would let the explanation drift away
                       # from the figure it claims to explain -- so the
                       # explanation IS the figure's own working.
                       "breakdown": {
                           "sell_price": sell_price,
                           "units": units,
                           "revenue": revenue,
                           "sell_fee_rate": sell_fee_rate,
                           "net_revenue": net_revenue,
                           "material_cost": build["material_cost"] * copies,
                           "install_cost": build["install_cost"] * copies,
                           "isk_cost": offer.get("isk_cost") or 0,
                           "required_cost": required_cost,
                           "total_cost": total_cost,
                           "material_line_items": build["material_line_items"],
                           "resale_proceeds": resale_proceeds,
                           "resale_cost": resale_cost,
                           # Stated, not silently ignored: listing a
                           # public contract costs a broker fee that
                           # nothing here subtracts.
                           "resale_broker_fee_excluded": True,
                       }})

    conn.close()
    # Judged against the benchmark AFTER the loop, so the comparison is
    # made in exactly one place and cannot be applied inconsistently
    # between the two routes.
    for row in ranked:
        # Stamped here, on EVERY row, rather than inside each route's own
        # construction. Set per route, the three drifted immediately --
        # the direct-resale rows came out without lp_isk_rate at all, so
        # a caller reading a row had to know which route produced it
        # before it could trust the keys. One row shape, one place.
        row["lp_isk_rate"] = lp_isk_rate
        row["beats_lp_rate"] = row["isk_per_lp"] >= lp_isk_rate
        row["isk_per_lp_vs_rate"] = row["isk_per_lp"] - lp_isk_rate
    # Grouped by what is known about demand FIRST, then by ISK per LP
    # within each group. Sorting on ISK per LP alone put the offers
    # nobody buys at the top, because the figure comes from the cheapest
    # sell order and that order exists whether or not anyone takes it.
    ranked.sort(key=lambda r: (LIQUIDITY_ORDER.get(r.get("liquidity"), 1),
                               -r["isk_per_lp"]))
    # cache_cold is reported because it explains why a run was slow, NOT
    # because it invalidates the numbers -- the live fallback prices the
    # same order books the snapshot would have held.
    return {"ranked": ranked, "unrankable": unrankable, "skipped": skipped,
            "cache_cold": cache_cold, "lp_isk_rate": lp_isk_rate,
            # THREE-WAY, because "is anything here worth buying" has
            # three honest answers and only two of them are yes or no.
            #
            # any_beats_rate counts only rows with RECORDED SALES: an
            # offer that clears the bar on paper and has never sold is
            # not an answer to that question.
            #
            # any_beats_rate_unverified counts rows that clear it but
            # whose item has no stored history. Reporting those as a yes
            # would overstate what is known; reporting them as a no
            # would overstate it in the other direction, since nobody
            # has looked. The caller says "clears the bar, but nothing
            # here confirms it sells" and lets the user decide.
            "any_beats_rate": any(r["beats_lp_rate"] for r in ranked
                                  if r.get("liquidity") == "trades"),
            "any_beats_rate_unverified": any(
                r["beats_lp_rate"] for r in ranked
                if r.get("liquidity") == "not checked"),
            "liquidity_counts": {
                name: sum(1 for r in ranked if r.get("liquidity") == name)
                for name in LIQUIDITY_ORDER},
            "unchecked_type_ids": [r["type_id"] for r in ranked
                                   if r.get("liquidity") == "not checked"]}
