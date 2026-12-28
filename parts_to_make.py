"""
parts_to_make.py -- what his own builds use up that he could make himself
(2026-12-27).

The maintainer: "I know it take T1 if those are profitable to build, but what about
smaller components? I have slots on lower skilled characters that could always
be producing those if it is profitable".

What to start fills slots with things to SELL. Most components earn little that
way, but every one he builds is one he doesn't have to buy, and none of them
takes Tech 2 skills. So this is the third side of What to start: components,
R.A.M.s and the Tech 1 items that go into Tech 2 ones.

HOW MANY goes by what his jobs really used in the last USED_DAYS days, for as
many weeks ahead as he picks, less what he has. What the Build Plan has a claim
on isn't there to be had, and what it is short of it builds or buys itself, so
its lines count on neither side.

WORTH IT is the shopping list's question, with its bar ("Build parts that save
10%"): what building all of them costs, against what the same number costs to
buy. Two things are different, because these are for the weeks to come. A price
far above normal counts for as much as is usually left of it by then
(what_to_start.RISE_KEPT); and what nobody is selling at all is worth making
whatever it costs.

WHO is build_plan's answer, which puts characters who can't do Tech 2 first.
Where none of those can, one skill is often all that is missing, and "skills"
says which.

THE BLUEPRINTS HE DOESN'T HAVE (blueprints_to_buy). "Also I would like the parts
section added", to a question that ended "so you can see which are worth
buying?" He would own one for years, so this isn't about today's orders. It goes
by the middle one of the daily prices of three months, of the part and of all it
is made of alike, and has this week's beside it. On the day it was written the
part he spent the most on turned out not to be worth a blueprint at either.
"""
import math
from datetime import datetime, timedelta, timezone

import build_plan
import db
import industry_calculator
import manufactured_lots
import market_history
import market_universe
import report
import restock
import standing_orders
import station_trading
import what_to_start
from industry_calculator import blueprints as _blueprints
from industry_calculator import build_economics
from industry_calculator.costing import _acting_character_id
from industry_calculator.job_time import job_seconds

USED_DAYS = 90
# With less than this much of his jobs on record, a rate would be a guess made
# out of one evening.
LEAST_DAYS = 14

# What he researches an original to before he builds from it.
RESEARCHED = 10
# How old the prices may be that say what a blueprint would save.
PRICES_MAX_AGE_SECONDS = 7 * 24 * 60 * 60
# One that takes longer than this to save what it costs isn't marked "worth it".
PAID_BACK_IN_DAYS = 90

WEEKS = (1, 2, 4, 8)
WEEKS_SETTING_KEY = "parts_weeks"
DEFAULT_WEEKS = 2


def weeks():
    """How far ahead to make them for."""
    saved = db.get_setting(WEEKS_SETTING_KEY, "")
    return int(saved) if saved in {str(n) for n in WEEKS} else DEFAULT_WEEKS


def set_weeks(number):
    if number in WEEKS:
        db.set_setting(WEEKS_SETTING_KEY, str(number))


def used_a_day(cur, now=None):
    """
    {type_id: units}: what went into the manufacturing jobs he and the corp
    started in the last USED_DAYS days, at each blueprint's own ME.
    """
    now = now or datetime.now(timezone.utc)
    since = (now - timedelta(days=USED_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    jobs = [job for job in manufactured_lots.all_jobs(cur) if manufactured_lots.began(job)]
    used = {}
    for job in jobs:
        if manufactured_lots.began(job) < since or not job["runs"]:
            continue
        me, _known = manufactured_lots._resolve_material_efficiency(cur, job["blueprint_id"])
        for need in industry_calculator.get_material_requirements(job["blueprint_type_id"], job["runs"], me):
            used[need["type_id"]] = used.get(need["type_id"], 0) + need["quantity"]
    if not used:
        return {}
    first = datetime.strptime(min(manufactured_lots.began(job) for job in jobs), "%Y-%m-%dT%H:%M:%SZ")
    days = (now - first.replace(tzinfo=timezone.utc)).total_seconds() / 86400
    return {type_id: units / min(USED_DAYS, max(LEAST_DAYS, days)) for type_id, units in used.items()}


def _claimed(lines):
    """{type_id: (out of the hangar, out of jobs)} that the Build Plan's own steps are to use."""
    out = {}
    for line in lines:
        for step in line["steps"]:
            for need in step.get("materials") or ():
                held, coming = out.get(need["type_id"], (0, 0))
                out[need["type_id"]] = held + need["from_stock"], coming + need["coming"]
    return out


def _to_buy(type_id, name, units, hub_name, hub_caches):
    """
    (what they cost to buy, today's price of one, its normal price) for the
    weeks to come. The first is None when nobody is selling any, and the last
    unless today's is far above it.
    """
    (line,), cost = industry_calculator.price_materials(
        [{"type_id": type_id, "name": name, "quantity": units}], hub_name,
        hub_caches=hub_caches, ignore_holdings=True)
    if line["market_unavailable"]:
        return None, None, None
    today = cost / units
    normal = market_history.normal_price_if_high(market_universe.HUBS.get(hub_name), type_id, today)
    if normal is None:
        return cost, today, None
    return (normal + (today - normal) * what_to_start.RISE_KEPT) * units, today, normal


def _to_sell(type_id, per_run, cost_of_a_run, hub_name, hub_caches, shares):
    """{"each", "a_day"} when it would also pay to sell some, by What to start's rules, or None."""
    sold = industry_calculator.selling(
        hub_name, type_id, hub_caches.get(hub_name, {}).get(type_id), per_run, cost_of_a_run, shares)
    if sold is None:
        return None
    sold = what_to_start.as_expected(sold)
    if not what_to_start.pays(sold) or sold["net_margin"] < cost_of_a_run * what_to_start.MIN_RETURN:
        return None
    return {"each": sold["net_margin"] / per_run, "a_day": sold["yours_per_day"]}


def _parts_he_uses(cur, used):
    """[(type_id, name)] of what his jobs used that a blueprint makes."""
    return [(type_id, name) for type_id, name in cur.execute(
        "SELECT p.product_type_id, i.name FROM sde_blueprint_products p JOIN items i ON i.type_id = p.product_type_id "
        "WHERE p.activity_id = ? ORDER BY i.name", (build_plan.MANUFACTURING,)).fetchall() if type_id in used]


def _made_of(cur, type_id):
    """(blueprint, how many a run makes, [its materials])"""
    blueprint, per_run = build_plan._blueprint_for_product(cur, type_id)
    return blueprint, per_run or 1, [need for need, in cur.execute(
        "SELECT material_type_id FROM sde_blueprint_materials WHERE blueprint_type_id = ? AND activity_id = ?",
        (blueprint, build_plan.MANUFACTURING))]


def blueprints_to_buy(cur, missing, hub_name, hub_caches, corp_ids, characters):
    """
    What having the blueprint would save him, for the parts he has none for:
    missing is [(type_id, name, how many he uses a month)]. The ones to buy come
    first, then what would be worth building if he could get one, and what saves
    the most of each:

        type_id, name, a_month, blueprint_type_id, blueprint_name
        buy, build     one, at the normal prices of the last three months, and
                       built off a researched original where he usually builds.
                       build is None when something in it has no price, and
                       reason says what
        build_fresh    off one that isn't researched yet
        saves, now     a month, at those prices and at this week's
        worth, worth_now    whether that is what he asks of building a part: with
                       less he would go on buying it, blueprint or no blueprint
        price          industry_calculator.cheapest_original's answer
        days           until it has saved what it costs, None when it won't or
                       nobody is selling one
        buy_it         whether to: worth it at both prices, and paid back within
                       PAID_BACK_IN_DAYS
        who            the names of who could build it, or if nobody can,
                       needs is what the nearest is missing
    """
    region_id = market_universe.HUBS.get(hub_name)
    book = hub_caches.get(hub_name, {})

    def for_sale(type_id):
        here = industry_calculator._sell_orders_at_hub_station((book.get(type_id) or {}).get("sell") or [], hub_name)
        return min((order["price"] for order in here), default=None)

    def this_week(type_id):
        paid = market_history.usual_price(market_history.peek_history(region_id, type_id, days=30))
        if market_history.is_fresh(region_id, type_id, PRICES_MAX_AGE_SECONDS):
            return paid or for_sale(type_id)
        return for_sale(type_id) or paid        # nobody has looked for longer than that

    def normally(type_id):
        return market_history.normal_price(region_id, type_id) or this_week(type_id)

    rows = []
    for type_id, name, a_month in missing:
        blueprint, per_run, needs = _made_of(cur, type_id)
        row = {"type_id": type_id, "name": name, "a_month": a_month, "blueprint_type_id": blueprint,
               "blueprint_name": cur.execute("SELECT name FROM items WHERE type_id = ?", (blueprint,)).fetchone(),
               "buy": normally(type_id), "build": None, "build_fresh": None, "saves": None, "now": None, "reason": None,
               "worth": False, "worth_now": False, "price": industry_calculator.cheapest_original(blueprint, hub_name, hub_caches), "days": None}
        row["blueprint_name"] = (row["blueprint_name"] or (f"{name} Blueprint",))[0]

        def build(price_of, me):
            prices = {t: price_of(t) for t in (type_id, *needs)}
            found = build_economics.product_build_economics(
                cur, type_id, hub_name, runs=max(1, math.ceil(a_month / per_run)), material_efficiency=me,
                hub_caches=industry_calculator.as_orders({t: price for t, price in prices.items() if price}, hub_name),
                location_id=build_plan.usual_location(cur, type_id, corp_ids))
            return found["build_cost"] / found["units"] if found["priced"] else None, found["reason"]
        row["build"], row["reason"] = build(normally, RESEARCHED)
        if row["build"] is not None:
            row["build_fresh"] = build(normally, 0)[0]
            bar = db.get_substitute_min_saving()
            row["saves"] = (row["buy"] - row["build"]) * a_month
            row["worth"] = row["saves"] >= row["buy"] * a_month * bar
            today, _reason = build(this_week, RESEARCHED)
            if today is not None:
                price = this_week(type_id)
                row["now"] = (price - today) * a_month
                row["worth_now"] = row["now"] >= price * a_month * bar
            if row["price"] and row["worth"]:
                row["days"] = row["price"]["price"] / row["saves"] * 30
        row["buy_it"] = row["worth_now"] and row["days"] is not None and row["days"] <= PAID_BACK_IN_DAYS
        able = build_plan.suggest_characters(blueprint, build_plan.MANUFACTURING, characters)
        row["who"] = [c["name"] for c in able if c["can_do"]]
        row["needs"] = "" if row["who"] or not able else ", ".join(
            f"{m['name']} {m['required']}" for m in min((c["missing"] for c in able), key=len)[:3])
        rows.append(row)
    return sorted(rows, key=lambda row: (not row["buy_it"], not row["worth"], row["saves"] is None, -(row["saves"] or 0), row["name"]))


def wants_history(home):
    """
    [(region_id, type_ids, how old)] of the prices blueprints_to_buy goes by, for
    standing_orders.top_up_buildable_history. For what he can build already
    somebody else looks them up.
    """
    conn = db.get_connection()
    cur = conn.cursor()
    made = industry_calculator.buildable_products()
    wanted = set()
    for type_id, _name in _parts_he_uses(cur, used_a_day(cur)):
        if type_id not in made:
            wanted.update((type_id, *_made_of(cur, type_id)[2]))
    conn.close()
    return [(market_universe.HUBS[home], wanted, PRICES_MAX_AGE_SECONDS)]


def _skills_that_help(worth_making, slots):
    """
    [{"skill", "level", "who", "parts", "saves"}], the one that helps most
    first: what one character with slots to spare is one skill short of, for
    the parts that are worth making.
    """
    found = {}
    for row in worth_making:
        for someone in row["able"]:
            if someone["can_do"] or len(someone["missing"]) != 1 or not slots.get(someone["character_id"]):
                continue
            missing, = someone["missing"]
            help_ = found.setdefault((missing["name"], missing["required"]), {
                "skill": missing["name"], "level": missing["required"], "who": [], "parts": [], "saves": 0.0})
            if someone["name"] not in help_["who"]:
                help_["who"].append(someone["name"])
            if row["product_name"] not in help_["parts"]:
                help_["parts"].append(row["product_name"])
                help_["saves"] += row["saves"] or 0.0
    return sorted(found.values(), key=lambda h: (-h["saves"], h["skill"]))


def choose(hub_name, character_id=None, plan_first=True):
    """
    {"rows", "more", "slots_free", "slots_total", "slots_used", "plan_jobs", "plan_kept", "cost", "earns",
     "weeks", "skills", "planned", "stocked", "dearer", "busy", "no_blueprint", "no_parts", "cannot"},
    or None when the hub's prices aren't loaded.

    rows, the one that saves most first, each:
        item_id, blueprint_type_id, blueprint_name, is_bpo, material_efficiency, product_type_id,
        product_name, units_per_run
        used_a_month what his builds use
        have         restock.stock_position, with "claimed": what of it the Build Plan is to use
        runs, units  to make now, for `weeks` weeks
        jobs, takes  as on What to start
        build_cost   for one run, everything in it
        batch_cost   for all of them
        buy_each     what one costs to buy, None when nobody is selling any. A price
                     far above normal counts for less: today then has
                     {"price", "normal"}
        saves        on all of them, None when there are none to buy
        sells        _to_sell's answer
        built_parts, short_parts     as on What to start
    more is the same for what there is no slot left for, and earns is what rows save.

    The rest are names. planned: on the Build Plan already. stocked: he has
    enough. dearer: building doesn't save what he asks. busy: the blueprint is
    in a job. no_blueprint: blueprints_to_buy's rows. no_parts: nobody is selling what it is made of. cannot: (name, the
    skills nobody has). skills: see _skills_that_help.
    """
    hub_caches = station_trading.peek_recent_hub_caches()
    if hub_caches is None:
        return None
    import market_share

    conn = db.get_connection()
    cur = conn.cursor()
    corp_ids = tuple(report._corp_ids_in_scope(cur, character_id))
    in_use = set(_blueprints.get_blueprint_item_ids_in_use(cur))
    shares = market_share.measure()
    days = weeks() * 7

    characters = db.list_characters(active_only=True)
    slots = {c["character_id"]: industry_calculator.get_job_slot_status(c["character_id"]) for c in characters}
    free = {who: status["manufacturing_slots_free"] for who, status in slots.items()}
    out = {"rows": [], "more": [], "planned": [], "stocked": [], "dearer": [], "busy": [], "no_blueprint": [],
           "no_parts": [], "cannot": [], "weeks": weeks(), "slots_free": sum(free.values()), "cost": 0.0, "earns": 0.0,
           "slots_total": sum(s["manufacturing_slots_total"] for s in slots.values())}
    plan = build_plan.open_plan_products(with_suggestions=True, with_materials=True)
    _jobs, left, out["plan_jobs"] = build_plan.hand_out(plan.values(), (build_plan.MANUFACTURING,), free)
    out["plan_kept"] = sum(free.values()) - sum(left.values())
    at_first = dict(free)
    if plan_first:
        free = left
    claimed = _claimed(plan.values())

    # The best blueprint for each, out of those that aren't in a job.
    owned = {}
    for bp in _blueprints.list_owned_blueprints_for_activity(build_plan.MANUFACTURING, character_id=character_id):
        better = lambda b: (not b["in_use"], b["material_efficiency"], b["is_bpo"])
        part = bp["product_type_id"]
        if part not in owned or better(bp) > better(owned[part]):
            owned[part] = bp

    used = used_a_day(cur)
    worth_making = []
    for type_id, name in _parts_he_uses(cur, used):
        a_month = used[type_id] * 30
        bp = owned.get(type_id)
        if bp is None:
            out["no_blueprint"].append((type_id, name, a_month))
            continue
        if type_id in plan:
            out["planned"].append(name)
            continue
        have = restock.stock_position(cur, type_id, corp_ids, in_flight=build_plan._in_flight(cur, type_id, corp_ids))
        from_stock, coming = claimed.get(type_id, (0, 0))
        short = (used[type_id] * days - max(0, have["on_hand"] - from_stock) - max(0, have["in_flight"] - coming))
        if short <= 0:
            out["stocked"].append(name)
            continue
        if bp["in_use"]:
            out["busy"].append(name)
            continue
        per_run = bp["product_quantity"] or 1
        place = report.station_of(bp["location_id"])
        built_at = (place, _acting_character_id(bp["character_id"], character_id),
                    industry_calculator._get_blueprint_system_id(bp["location_id"]) or industry_calculator.HUB_SYSTEM_IDS[hub_name])

        def in_jobs(runs):
            jobs = _blueprints.job_plan(cur, bp["type_id"], runs, corp_ids,
                                        material_efficiency=bp["material_efficiency"], in_use=in_use)
            return jobs, jobs["run_split"][:jobs["jobs"]] if jobs["short_by"] else jobs["run_split"]
        jobs, split = in_jobs(math.ceil(short / per_run))
        there_are, build = industry_calculator.build_together(
            bp["type_id"], sum(split), bp["material_efficiency"], hub_name, built_at) if split else (0, None)
        if build is None:
            out["no_parts"].append(name)
            continue
        if there_are < sum(split):
            jobs, split = in_jobs(there_are)
        runs = sum(split)
        a_run = build["total"] / there_are
        to_buy, today, normal = _to_buy(type_id, name, runs * per_run, hub_name, hub_caches)
        saves = None if to_buy is None else to_buy - a_run * runs
        if saves is not None and saves < to_buy * db.get_substitute_min_saving():
            out["dearer"].append(name)
            continue
        worth_making.append({
            "item_id": bp["item_id"], "blueprint_type_id": bp["type_id"], "blueprint_name": bp["blueprint_name"],
            "is_bpo": bp["is_bpo"], "material_efficiency": bp["material_efficiency"],
            "product_type_id": type_id, "product_name": name, "units_per_run": per_run,
            "used_a_month": a_month, "have": {**have, "claimed": from_stock + coming},
            "split": split, "te": jobs["time_efficiency"] or 0, "build_cost": a_run,
            "buy_each": None if to_buy is None else to_buy / (runs * per_run),
            "today": {"price": today, "normal": normal} if normal else None, "saves": saves,
            "sells": _to_sell(type_id, per_run, a_run, hub_name, hub_caches, shares),
            "built_parts": build["built_parts"], "short_parts": industry_calculator.short_parts(build["material_line_items"]),
            "able": [c for c in build_plan.suggest_characters(bp["type_id"], build_plan.MANUFACTURING, characters, free_slots=free)
                     if bp["is_corp_owned"] or c["character_id"] == bp["character_id"]]})

    # What nobody is selling comes first: there his builds stand still.
    worth_making.sort(key=lambda row: (row["saves"] is not None, -(row["saves"] or 0), row["product_name"]))
    out["skills"] = _skills_that_help(worth_making, at_first)
    for row in worth_making:
        split, able = row.pop("split"), row.pop("able")
        if not any(c["can_do"] for c in able):
            out["cannot"].append((row["product_name"], ", ".join(
                f"{m['name']} {m['required']}" for m in (able[0]["missing"] if able else [])[:3])))
            continue
        able = [c for c in build_plan.suggest_characters(
                    row["blueprint_type_id"], build_plan.MANUFACTURING, characters, free_slots=free)
                if c["character_id"] in {a["character_id"] for a in able}]
        jobs, left = build_plan.give_out(split, able, free)
        has_a_slot = bool(jobs)
        jobs = jobs or what_to_start.as_if_there_were_slots(split, able)
        te = row.pop("te")
        for job in jobs:
            job["seconds"] = job_seconds(cur, row["blueprint_type_id"], build_plan.MANUFACTURING, job["runs"], job["character_id"], te)
        runs = sum(job["runs"] for job in jobs)
        row.update(jobs=jobs, runs=runs, units=runs * row["units_per_run"], batch_cost=runs * row["build_cost"],
                   saves=None if row["saves"] is None else row["saves"] * runs / sum(split),
                   takes=None if any(j["seconds"] is None for j in jobs) else max(j["seconds"] for j in jobs))
        out["rows" if has_a_slot else "more"].append(row)
        if has_a_slot:
            free = left
            out["cost"] += row["batch_cost"]
            out["earns"] += row["saves"] or 0.0
    out["no_blueprint"] = blueprints_to_buy(cur, out["no_blueprint"], hub_name, hub_caches, corp_ids, characters)
    conn.close()
    out["slots_used"] = sum(len(row["jobs"]) for row in out["rows"])
    return out
