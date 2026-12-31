"""
what_to_start.py -- fill the free job slots with what is worth building
(2026-12-24).

The maintainer: "lets keep building out more. What is the next step?" On his own data
that afternoon 40 of 48 manufacturing slots were empty, and over the two
weeks before about three had been in use. He had the blueprints for 32 items
that sell at a profit and that he had none of: not in a hangar, not up for
sale, not in a job.

WHAT WAS MISSING BETWEEN TWO PAGES. Opportunities ranks one blueprint at a
time and doesn't know what he has left of it or who has a slot. The Build
Plan knows both, but only for what he has put on it. This picks: which items,
how many runs of each, and who starts them.

NOTHING IS WORKED OUT HERE THAT SOMETHING ELSE WORKS OUT ALREADY. What a run
costs and earns is industry_calculator.scan_manufacturing_opportunities. How
many of a day's sales are his is market_share. What is left of an item is
restock.stock_position. How many jobs it takes is blueprints.job_plan. Who can
run it is build_plan.suggest_characters.

HOW MANY. Enough to have his "days of stock" (restock.get_target_cover_days,
a week) of what he could expect to sell, on top of what he has. A run makes
what it makes, so an item that sells one a month still comes to one: that is
left out when even one run would take MAX_DAYS_TO_SELL to go.

WHAT IT EARNS is after sales tax, broker fee and what repricing the order
usually costs him (standing_orders.reprice_drag). "He reprices by hand, and
often": on something that makes two per cent, that is all of it.

WHICH FIRST. The one that earns the most inside that week for each job of it.
Not by margin per cent, which puts a 300% margin on something that sells twice
a month on top; not by the whole batch, which would reward a run for making
more than anybody will buy; and not without the jobs, or six of a thin item
come before one of a better one.

A JOB COUNTS AS TEN HOURS AT THE LEAST (AWAY_HOURS). This went by the hour a
slot is busy, as if he started the next one the moment one ended, and so three
railguns in ninety minutes came before a day's work that earns four times as
much. The maintainer, 2026-12-25: "it doesn't seem to pull that many items. The ones it
does pull are mostly ones that are one off high markups". He starts jobs 1.4
times a day, about four at a go, with 40 of 48 slots empty. What there is
little of is not hours in a slot, it is jobs he starts.

A PRICE FAR ABOVE NORMAL IS NOT WHAT HE WILL GET, which is the other half of
that. Of the seven it showed him four were at one. Of everything he can build,
every time it stood 30% or more above its normal price at Dodixie in the last
fifteen months, about a third of the difference was gone one to two weeks later (the middle one
of 3,971; a quarter of them had lost three quarters of it). So that much comes
off here (as_expected), before anything is picked. The other pages show today's
price and say that it is high.

ALL OF IT IS SHOWN. What there is no slot for used to be a number at the bottom.
With his Build Plan holding 34 of 43 free slots that was 67 things out of 74.
They are in "more" now, worked out like the rest.

FOR WHICH HUB (2026-12-25). Everything here went by the one hub he picks at
the top, while Where to sell had just shown that others pay a quarter more for
a good part of what he makes. So an item is made for the hub it would earn the
most at in those days (at_best_hub), out of the ones he sells at. Its price,
its fees and how fast it goes are then that hub's. The materials stay the
picked hub's: that is where he buys them.

Another hub than the picked one has to be worth hauling to, twice over, by
where_to_sell.worth_the_trip: a week of it earns a tenth and a million more
than a week here, and the batch itself would sell for that much more there.
The second is what Where to sell will ask when it is built. A thing that costs
9 to make and sells for 10 here and 10.5 there earns half as much again there,
and Where to sell would rightly say to leave it here.

And it has to be so at that hub's NORMAL price, when today's is far above it
(pricing.at_normal_price). The best of six prices is often the one that is a
fluke, and this one has to last until the thing is built and brought there.

What he has up for sale at another hub is spoken for, as much of it as sells
there in his days of stock: that doesn't count as stock for this one. The rest
does: he had 468 Tracking Computer I up at Jita that day, where about 350 would
go in a week, and the other 118 can be taken to Hek as well as new ones can.
What is in a hangar or a job could still go to any of them and counts for each.

WHAT IT DOES NOT KNOW: how much ISK he has. He can give it an amount to stay
within.

The science slots are what_to_invent.py.
"""
import math

import build_plan
import db
import industry_calculator
import market_share
import market_universe
import report
import restock
import standing_orders
import station_trading
import where_to_sell
from industry_calculator import blueprints as _blueprints
from industry_calculator.job_time import job_seconds

# Even one run of it would be on the market for longer than this.
MAX_DAYS_TO_SELL = 30
# Earning less than this on what it costs to build is not worth a job. He
# put the bar for building a part at 10% because "5% was not worth the extra
# job in practice" (2026-10-25), and a price that drops a little while the
# job runs eats up less than that.
MIN_RETURN = 0.05
# A finished job keeps its slot until he collects it: 2.8 hours in the middle
# of 700 of his, under 10 for nine in ten. Without it, forty-minute jobs look
# like they could be run forty times a day.
COLLECT_HOURS = 3

# He starts new ones about every ten hours: that is the middle one of the gaps
# between the 81 times he did in the 60 days to 2026-12-25.
AWAY_HOURS = 10
# Of what a price is above normal when that is a lot, the part that was still
# there five to fourteen days later.
RISE_KEPT = 0.67

OTHER_HUBS_SETTING_KEY = "start_other_hubs"
# How well a thing sells at the other hubs is looked up again after this long.
# That is five hundred items at each, and a few dozen fit in after a refresh.
OTHER_HUBS_MAX_AGE_SECONDS = 7 * 24 * 60 * 60


def other_hubs():
    """Whether it looks at his other hubs too. He can turn that off under Options."""
    return db.get_setting(OTHER_HUBS_SETTING_KEY, "1") == "1"


def set_other_hubs(on):
    db.set_setting(OTHER_HUBS_SETTING_KEY, "1" if on else "0")


def best_of_each(opportunities):
    """
    {product: row}, one each: the blueprint that makes it for the least, out of
    those with a copy that isn't in a job. For rows of Opportunities.
    """
    best = {}
    for row in opportunities:
        current = best.get(row["product_type_id"])
        if not row.get("all_copies_in_use") and (current is None or row["net_margin"] > current["net_margin"]):
            best[row["product_type_id"]] = row
    return best


def pays(row):
    """Whether it sells, at a profit after fees."""
    return row["net_margin"] > 0 and bool(row["yours_per_day"])


def enough_or_slow(row, have, units, cover_days):
    """"stocked", "slow" or None: whether to make more of it, `units` at the least."""
    if have["total"] >= row["yours_per_day"] * cover_days:
        return "stocked"
    return "slow" if units / row["yours_per_day"] > MAX_DAYS_TO_SELL else None


def _a_week(sold, have, units, cost, cover_days):
    """
    (how many to make, what they would earn in his days of stock) with
    industry_calculator.selling's figures for one hub, or None when it is not
    worth making for that one.
    """
    if (not pays(sold) or enough_or_slow(sold, have, units, cover_days)
            or sold["net_margin"] < cost * MIN_RETURN):
        return None
    short = sold["yours_per_day"] * cover_days - have["total"]
    batch = math.ceil(short / units) * units
    return batch, min(batch, short) * sold["net_margin"] / units


def as_expected(sold):
    """
    industry_calculator.selling's figures for when it will be sold, which are
    today's unless today's price is far above normal: then RISE_KEPT of the
    difference is left, and "today" has {"price", "net_margin"} as they are now.
    """
    normal = sold["at_normal"]
    if not normal:
        return {**sold, "today": None}
    price = normal["price"] + (sold["sell_price"] - normal["price"]) * RISE_KEPT
    return {**sold, "sell_price": price, "repricing": sold["repricing"] * price / sold["sell_price"],
            "net_margin": normal["net_margin"] + (sold["net_margin"] - normal["net_margin"]) * RISE_KEPT,
            "today": {"price": sold["sell_price"], "net_margin": sold["net_margin"]}}


def _at_normal_price(sold):
    """The same figures at the item's normal price there, when today's is far above that."""
    normal = sold["at_normal"]
    return {**sold, "sell_price": normal["price"], "net_margin": normal["net_margin"]} if normal else sold


def at_best_hub(home, cover_days):
    """
    pick(row, have, units, cost) -> (row, have) for the hub that item is best
    made for. units is what the least he can make of it comes to, a run or an
    invented copy, and cost what they cost: what the row's figures are for.

    The row has that hub's figures (industry_calculator.selling, as_expected), and
        sell_hub    its name
        instead     None when that is home. Otherwise {"a_week", "price",
                    "home_a_week"}: what a week of it would earn there, and
                    today's price and the week at home. The last is None when
                    it isn't worth making for home, and both are when nobody
                    is selling any there
        unchecked   whether it might pay somewhere, if anybody had looked up
                    how many sell there
    A row that has "none_here" (scan_manufacturing_opportunities) can only be
    for another hub: with "instead" None it is worth making for none of them.

    and have is without what the other hubs will need of what he has up for
    sale there, which is then "elsewhere".
    """
    if not other_hubs():
        return lambda row, have, units, cost: (
            {**as_expected(row), "sell_hub": home, "instead": None, "unchecked": _nobody_looked(row, cost)},
            {**have, "elsewhere": 0})
    names = where_to_sell.hubs(home)
    books = station_trading.peek_recent_hub_caches() or {}
    shares = market_share.measure()
    listed = where_to_sell.listed_at_hubs()

    def left_for(name, type_id, have):
        elsewhere = 0
        for hub, units in listed.get(type_id, {}).items():
            if hub != name:
                region_id = market_universe.HUBS[hub]
                a_day = standing_orders.yours_per_day(
                    region_id, type_id, standing_orders.sellability(region_id, type_id)["volume"], shares)
                elsewhere += min(units, int((a_day or 0) * cover_days))
        return {**have, "listed": have["listed"] - elsewhere, "total": have["total"] - elsewhere, "elsewhere": elsewhere}

    def pick(row, have, units, cost):
        type_id = row["product_type_id"]

        def batch_at(name, batch):
            """What Where to sell would say they bring there, None when it can't."""
            return where_to_sell.at_hub(name, type_id, batch, listed.get(type_id, {}).get(name, 0),
                                        books.get(name, {}).get(type_id, {}).get("sell"), shares)["worth"]
        none_here = row.get("none_here")
        best, unchecked = as_expected(row), _nobody_looked(row, cost)
        here = None if none_here else _a_week(best, left_for(home, type_id, have), units, cost, cover_days)
        most = here and here[1]
        chosen = home
        for name in names[1:]:
            sold = industry_calculator.selling(
                name, type_id, books.get(name, {}).get(type_id), units, cost, shares, one_run=row["units_per_run"])
            if sold is None:
                continue
            unchecked = unchecked or _nobody_looked(sold, cost)
            as_usual, left = _at_normal_price(sold), left_for(name, type_id, have)
            there = _a_week(as_usual, left, units, cost, cover_days)
            if (there and there[1] > (most or 0) and where_to_sell.worth_the_trip(there[1], here and here[1])
                    and where_to_sell.worth_the_trip(
                        batch_at(name, there[0]) * as_usual["sell_price"] / sold["sell_price"], batch_at(home, there[0]))):
                best, most, chosen = as_expected(sold), there[1], name
        have = left_for(chosen, type_id, have)
        return ({**row, **best, "sell_hub": chosen, "unchecked": unchecked,
                 "instead": None if chosen == home else {
                     "a_week": _a_week(best, have, units, cost, cover_days)[1],
                     "price": None if none_here else row["sell_price"], "home_a_week": here and here[1]}}, have)
    return pick


def hubs_besides(home):
    """The other hubs a thing may be made for, for the two scans' other_hubs."""
    return where_to_sell.hubs(home)[1:] if other_hubs() else []


def not_for_here(out, row, planned):
    """Whether nobody sells it at the picked hub and it isn't worth making for another. It is then on one of out's lists."""
    if not row.get("none_here") or row["instead"]:
        return False
    out["planned" if planned else "unchecked" if row["unchecked"] else "none_here"].append(row["product_name"])
    return True


def _nobody_looked(sold, cost):
    return sold["sellability"] == standing_orders.SELLABILITY_UNCHECKED and sold["net_margin"] >= cost * MIN_RETURN


def wants_history(home):
    """
    [(region_id, type_ids, how old)] of the sales it needs to know at the other
    hubs, for standing_orders.top_up_buildable_history: of what he could build,
    whatever somebody is selling there now.
    """
    books = station_trading.peek_recent_hub_caches()
    if not books or not other_hubs():
        return []
    made = industry_calculator.buildable_products()
    return [(market_universe.HUBS[name],
             {t for t in made if t in books.get(name, {})
              and industry_calculator.sale_price(books[name][t].get("sell"), name, t)[0] is not None},
             OTHER_HUBS_MAX_AGE_SECONDS) for name in where_to_sell.hubs(home)[1:]]


def repricing(row, units):
    """What keeping an order for this many the cheapest until it is gone will cost him."""
    drag = standing_orders.reprice_drag(
        units * row["sell_price"], market_share.days_to_sell(units, row["yours_per_day"], 1),
        location_id=market_universe.HUB_STATIONS.get(row["sell_hub"])) if units else None
    return drag["total"] if drag else 0.0


def hours_of_slots(seconds):
    """
    [seconds of one job, None when unknown] for each candidate -> how much of
    the slots each candidate takes up, in hours, over all its jobs: from when he
    starts one until he collects it, or until he would start the next one if
    that is later. A job nobody has the time of counts as the average of the
    ones that are known, so not knowing puts it neither first nor last.
    """
    known = [s for jobs in seconds for s in jobs if s is not None]
    usual = sum(known) / len(known) if known else 0
    return [sum(max(AWAY_HOURS, (usual if s is None else s) / 3600 + COLLECT_HOURS) for s in jobs) for jobs in seconds]


def as_if_there_were_slots(sizes, able):
    """build_plan.give_out, for what there is no slot for: who it would go to."""
    return build_plan.give_out(sizes, able, {c["character_id"]: len(sizes) for c in able})[0]


def in_order(out):
    """choose's answer, both lists with what earns the most first."""
    for rows in (out["rows"], out["more"]):
        rows.sort(key=lambda r: (-r["batch_earns"], r["product_name"]))
    out["waiting"] = [r["product_name"] for r in out["more"]]
    out["slots_used"] = sum(len(r["jobs"]) for r in out["rows"])
    return out


def choose(hub_name, character_id=None, exclude_abyssal=False, isk_limit=None, plan_first=True):
    """
    {"rows", "more", "slots_free", "plan_jobs", "plan_kept", "slots_total", "slots_used", "cost", "earns",
     "waiting", "planned", "stocked", "slow", "thin", "cannot", "too_dear",
     "unchecked", "no_parts", "none_here"}, or None when the hub's prices aren't loaded.

    rows, the one that earns most first, is an Opportunities row each with,
    on top:
        runs         to start now, over all its jobs
        units        what they make
        jobs         [{"character_id", "who", "runs", "seconds"}], one per
                     job. seconds is None when EVE's time isn't here.
        takes        the longest of them
        batch_cost, batch_earns   for those runs, the second after fees
                     and repricing
        repricing    how much of that it was expected to cost
        sell_hub, instead   the hub it is for: at_best_hub
        have         stock_position: what there is of it already, less what is
                     up for sale at another hub
        lasts_days   how long what he has and what this makes would last
        runs_wanted  what a week of sales takes, when that is more than runs

    plan_jobs is how many jobs his Build Plan is waiting to start, and
    plan_kept how many of those there are slots for. With plan_first they get
    them before anything here does (build_plan.hand_out): he has decided on
    them already, and without it a list he has just put on the plan would be
    followed by another one for the same slots.

    more is the same kind of rows for what is worth it and nobody who can run it
    has a slot left for, with who would be the best for it. waiting has their
    names. slots_used, cost and earns are without them.

    The rest say what is not in either. planned: on the Build Plan already, which is
    where he decides about those. stocked: a week of it or more. slow:
    see MAX_DAYS_TO_SELL. thin: see MIN_RETURN.
    cannot: [(name, what is missing)] when none of
    his characters has the skills. too_dear: over isk_limit. unchecked:
    nobody has looked up whether it sells. no_parts: nobody is selling what
    it is made of. none_here: nobody is selling any at this hub, and it isn't
    worth making for another.
    """
    opportunities = industry_calculator.scan_manufacturing_opportunities(
        hub_name, exclude_abyssal=exclude_abyssal, character_id=character_id, other_hubs=hubs_besides(hub_name))
    if opportunities is None:
        return None
    best = best_of_each(industry_calculator.combine_opportunities_by_blueprint(opportunities))

    characters = db.list_characters(active_only=True)
    slots = {c["character_id"]: industry_calculator.get_job_slot_status(c["character_id"])
             for c in characters}
    free = {who: status["manufacturing_slots_free"] for who, status in slots.items()}
    out = {"rows": [], "more": [], "waiting": [], "planned": [], "stocked": [], "slow": [], "thin": [], "cannot": [],
           "unchecked": [], "no_parts": [], "none_here": [],
           "too_dear": [], "slots_free": sum(free.values()), "cost": 0.0, "earns": 0.0,
           "slots_total": sum(s["manufacturing_slots_total"] for s in slots.values())}

    on_the_plan = build_plan.open_plan_products(with_suggestions=True, with_materials=True)
    _jobs, left, out["plan_jobs"] = build_plan.hand_out(
        on_the_plan.values(), (build_plan.MANUFACTURING,), free)
    out["plan_kept"] = sum(free.values()) - sum(left.values())
    if plan_first:
        free = left
    cover_days = restock.get_target_cover_days()
    conn = db.get_connection()
    cur = conn.cursor()
    corp_ids = tuple(report._corp_ids_in_scope(cur, character_id))
    in_use = set(_blueprints.get_blueprint_item_ids_in_use(cur))

    whose_skills = character_id or db.get_primary_character_id()
    pick = at_best_hub(hub_name, cover_days)
    wanted = []
    for type_id, row in best.items():
        name, per_run = row["product_name"], row["units_per_run"]
        row, have = pick(row, restock.stock_position(
            cur, type_id, corp_ids, in_flight=build_plan._in_flight(cur, type_id, corp_ids)), per_run, row["build_cost"])
        if not_for_here(out, row, type_id in on_the_plan):
            continue
        if not pays(row):
            if row["unchecked"]:
                out["unchecked"].append(name)
            continue
        if type_id in on_the_plan:
            out["planned"].append(name)
            continue
        why_not = enough_or_slow(row, have, per_run, cover_days)
        if why_not:
            out[why_not].append(name)
            continue
        short = row["yours_per_day"] * cover_days - have["total"]
        runs_wanted = math.ceil(short / per_run)

        def in_jobs(runs):
            plan = _blueprints.job_plan(
                cur, row["blueprint_type_id"], runs, corp_ids,
                material_efficiency=row["material_efficiency"], in_use=in_use)
            # Fewer when it is more than his free copies have runs for.
            return plan, plan["run_split"][:plan["jobs"]] if plan["short_by"] else plan["run_split"]
        plan, split = in_jobs(runs_wanted)
        runs = sum(split)
        if runs:
            there_are, row = industry_calculator.cost_of_runs(row, runs, hub_name)
            if not there_are:
                out["no_parts"].append(name)
                continue
            if there_are < runs:
                plan, split = in_jobs(there_are)
        units = sum(split) * per_run
        # The row has repricing for a week of stock in it. This is for what he
        # really starts.
        each = (row["net_margin"] + row["repricing"]) / per_run - repricing(row, units) / units if units else 0
        if each * per_run < row["build_cost"] * MIN_RETURN:
            out["thin"].append(name)
            continue
        time_efficiency = plan["time_efficiency"] or 0
        wanted.append({
            "row": row, "have": have, "runs_wanted": runs_wanted, "split": split, "te": time_efficiency,
            "in_a_week": min(units, short) * each,
            "seconds": [job_seconds(cur, row["blueprint_type_id"], build_plan.MANUFACTURING, runs,
                                    whose_skills, time_efficiency) for runs in split]})
    for w, hours in zip(wanted, hours_of_slots([w["seconds"] for w in wanted])):
        w["per_hour"] = w["in_a_week"] / hours
    # The name last, so that two that earn the same come out the same way twice.
    wanted.sort(key=lambda w: (-w["per_hour"], w["row"]["product_name"]))

    for w in wanted:
        row, have, runs_wanted = w["row"], w["have"], w["runs_wanted"]
        able = [c for c in build_plan.suggest_characters(
                    row["blueprint_type_id"], build_plan.MANUFACTURING, characters, free_slots=free)
                if row["is_corp_owned"] or c["character_id"] == row["character_id"]]
        if not any(c["can_do"] for c in able):
            missing = able[0]["missing"] if able else []
            out["cannot"].append((row["product_name"], ", ".join(
                f"{m['name']} {m['required']}" for m in missing[:3])))
            continue

        jobs, left = build_plan.give_out(w["split"], able, free)
        has_a_slot = bool(jobs)
        if not has_a_slot:
            jobs = as_if_there_were_slots(w["split"], able)
        runs = sum(job["runs"] for job in jobs)
        cost = runs * row["build_cost"]
        if has_a_slot and isk_limit is not None and out["cost"] + cost > isk_limit:
            out["too_dear"].append(row["product_name"])
            continue
        units = runs * row["units_per_run"]
        for job in jobs:
            job["seconds"] = job_seconds(cur, row["blueprint_type_id"], build_plan.MANUFACTURING,
                                         job["runs"], job["character_id"], w["te"])
        drag = repricing(row, units)
        earns = runs * (row["net_margin"] + row["repricing"]) - drag
        if has_a_slot:
            free = left
            out["cost"] += cost
            out["earns"] += earns
        out["rows" if has_a_slot else "more"].append({
            **row, "runs": runs, "units": units, "jobs": jobs, "have": have,
            "takes": None if any(j["seconds"] is None for j in jobs) else max(j["seconds"] for j in jobs),
            "batch_cost": cost, "batch_earns": earns, "repricing": drag,
            "lasts_days": (have["total"] + units) / row["yours_per_day"],
            "runs_wanted": runs_wanted if runs_wanted > runs else None})
    conn.close()
    return in_order(out)
