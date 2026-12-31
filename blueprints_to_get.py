"""
blueprints_to_get.py -- the blueprints he doesn't have, for the Opportunities
list and the Manufacture tab.

The maintainer, 2026-12-28: "I would like to bring in an option to include blueprints I
don't own in opportunities and manufacturing. That way I can see which
blueprints are worth picking up that I don't have."

A row here is priced by the same code as one of his own
(industry_calculator.scan_manufacturing_opportunities), with five differences:

* THE BLUEPRINT IS AS IT WOULD BECOME, not as it is in the shop: a Tech 1
  original researched to ME 10. What the research costs is added to its price.
* A TECH 2 ITEM has no original to buy. It is invented from a Tech 1 one, so
  that is the blueprint to get, and the item inside is built off it when that is
  cheaper. The invention is in the build cost, as in every Tech 2 row.
* ALL MATERIALS COUNT AT WHAT THEY SELL FOR, also those in his hangar. A
  blueprint is for years, and he would only use those up once.
* IT GOES BY THREE MONTHS OF PRICES and not by today's (2026-12-30): _usual_rows.
* IT HAS TO PAY FOR ITSELF: pays_back.

WHY THREE MONTHS. The day that was written, the top of the list was the Tungsten
Carbide Armor Plate, for one dear day after a month of losses. Going back over
the 18 months of prices the app has for Dodixie, on 11 days half a month apart,
for blueprints of up to 500M: the ten best at the prices of the day would have
made 2.1 billion in the month that followed, and the list would have said twice
that. The ten best this way: 2.5 billion, where it would have said 2.9.

Only what he can go and buy: an original somebody is selling in the region of a
hub whose prices are loaded. Faction blueprints come from LP stores, contracts
and loot, and 850 of them would fill the list with things he can't act on. The
LP store tab ranks the first of those, and the Manufacture tab prices any.
"""
import build_plan
import db
import industry_calculator
import market_history
import market_share
import market_universe
import report
import standing_orders
import station_trading
from industry_calculator import job_time

# How far the original he buys is taken to be researched.
RESEARCHED = 10
ME_RESEARCH = industry_calculator.MATERIAL_EFFICIENCY_ACTIVITY_ID
MANUFACTURING, INVENTION = build_plan.MANUFACTURING, build_plan.INVENTION

# Which blueprints the two pages show.
SETTING = "blueprints_shown"
MINE, ALL, OTHERS = "mine", "all", "others"


def shown():
    chosen = db.get_setting(SETTING, MINE)
    return chosen if chosen in (MINE, ALL, OTHERS) else MINE


def set_shown(chosen):
    """Whether that shows blueprints he doesn't have, when it didn't before."""
    before = shown()
    if chosen not in (MINE, ALL, OTHERS) or chosen == before:
        return False
    db.set_setting(SETTING, chosen)
    return before == MINE


# And of which tech. The maintainer, 2026-12-28: "can you add a way to filter out tech 2
# BPCs when needed?" For his own blueprints as well.
TECH_SETTING = "blueprints_tech"
ANY_TECH, NOT_TECH_2, ONLY_TECH_2 = "any", "not2", "only2"


def tech():
    chosen = db.get_setting(TECH_SETTING, ANY_TECH)
    return chosen if chosen in (ANY_TECH, NOT_TECH_2, ONLY_TECH_2) else ANY_TECH


def set_tech(chosen):
    if chosen in (ANY_TECH, NOT_TECH_2, ONLY_TECH_2) and chosen != tech():
        db.set_setting(TECH_SETTING, chosen)


def _inventors(cur):
    """
    {a Tech 2 blueprint: the Tech 1 one it is invented from}. Tech 3 is invented
    from relics, which are no blueprints, and isn't in it.
    """
    return dict(cur.execute("""
        SELECT product_type_id, blueprint_type_id FROM sde_blueprint_products
        WHERE activity_id = ? AND blueprint_type_id IN (SELECT blueprint_type_id FROM sde_blueprint_products WHERE activity_id = ?)
        ORDER BY blueprint_type_id DESC""", (INVENTION, MANUFACTURING)).fetchall())


def of_that_tech(rows, chosen, blueprint=lambda row: row["blueprint_type_id"]):
    """(those of the rows that tech() lets through, how many it doesn't)."""
    if chosen == ANY_TECH:
        return rows, 0
    conn = db.get_connection()
    tech_2 = _inventors(conn.cursor())
    conn.close()
    kept = [row for row in rows if (blueprint(row) in tech_2) == (chosen == ONLY_TECH_2)]
    return kept, len(rows) - len(kept)


def _has(cur):
    """
    ({every type he has a blueprint of}, {those he has an original of}), whoever
    of his characters it is with, and his corporations'.
    """
    source, params = industry_calculator.blueprints._owned_blueprint_source(None, report._corp_ids_in_scope(cur, None))
    any_kind, originals = set(), set()
    for type_id, quantity in cur.execute(f"SELECT cb.type_id, cb.quantity FROM {source}", params).fetchall():
        any_kind.add(type_id)
        if industry_calculator.blueprints.is_blueprint_original(quantity):
            originals.add(type_id)
    return any_kind, originals


def _recipes(cur):
    """
    [(blueprint, its name, product, its name, how many a run makes, the Tech 1
    blueprint it is invented from or None)] for all there are, by name. Not the
    retired ones, nor the ships in special colours that became SKINs. A dozen of
    those have a name in Chinese only: they were given out on the server there.
    """
    made = cur.execute("""
        SELECT p.blueprint_type_id, b.name, p.product_type_id, i.name, p.quantity
        FROM sde_blueprint_products p
        JOIN items b ON b.type_id = p.blueprint_type_id
        JOIN items i ON i.type_id = p.product_type_id
        WHERE p.activity_id = ? AND b.name NOT LIKE 'OLD %' AND i.name NOT LIKE 'OLD %'
          AND i.name NOT LIKE '% Edition'
        ORDER BY i.name""", (MANUFACTURING,)).fetchall()
    inventors = _inventors(cur)
    return [(*row, inventors.get(row[0])) for row in made if not any(ord(letter) >= 0x2E80 for letter in row[3])]


def item_id(blueprint_type_id):
    """What stands for a blueprint he doesn't have where his own have the number of the thing itself."""
    return f"t{blueprint_type_id}"


def type_of(text):
    """The blueprint item_id() made that of, or None for one of his own."""
    return int(text[1:]) if text and text[0] == "t" and text[1:].isdigit() else None


def names():
    """[{"item_id", "type_id", "blueprint_name"}] of every one he doesn't have, for the list on the Manufacture tab."""
    conn = db.get_connection()
    cur = conn.cursor()
    has, _originals = _has(cur)
    found = [{"item_id": item_id(blueprint), "type_id": blueprint, "blueprint_name": name}
             for blueprint, name, *_rest in _recipes(cur) if blueprint not in has]
    conn.close()
    return sorted(found, key=lambda row: row["blueprint_name"])


def _place(cur):
    """Where he would build it: where he last built anything (build_plan.usual_location)."""
    return build_plan.usual_location(cur, None, tuple(report._corp_ids_in_scope(cur, None)))


def _candidate(recipe, hub_name, hub_caches, character_id, place, me=None):
    """
    One of _recipes in the shape of a row of
    industry_calculator.list_owned_blueprints_for_activity, as if he had it, or
    None when it can't be invented into. On top of that:

        parts   {the Tech 1 item in it: the blueprint of that}, for
                substitution.price_with_parts_built
        to_get  what he would have to go and get: type_id and name of the
                blueprint, price (industry_calculator.cheapest_original, None
                when nobody is selling one), invents (whether it is to invent
                from), me and research, what taking it that far costs
    """
    blueprint, name, product, product_name, per_run, inventor = recipe
    to_buy, invented, parts = inventor or blueprint, None, {}
    if inventor:
        invented = industry_calculator.get_invention_probability(inventor, character_id)
        if not invented or not invented.get("chance") or not invented.get("final_runs"):
            return None
    conn = db.get_connection()
    to_buy_name = conn.execute("SELECT name FROM items WHERE type_id = ?", (to_buy,)).fetchone()
    t1_item = conn.execute("SELECT product_type_id, quantity FROM sde_blueprint_products WHERE blueprint_type_id = ? "
                           "AND activity_id = ?", (inventor, MANUFACTURING)).fetchone() if inventor else None
    station = conn.execute("SELECT name FROM stations WHERE location_id = ?", (place,)).fetchone()
    conn.close()
    to_buy_name = to_buy_name[0] if to_buy_name else f"type_id {to_buy}"
    researched = RESEARCHED if me is None or inventor else me
    if t1_item and t1_item[1]:
        parts[t1_item[0]] = {
            "item_id": item_id(inventor), "blueprint_type_id": inventor, "blueprint_name": to_buy_name,
            "material_efficiency": researched, "product_qty_per_run": t1_item[1], "location_id": place,
            "is_bpo": True, "runs_available": None, "is_t1": True}
    system_id = industry_calculator._get_blueprint_system_id(place) or industry_calculator.HUB_SYSTEM_IDS[hub_name]
    research = industry_calculator.estimate_research_job_cost(to_buy, system_id, ME_RESEARCH, 0, researched)
    price = industry_calculator.cheapest_original(to_buy, hub_name, hub_caches or {})
    return {
        "item_id": item_id(blueprint), "type_id": blueprint, "blueprint_name": name,
        "product_type_id": product, "product_name": product_name, "product_quantity": per_run,
        "is_bpo": not inventor, "runs": invented["final_runs"] if inventor else -1, "runs_unlimited": False,
        "in_use": False, "in_use_until": None,
        "material_efficiency": (invented["final_me"] if inventor else RESEARCHED) if me is None else me,
        "location_id": place, "location_name": station[0] if station else "",
        "character_id": None, "character_name": None, "corporation_id": None, "corporation_name": None,
        "is_corp_owned": False, "owner_name": None,
        "parts": parts,
        "to_get": {"type_id": to_buy, "name": to_buy_name, "price": price, "invents": bool(inventor),
                "me": researched, "research": research["total"] if research else 0.0},
    }


def candidate(blueprint_type_id, hub_name, character_id=None, me=None):
    """
    _candidate for one blueprint, for the Manufacture tab, at the ME he asks for.
    None when there is no such recipe, or nothing can be invented into it.
    Without the hubs' prices it asks EVE what the blueprint sells for here.
    """
    import market_browser

    conn = db.get_connection()
    cur = conn.cursor()
    recipe = next((r for r in _recipes(cur) if r[0] == blueprint_type_id), None)
    place = _place(cur)
    conn.close()
    if recipe is None:
        return None
    hub_caches = station_trading.peek_recent_hub_caches()
    if hub_caches is None:
        to_buy = recipe[5] or blueprint_type_id
        try:
            orders = market_browser.get_item_order_book(to_buy, hub_name)["sell_orders"]
        except Exception as exc:
            print(f"Prices: couldn't look up a blueprint at {hub_name}: {exc}")
            orders = []
        hub_caches = {hub_name: {to_buy: {"sell": orders}}}
    return _candidate(recipe, hub_name, hub_caches, character_id, place, me)


def pays_back(to_get, margin, yours_per_day, seconds):
    """
    How long until it has earned what it costs, or None when it never does or
    nobody knows how many he would sell:

        days
        cost        the blueprint and its research
        a_day       what it earns in a day: as many as he would sell, but no more
                    than one job at a time makes. An original can't be in two,
                    and he has other things to do with his slots
        one_job     whether it is the job that holds it back, and not the sales

    margin is what one of them leaves, after fees, and seconds how long one takes
    to make.
    """
    if to_get["price"] is None or margin <= 0 or not yours_per_day:
        return None
    most = 86400 / seconds if seconds else None
    one_job = most is not None and most < yours_per_day
    a_day = margin * (most if one_job else yours_per_day)
    cost = to_get["price"]["price"] + to_get["research"]
    return {"days": cost / a_day, "cost": cost, "a_day": a_day, "one_job": one_job}


def _skills(row, character_id, characters):
    """
    The skill_gate of a row for this character, inventing included, and the
    names of the others who could when he can't.
    """
    jobs = [(row["blueprint_type_id"], MANUFACTURING)]
    if row["to_get"]["invents"]:
        jobs.append((row["to_get"]["type_id"], INVENTION))

    def missing(who):
        found = {}
        for job in jobs:
            for skill in industry_calculator.check_activity_skills(who, *job)["missing"]:
                known = found.get(skill["type_id"])
                if known is None or known["required_level"] < skill["required_level"]:
                    found[skill["type_id"]] = skill
        return list(found.values())
    his = missing(character_id)
    others = [c["name"] for c in characters if c["character_id"] != character_id and not missing(c["character_id"])] if his else []
    return {"meets_requirements": not his, "missing": his, "required_skills": []}, others


# The other prices the list goes by: those of the last month, for what traded on
# this many days of it.
LAST_MONTH, LAST_MONTH_NEEDS = 30, 5


class _NormalPrices:
    """
    The orders at a hub, with one endless order at its normal price
    (market_history.normal_price) in place of those for whatever has one. How
    many of them there are to look up is for whoever asks.
    """

    def __init__(self, hub_name, orders, *days):
        self.hub_name, self.orders, self.days, self.known = hub_name, orders, days, {}

    def get(self, type_id, default=None):
        if type_id not in self.known:
            region_id = market_universe.HUBS.get(self.hub_name)
            price = market_history.normal_price(region_id, type_id, *self.days) or market_history.normal_price(region_id, type_id)
            self.known[type_id] = self.orders.get(type_id) if price is None else (
                industry_calculator.as_orders({type_id: price}, self.hub_name)[self.hub_name][type_id])
        return self.known[type_id] or default

    __getitem__ = get


def _usual_rows(hub_name, hub_caches, candidates, character_id):
    """
    {blueprint: its row out of scan_manufacturing_opportunities} at what everything
    normally sells for: the middle price of the last three months, or of the last
    month when that leaves him less. What hardly trades counts at today's, and so
    does what nobody has looked up for long. When that is the item itself,
    "sellability" says so.

    How many sell a day is over the three months too: market_history.steady_volume.
    Not in it: what can't be priced.
    """
    def priced(some, *days):
        return {row["blueprint_type_id"]: row for row in industry_calculator.scan_manufacturing_opportunities(
            hub_name, character_id=character_id, others=some,
            hub_caches={hub_name: _NormalPrices(hub_name, hub_caches.get(hub_name, {}), *days)})}

    found = priced(candidates)
    last_month = priced([c for c in candidates if c["type_id"] in found and found[c["type_id"]]["net_margin"] > 0],
                        LAST_MONTH, LAST_MONTH_NEEDS)
    found.update((blueprint, row) for blueprint, row in last_month.items() if row["net_margin"] < found[blueprint]["net_margin"])
    region_id, shares = market_universe.HUBS.get(hub_name), market_share.measure()
    for row in found.values():
        product = row["product_type_id"]
        if row["sellability"] != standing_orders.SELLABILITY_SELLS:
            continue
        if market_history.out_of_date(region_id, product):
            row.update(sellability=standing_orders.SELLABILITY_UNCHECKED, volume_checked=False, daily_volume=None,
                       **standing_orders.earning_rate(region_id, product, None, None))
            continue
        if market_history.normal_price(region_id, product) is None:
            row["sellability"] = standing_orders.SELLABILITY_SELDOM
        row.update(daily_volume=market_history.steady_volume(region_id, product), volume_days=None)
        row.update(standing_orders.earning_rate(
            region_id, product, row["net_margin"] / row["units_per_run"], row["daily_volume"], shares))
    return found


def _pays_back(row, character_id):
    """pays_back for one of _usual_rows."""
    run = job_time.time_job(row["blueprint_type_id"], MANUFACTURING, 1, character_id, 0)
    return pays_back(row["to_get"], row["net_margin"] / row["units_per_run"], row["yours_per_day"],
                     run and run / row["units_per_run"])


def note_today(rows, hub_name, character_id=None):
    """
    Puts "today" on those of the rows that are for a blueprint he doesn't have:
    {"net_margin", "net_margin_pct"} of a run at the prices of the last refresh,
    or None when nobody can say. The list doesn't go by it, so only the rows on
    the page need it.
    """
    acting = character_id if character_id is not None else db.get_primary_character_id()
    rows = [row for row in rows if row["to_get"]]
    if not rows:
        return
    today = {found["blueprint_type_id"]: {key: found[key] for key in ("net_margin", "net_margin_pct")}
             for found in industry_calculator.scan_manufacturing_opportunities(
                 hub_name, character_id=acting, others=[row["candidate"] for row in rows]) or ()}
    for row in rows:
        row["today"] = today.get(row["blueprint_type_id"])


def worked_out(to_get, runs, hub_name, install_cost=None, character_id=None):
    """
    industry_calculator.get_build_vs_buy for a candidate, with "to_get", "pays_back"
    and "others_can" as on the rows, and "usual", the row itself: what the list
    says of one run. That is None when it can't be priced, and the blueprint then
    pays itself back at today's prices. None for a candidate that is None.
    """
    if to_get is None:
        return None
    acting = character_id if character_id is not None else db.get_primary_character_id()
    result = industry_calculator.get_build_vs_buy(
        None, runs, hub_name, install_cost_override=install_cost, for_character_id=acting, to_get=to_get)
    if result is None:
        return None
    region_id, product = market_universe.HUBS.get(hub_name), result["product_type_id"]
    sells = standing_orders.sellability(region_id, product)
    usual = _usual_rows(hub_name, station_trading.peek_recent_hub_caches() or {}, [to_get], acting).get(to_get["type_id"])
    result.update(to_get=to_get["to_get"], blueprint_type_id=to_get["type_id"], pays_back=None,
                  volume_checked=sells["checked"], usual=usual)
    if usual:
        result["pays_back"] = _pays_back(usual, acting)
    elif result["net_margin"] is not None:
        units, seconds = result["total_units_produced"], result["seconds"]
        result["pays_back"] = pays_back(
            to_get["to_get"], result["net_margin"] / units,
            standing_orders.yours_per_day(region_id, product, sells["volume"]), seconds and seconds / units)
    result["skill_gate"], result["others_can"] = _skills(result, acting, db.list_characters(active_only=True))
    return result


def _candidates(hub_name, hub_caches, character_id, of_tech):
    """([_candidate] for whatever he could get, "not_sold" and "tech" of rows' left_out)."""
    book = hub_caches.get(hub_name, {})
    sells = lambda type_id: bool(industry_calculator._sell_orders_at_hub_station(
        (book.get(type_id) or {}).get("sell") or [], hub_name))
    left_out = {"not_sold": 0, "tech": 0}
    conn = db.get_connection()
    cur = conn.cursor()
    has, originals = _has(cur)
    place = _place(cur)
    candidates = []
    for recipe in _recipes(cur):
        blueprint, _name, product, _product_name, _per_run, inventor = recipe
        if (blueprint in has or inventor in originals) if inventor else blueprint in originals:
            continue
        if not sells(product):
            continue
        if of_tech != ANY_TECH and bool(inventor) != (of_tech == ONLY_TECH_2):
            left_out["tech"] += 1
            continue
        if industry_calculator.cheapest_original(inventor or blueprint, hub_name, hub_caches) is None:
            left_out["not_sold"] += 1
            continue
        found = _candidate(recipe, hub_name, hub_caches, character_id, place)
        if found is not None:
            found["to_get"]["copies"] = blueprint in has
            candidates.append(found)
    conn.close()
    return candidates, left_out


def rows(hub_name, character_id=None, of_tech=ANY_TECH):
    """
    (rows, left_out). The rows are _usual_rows' for what he would usually earn
    on, each with "to_get" (_candidate), "pays_back", "others_can", the names of
    who could build it when this character can't, and "candidate", what note_today
    goes by. left_out says how many of the items that sell here aren't among them:

        loses       building it usually loses money
        not_sold    nobody is selling the blueprint
        no_price    a material nobody has a price for, or a job of unknown cost
        tech        of_tech, one of tech(), leaves it out

    Not in either: what he can invent already. That is on Potential inventions.
    None for the rows without the hub's prices.
    """
    hub_caches = station_trading.peek_recent_hub_caches()
    if hub_caches is None:
        return None, {}
    acting = character_id if character_id is not None else db.get_primary_character_id()
    candidates, left_out = _candidates(hub_name, hub_caches, acting, of_tech)
    usual = _usual_rows(hub_name, hub_caches, candidates, acting)
    earning = industry_calculator.combine_opportunities_by_blueprint(
        [{**usual[c["type_id"]], "candidate": c} for c in candidates if c["type_id"] in usual and usual[c["type_id"]]["net_margin"] > 0])
    left_out.update(no_price=len(candidates) - len(usual), loses=len(usual) - len(earning))
    characters = db.list_characters(active_only=True)
    for row in earning:
        row["pays_back"] = _pays_back(row, acting)
        if row["pays_back"] and row["pays_back"]["one_job"] and not row["to_get"]["invents"]:
            row["profit_per_day"] = row["pays_back"]["a_day"]       # the one he buys can't be in two jobs
        row["skill_gate"], row["others_can"] = _skills(row, acting, characters)
    return earning, left_out


def _made_of(cur, candidates):
    """The type_ids of what these are made of, and of what inventing them takes."""
    jobs = {(blueprint, MANUFACTURING) for c in candidates
            for blueprint in (c["type_id"], *(part["blueprint_type_id"] for part in c["parts"].values()))}
    jobs.update((c["to_get"]["type_id"], INVENTION) for c in candidates if c["to_get"]["invents"])
    return {material for blueprint, activity, material in cur.execute(
        "SELECT blueprint_type_id, activity_id, material_type_id FROM sde_blueprint_materials") if (blueprint, activity) in jobs}


def wants_history(home):
    """
    [(region_id, type_ids, how old)] of the prices the list goes by, for
    standing_orders.top_up_buildable_history, while he has it on. What is on it
    once a week. What all of it is made of once a month, three months of prices
    don't change much in one, and what isn't on it: it could be at its usual price.
    """
    hub_caches = station_trading.peek_recent_hub_caches()
    if shown() == MINE or hub_caches is None:
        return []
    acting = db.get_primary_character_id()
    with db.reuse_connections():
        candidates, _left_out = _candidates(home, hub_caches, acting, ANY_TECH)
        listed = {row["product_type_id"] for row in _usual_rows(home, hub_caches, candidates, acting).values() if row["net_margin"] > 0}
        conn = db.get_connection()
        made_of = _made_of(conn.cursor(), candidates)
        conn.close()
    region_id, week, month = market_universe.HUBS[home], 7 * 86400, 30 * 86400
    return [(region_id, listed, week), (region_id, made_of - listed, month),
            (region_id, {c["product_type_id"] for c in candidates} - listed - made_of, month)]
