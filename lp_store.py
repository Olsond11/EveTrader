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


# What an offer is actually PAID WITH -- the resource that is scarce,
# which is the thing worth dividing profit by.
#
# This module opens by saying the metric is ISK per LP rather than margin
# "because ISK is not what is scarce here". Nexus FreeNet, the Winter
# Nexus 2026 event store (corporation 1000513, added 2026-12-16), is the
# same argument with a different scarce thing: its offers cost NO LP and
# are paid in ISK and Cryonic Components. Ranking those per point is a
# division by zero; ranking them per ISK answers a question nobody asked.
# Ranking them per Cryonic Component is the same question this screen was
# built to answer.
#
# So the denominator is named rather than assumed, and it travels on the
# row with the figure it produced.
COST_UNIT_LP = "lp"
COST_UNIT_ITEM = "item"

# How many offers one ranking may price with LIVE ESI calls when the
# shared market snapshot is cold.
#
# THE REASONING THAT USED TO JUSTIFY NO LIMIT STOPPED BEING TRUE. This
# module said the live fallback was affordable because "the call count is
# bounded by the offers whose runs are recorded, which is a handful" --
# true while only blueprint offers got priced. Once every offer became
# rankable (the cost_unit work, 2026-12-16), a 57-offer store became
# 57 products plus their turn-in items, each a paginated call against
# /markets/{region}/orders/ -- the group ESI has rate-limited since
# 2026-02-24. The maintainer's next cache warm was refused outright:
#
#   Cache warm failed: 429, message='Too Many Requests',
#   url='.../markets/10000032/orders/?order_type=all&page=1'
#
# So the budget is in OFFERS, not calls -- one offer is a few calls and
# the ratio depends on how many items it demands, so offers are the unit
# this code can actually count. Offers beyond it are listed, not
# silently dropped, with the fix in the reason: warm the snapshot, which
# prices the whole store for nothing.
#
# Does not apply when the snapshot is warm: that path makes no calls at
# all, so there is nothing to ration.
LIVE_PRICING_OFFER_BUDGET = 25


def _item_name(type_id):
    """
    The name of one item, or a type_id placeholder.

    Needed because price_materials carries through whatever name its
    caller supplied -- and this module supplies None, since it starts
    from an ESI offer that gives type ids only. Fine while required
    items were just a cost line, but the DENOMINATOR's name is printed
    in a column header and in the benchmark sentence, where "type_id
    98839" instead of "Cryonic Component" is the difference between a
    screen someone can read and one they can't.
    """
    conn = get_connection()
    try:
        row = conn.execute("SELECT name FROM items WHERE type_id = ?",
                           (type_id,)).fetchone()
    finally:
        conn.close()
    return (row[0] if row else None) or f"type_id {type_id}"


def _name_unnamed_items(type_ids):
    """
    Teach the local items table any of these ids it does not know yet.

    Best-effort and silent on failure: a name is cosmetic and the figures
    are not, so a names call that fails must cost the ranking nothing.

    WHY A STORE NEEDS THIS AT ALL. Every other name on this screen
    arrives as a side effect of owning something -- the asset, order and
    blueprint syncs all name what they fetch. A loyalty store is the one
    place the app reads about items it has never held, and a BRAND-NEW
    store is the worst case: Nexus FreeNet's 57 offers are event items
    that exist in no asset list, no order and no transaction, so the
    items table has never seen them.

    The maintainer, 2026-12-17, on the first real run: "I am seeing type_id for a
    lot of items, which is not helpful" -- a ranked table where the top
    six rows read `type_id 98247`. The ranking was right and unreadable,
    which is its own kind of wrong.

    Only the MISSING ids are fetched, so ranking the same store twice
    costs one call the first time and none after.
    """
    wanted = {int(t) for t in type_ids if t}
    if not wanted:
        return
    conn = get_connection()
    try:
        placeholders = ",".join("?" * len(wanted))
        known = {row[0] for row in conn.execute(
            f"SELECT type_id FROM items WHERE type_id IN ({placeholders})",
            tuple(wanted))}
    finally:
        conn.close()
    missing = wanted - known
    if not missing:
        return
    try:
        esi_client.store_items(esi_client.fetch_item_names(missing))
    except Exception:
        print(f"LP store: couldn't name {len(missing)} item(s); they will show "
              "as type ids")


def _lp_cost_unit(lp_cost):
    """The cost unit of an ordinary loyalty-store offer: the points."""
    return {"kind": COST_UNIT_LP, "type_id": None, "name": "LP",
            "quantity": lp_cost}


def _price_required_items(required_items, hub_name, hub_caches, character_id,
                          pick_denominator=False):
    """
    (denominator, cost, unpriceable_names) for the items an offer demands
    alongside LP and ISK.

    Priced the same way build materials are, so a tag or a hull you have
    to hand over is valued consistently with everything else. Anything
    that can't be priced is NAMED and returned, not silently skipped --
    an offer whose true cost is partly unknown must not be ranked as if
    that part were free.

    pick_denominator is for an offer that costs no LP. It nominates one
    required item as the scarce resource -- the one with the largest
    total value, since that is what the offer is really asking for -- and
    REMOVES IT FROM THE COST, because a resource you divide by is not
    also a resource you subtract. Counting it both ways would charge the
    component twice: once against profit and once as the denominator.
    That mirrors LP exactly: nothing subtracts the ISK value of the
    points either.

    Two consequences worth stating:

      * an UNPRICEABLE denominator no longer blocks the offer. Its price
        is needed for the benchmark, not for the profit -- the same
        reason an LP offer is rankable without knowing what an LP is
        worth. Event items often have no market yet, and that is exactly
        the store this exists for.
      * the denominator is None when its quantity is zero or missing,
        because the entire point is to divide by it.
    """
    if not required_items:
        return None, 0.0, []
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
        return None, 0.0, []
    line_items, total = _ic.price_materials(
        requirements, hub_name, hub_caches=hub_caches, character_id=character_id)

    denominator = None
    if pick_denominator and line_items:
        # Priced lines first: "largest total value" can only be judged
        # among lines that HAVE a value. With none priced, fall back to
        # the largest quantity -- still the item the offer is mostly
        # asking for, just established a cruder way.
        priced = [li for li in line_items if not _ic.unpriced([li])]
        chosen = max(priced or line_items,
                     key=lambda li: ((li.get("line_cost") or 0.0),
                                     (li.get("quantity") or 0)))
        quantity = chosen.get("quantity") or 0
        if quantity > 0:
            denominator = {"kind": COST_UNIT_ITEM,
                           "type_id": chosen["type_id"],
                           "name": chosen.get("name") or _item_name(chosen["type_id"]),
                           "quantity": quantity}
            total -= (chosen.get("line_cost") or 0.0)
            line_items = [li for li in line_items if li is not chosen]

    unpriceable = [li.get("name") or f"type_id {li['type_id']}"
                   for li in line_items if _ic.unpriced([li])]
    return denominator, total, unpriceable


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
    # Same reason as evaluate_offers: this lists a store's blueprint
    # offers so a run count can be recorded against one, and picking the
    # right row out of `type_id 98247` and `type_id 98243` is not
    # something anyone should be asked to do.
    _name_unnamed_items(
        [offer.get("type_id") for offer in offers]
        + [item.get("type_id")
           for offer in offers
           for item in (offer.get("required_items") or [])])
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
                   sell_fee_rate, region_id, character_id,
                   pick_denominator=False):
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

    sell_price, price_reason, asking_price = _product_sell_price(
        hub_caches, hub_name, type_id, allow_live=allow_live)
    if sell_price is None:
        return {**base, "reason": price_reason or f"no sell price at {hub_name}"}

    denominator, required_cost, unpriceable = _price_required_items(
        offer.get("required_items"), hub_name, hub_caches, character_id,
        pick_denominator=pick_denominator)
    if unpriceable:
        return {**base, "reason": "this offer also demands "
                + ", ".join(unpriceable[:3]) + ", which can't be priced here"}
    if pick_denominator and denominator is None:
        # No LP and nothing handed over either: an ordinary ISK trade with
        # no scarce resource behind it. Ranking it beside offers that DO
        # spend one would put two different questions in one column.
        return {**base, "reason": "costs neither LP nor any item, so there is "
                                  "nothing scarce to rank it by -- this is an "
                                  "ordinary market trade"}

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
            "short_parts": [],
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
            "cost_unit": denominator or _lp_cost_unit(lp_cost),
            "asking_price": asking_price,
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

    Returns {"ranked": [...], "unrankable": [...], "cost_units": [...]}.

    RANKED holds offers whose whole chain could be priced: the copy's
    runs and ME are recorded, every build material has a price, the
    install cost can be estimated and the product sells at this hub.
    Grouped by what the offer spends, then sorted by isk_per_unit,
    descending.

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
                         implants, modules, tags. Bought with LP (or
                         turn-in items), ISK and turn-ins, then sold on
                         the market as-is.

    The third route was missing at first, and its absence was the most
    misleading thing on the screen. 300 of Federation Navy's ~320 offers
    are not blueprints, and in a loyalty store those are usually where
    the good ISK per LP is, precisely because nothing has to be built.
    Ranking only the blueprints meant ranking the worst corner of the
    store and reporting the winner as though it were the store's best
    offer -- when the honest answer was "nothing here is worth your
    points, and the app has not looked at the part that might be".

    WHAT IS SPENT varies by store, so the denominator does too. An
    ordinary loyalty store spends points and is ranked per point. Nexus
    FreeNet (the Winter Nexus 2026 event store) spends Cryonic
    Components and no points at all, and is ranked per component -- see
    _price_required_items. Every row carries the cost_unit it was
    divided by, rows are GROUPED by it, and isk_per_lp is None on a row
    that never cost a point.

    There used to be a "skipped" count here for offers that cost no LP;
    it is gone, because those offers are now ranked rather than
    discarded. An offer that spends nothing scarce at all -- no points,
    no turn-in items, just ISK -- is an ordinary market trade and lands
    in UNRANKABLE saying so.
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
    hub_caches = station_trading.peek_recent_hub_caches()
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
    sell_fee_rate, _tax, _broker, _source = _ic.get_sell_fee_rate(
        _market_universe.HUB_STATIONS.get(hub_name))

    # THE BENCHMARK. The maintainer, 2026-11-26: "Treat 1LP as 1000isk for
    # conversion." Without it a ranked list is unjudgeable: the first
    # live run produced a top offer at 39 ISK/LP, which looks like a win
    # because it is positive and the best of five, and is in fact about
    # 4% of what he says a loyalty point is worth. Ranking answers
    # "which of these is least bad"; only the benchmark answers "is any
    # of them worth doing", which is the question actually being asked.
    lp_isk_rate = db.get_lp_isk_rate()

    # Before anything reads a name. Both the offered item AND the items
    # the offer demands: the turn-in is the DENOMINATOR on a store that
    # costs no LP, so its name ends up in a column header and in the
    # sentence about what the offer is worth per unit -- "per type_id
    # 98839" would be the least readable figure on the page.
    _name_unnamed_items(
        [offer.get("type_id") for offer in offers]
        + [item.get("type_id")
           for offer in offers
           for item in (offer.get("required_items") or [])])

    conn = get_connection()
    cur = conn.cursor()
    ranked, unrankable = [], []
    # One rule, consulted at both pricing sites: the blueprint route
    # prices build materials and the resale route prices the item, and
    # each is a live call when the snapshot is cold.
    live_priced = 0

    def live_budget_spent():
        # No cache_cold test here, deliberately. The COUNTER is what knows
        # about the snapshot: it is only ever incremented on the cold
        # path, so a warm ranking can never reach the limit however many
        # offers it prices. Repeating the condition here looked like
        # belt-and-braces and was really a second copy of one rule --
        # revert-testing proved it: removing it changed no behaviour and
        # failed no test, which is what a redundant guard looks like.
        return live_priced >= LIVE_PRICING_OFFER_BUDGET

    budget_reason = (
        "not priced: the shared market snapshot was cold and this ranking's "
        f"live-call budget ({LIVE_PRICING_OFFER_BUDGET} offers) was spent. "
        "Load market prices on the Opportunities tab, then rank again -- a warm snapshot "
        "prices the whole store with no further calls.")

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

        if product is None:
            # NOT A BLUEPRINT: ammo, implants, modules, tags. Bought and
            # sold on as-is, which makes it the simplest route of the
            # three -- no runs to record, no ME, no build chain -- and
            # usually the most profitable part of a loyalty store.
            if live_budget_spent():
                unrankable.append({**base, "reason": budget_reason})
                continue
            if cache_cold:
                live_priced += 1
            row = _direct_resale(offer, base, hub_name, hub_caches, allow_live,
                                 sell_fee_rate, region_id, character_id,
                                 pick_denominator=not lp_cost)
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
        # Checked HERE, not at the top of the loop: an offer with no
        # recorded runs has already been listed above without pricing
        # anything, so it must not consume a budget meant for calls it
        # never made.
        if live_budget_spent():
            unrankable.append({**base, "reason": budget_reason})
            continue
        if cache_cold:
            live_priced += 1
        build = _ic.cost_build_from_type(
            type_id, runs, me, hub_name, system_id,
            hub_caches=hub_caches, character_id=character_id)
        if build is None:
            unrankable.append({**base, "reason":
                               "a build material has no price here, or the install cost "
                               "couldn't be estimated"})
            continue

        denominator, required_cost, unpriceable = _price_required_items(
            offer.get("required_items"), hub_name, hub_caches, character_id,
            pick_denominator=not lp_cost)
        if unpriceable:
            unrankable.append({**base, "reason":
                               "this offer also demands " + ", ".join(unpriceable[:3])
                               + ", which can't be priced here"})
            continue
        if not lp_cost and denominator is None:
            unrankable.append({**base, "reason":
                               "costs neither LP nor any item, so there is nothing "
                               "scarce to rank it by -- this is an ordinary market "
                               "trade"})
            continue

        units = product["product_qty_per_run"] * runs * (offer.get("quantity") or 1)
        # build_economics' own helper rather than a second copy of it.
        # The first draft of this function re-implemented the lookup
        # inline -- station filter, liquidity check, min() over sell
        # orders -- which is two implementations of one piece of
        # arithmetic, and the one on this screen would have been the one
        # that drifted. It also returns the REASON a price is missing,
        # which is what the unrankable list needs.
        sell_price, price_reason, asking_price = _product_sell_price(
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
            resale_isk_per_lp = (resale_profit / lp_cost) if lp_cost else None
        else:
            resale_proceeds = resale_cost = resale_profit = None
            resale_isk_per_lp = None

        # Ranked on the BETTER of the two routes, because the question
        # is what this offer is worth, not what one particular use of it
        # is worth. The chosen route is named so the figure is never
        # mistaken for the other one.
        # COMPARED AS PROFITS, not as per-unit figures. Both routes spend
        # the same offer, so they share a denominator and dividing both by
        # it cannot change which is larger -- and this way the comparison
        # does not have to know what the denominator IS.
        if resale_profit is not None and resale_profit > profit:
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
                       "short_parts": _ic.short_parts(build["material_line_items"]),
                       "required_cost": required_cost,
                       "revenue": revenue,
                       "net_revenue": net_revenue,
                       "profit": profit,
                       "build_isk_per_lp": (profit / lp_cost) if lp_cost else None,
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
                       "asking_price": asking_price,
                       "daily_volume": product_detail["volume"],
                       "days_of_volume": ((units / product_detail["volume"])
                                          if product_detail["volume"] else None),
                       "liquidity": _liquidity(product_detail),
                       "volume_days_sampled": product_detail["days"],
                       # What this offer is paid with. The number this
                       # screen exists to produce -- profit per unit of it
                       # -- is stamped once after the loop, for both
                       # routes and all three paths at the same time.
                       "cost_unit": denominator or _lp_cost_unit(lp_cost),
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
    unit_benchmarks = {}
    for row in ranked:
        # Stamped here, on EVERY row, rather than inside each route's own
        # construction. Set per route, the three drifted immediately --
        # the direct-resale rows came out without lp_isk_rate at all, so
        # a caller reading a row had to know which route produced it
        # before it could trust the keys. One row shape, one place.
        unit = row["cost_unit"]
        row["isk_per_unit"] = row["best_profit"] / unit["quantity"]
        # Kept, and None on a store that costs no points. A field named
        # isk_per_lp must never hold ISK per anything else; callers that
        # want the figure whatever the denominator read isk_per_unit.
        row["isk_per_lp"] = (row["isk_per_unit"]
                             if unit["kind"] == COST_UNIT_LP else None)

        # THE BAR THIS ROW HAS TO CLEAR, which is the opportunity cost of
        # the resource it spends:
        #   LP   -- what the maintainer says a point is worth. Nothing observes it.
        #   item -- what the item itself would fetch, net of the sell fee.
        #           Unlike LP this is MEASURED, so the benchmark for an
        #           item store is better founded than for an LP one: "is
        #           this offer worth more than just selling the component"
        #           is answerable from the market.
        if unit["kind"] == COST_UNIT_LP:
            row["unit_benchmark"] = lp_isk_rate
        else:
            type_id = unit["type_id"]
            if type_id not in unit_benchmarks:
                price, _reason, _asking = _product_sell_price(
                    hub_caches, hub_name, type_id, allow_live=allow_live)
                unit_benchmarks[type_id] = (price * (1 - sell_fee_rate)
                                            if price is not None else None)
            row["unit_benchmark"] = unit_benchmarks[type_id]
        row["lp_isk_rate"] = lp_isk_rate
        # None, not False: an unpriced benchmark means the comparison was
        # never made. False would say the offer failed it.
        row["beats_unit_rate"] = (None if row["unit_benchmark"] is None
                                  else row["isk_per_unit"] >= row["unit_benchmark"])
        row["isk_per_unit_vs_rate"] = (None if row["unit_benchmark"] is None
                                       else row["isk_per_unit"] - row["unit_benchmark"])
    # Grouped by WHAT IS SPENT first, because two offers paid in different
    # resources are not comparable and interleaving them in one ordering
    # claims they are -- the same mistake as importing Fuzzwork's ISK/LP
    # alongside ours, two answers to one question on one screen. Then by
    # what is known about demand, then by the figure. Sorting on the
    # figure alone put the offers nobody buys at the top, because it comes
    # from the cheapest sell order and that order exists whether or not
    # anyone takes it.
    ranked.sort(key=lambda r: (r["cost_unit"]["name"],
                               LIQUIDITY_ORDER.get(r.get("liquidity"), 1),
                               -r["isk_per_unit"]))
    # cache_cold is reported because it explains why a run was slow, NOT
    # because it invalidates the numbers -- the live fallback prices the
    # same order books the snapshot would have held.
    return {"ranked": ranked, "unrankable": unrankable,
            "cache_cold": cache_cold, "lp_isk_rate": lp_isk_rate,
            # So the page can distinguish "this store is unrankable" from
            # "this ranking ran out of budget", which look identical in a
            # table of reasons.
            "live_priced": live_priced,
            "live_budget_exhausted": live_budget_spent(),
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
            "any_beats_rate": any(r["beats_unit_rate"] for r in ranked
                                  if r.get("liquidity") == "trades"),
            "any_beats_rate_unverified": any(
                r["beats_unit_rate"] for r in ranked
                if r.get("liquidity") == "not checked"),
            # WHAT THIS STORE IS PAID IN, in the order the rows are
            # grouped. One entry for an ordinary LP store; for Nexus
            # FreeNet, the components. The page needs it to label the
            # column and to word the benchmark line, and a store that
            # turns out to spend two different resources says so here
            # rather than quietly ranking them as one list.
            "cost_units": sorted({r["cost_unit"]["name"] for r in ranked}),
            "liquidity_counts": {
                name: sum(1 for r in ranked if r.get("liquidity") == name)
                for name in LIQUIDITY_ORDER},
            "unchecked_type_ids": [r["type_id"] for r in ranked
                                   if r.get("liquidity") == "not checked"]}
