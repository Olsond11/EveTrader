"""
what_to_invent.py -- fill the free science slots with the Tech 2 blueprints
worth inventing (2026-12-24).

The other half of what_to_start.py, which can only pick from blueprints he has.
On his data the day it was written, 75 of the 150 things he could invent would
pay, and for 67 of those he had no copies and under a week of stock, while 15
of his 49 science slots stood empty.

Potential inventions already says what each one earns. This adds how many
attempts, which job comes first, who starts it, and what he has enough of.
Nothing is worked out here that something else works out already:
    what a success costs and earns   scan_potential_inventions
    how many attempts, and whether
    the T1 blueprint must be copied
    first                            build_plan.expand_steps
    what is left of an item          restock.stock_position
    who can run it                   build_plan.suggest_characters
    how long a job takes             job_time.job_seconds
How many of an item are worth having, which hub it is for, what counts as too
slow or too thin, and which goes first are what_to_start's rules.

ONE JOB PER ROW: THE ONE HE CAN START NOW. Inventing uses up runs of a T1
copy. Has he got them, the job is to invent with them. Has he none, or hardly
any, it is to copy the original, and the inventing comes after; both count
towards how long it keeps a slot busy and what it costs.

A DECRYPTOR is counted in when the row says it is worth its price
(industry_calculator.decryptors): fewer attempts, and more runs on a copy.

SUCCESSES ARE AN AVERAGE. Eight attempts at 40% are three copies and a bit in
the long run and could be none this time, so units and earnings are what to
expect, never a promise.
"""
import math

import build_plan
import db
import industry_calculator
import report
import restock
import what_to_start
from industry_calculator import blueprints as _blueprints
from industry_calculator import job_count
from industry_calculator.job_time import job_seconds

COPY, INVENT = build_plan.COPYING, build_plan.INVENTION


def _science_steps(steps):
    """(runs to copy, attempts to make) out of build_plan.expand_steps."""
    runs = {step["activity_id"]: step["runs"] for step in steps}
    return runs.get(COPY, 0), runs.get(INVENT, 0)


def _copying_fee(row, runs):
    """What EVE charges for copying that many runs of its T1 blueprint, or None."""
    fee = industry_calculator.estimate_install_cost(
        row["source_blueprint_type_id"], runs, row["system_id"], activity_id=COPY)
    return fee["total"] if fee else None


def _sizes(attempts, to_copy, copies, original_free):
    """
    (the job to start, how many runs each) or None when there is none he can.

    On the T1 copies he has, unless they are only good for the smaller half of
    it: two runs left on an old copy are not worth a slot and a trip when the
    original can be copied for all of it.
    """
    now = attempts - to_copy
    if original_free and to_copy > now:
        return COPY, [to_copy]
    if now > 0:
        return INVENT, job_count.job_run_split(now, copies)
    return None


def choose(hub_name, character_id=None, isk_limit=None, plan_first=True):
    """
    What what_to_start.choose returns, for the science slots; None when the
    hub's prices aren't loaded. The lists of names mean the same, plus
        ready    he has the T2 copies already: they are on the build side
        running  enough attempts are under way
        busy     no T1 copy is free, and the original is in a job

    rows are Potential inventions rows, one per item, each with on top:
        activity     COPY or INVENT, the job to start now
        jobs         [{"character_id", "who", "runs", "seconds"}]. runs are
                     attempts, or runs to copy
        takes        the longest of those, None when unknown
        invent_takes how long the inventing takes after a copying job
        attempts     over everything, started now or after the copying
        attempts_wanted  what a week of sales takes, when that is more
        successes, units  to expect of them
        plan_units   what to put on the Build Plan for as many attempts as that
        lasts_days   how long what he has and those units would last
        invent_cost  the copying fee and every attempt
        copying_fee  the first of those. None when it can't be worked out and
                     isn't in there
        build_cost   building what comes out of it, later
        batch_earns  after all of that, fees and repricing
        repricing    how much of that it was expected to cost
    """
    found = industry_calculator.scan_potential_inventions(
        hub_name, character_id=character_id, other_hubs=what_to_start.hubs_besides(hub_name))
    if found is None:
        return None
    characters = db.list_characters(active_only=True)
    slots = {c["character_id"]: industry_calculator.get_job_slot_status(c["character_id"])
             for c in characters}
    free = {who: status["science_slots_free"] for who, status in slots.items()}
    out = {"rows": [], "more": [], "waiting": [], "planned": [], "stocked": [], "slow": [], "thin": [], "cannot": [],
           "ready": [], "running": [], "busy": [], "too_dear": [], "unchecked": [], "none_here": [],
           "slots_free": sum(free.values()), "cost": 0.0, "earns": 0.0,
           "slots_total": sum(s["science_slots_total"] for s in slots.values())}

    on_the_plan = build_plan.open_plan_products(with_suggestions=True)
    _jobs, left, out["plan_jobs"] = build_plan.hand_out(on_the_plan.values(), (COPY, INVENT), free)
    out["plan_kept"] = sum(free.values()) - sum(left.values())
    if plan_first:
        free = left
    cover_days = restock.get_target_cover_days()
    whose_skills = character_id or db.get_primary_character_id()
    conn = db.get_connection()
    cur = conn.cursor()
    corp_ids = tuple(report._corp_ids_in_scope(cur, character_id))
    in_use = set(_blueprints.get_blueprint_item_ids_in_use(cur))

    pick = what_to_start.at_best_hub(hub_name, cover_days)
    wanted = []
    for row in found:
        # The least that can come out of it is one copy.
        type_id, name, a_copy_makes = row["product_type_id"], row["product_name"], row["total_units_produced"]
        row, have = pick(row, restock.stock_position(
            cur, type_id, corp_ids, in_flight=build_plan._in_flight(cur, type_id, corp_ids)),
            a_copy_makes, row["total_build_cost"])
        if what_to_start.not_for_here(out, row, type_id in on_the_plan):
            continue
        if not what_to_start.pays(row):
            if row["unchecked"]:
                out["unchecked"].append(name)
            continue
        if type_id in on_the_plan:
            out["planned"].append(name)
            continue
        why_not = what_to_start.enough_or_slow(row, have, a_copy_makes, cover_days)
        if why_not:
            out[why_not].append(name)
            continue
        short = row["yours_per_day"] * cover_days - have["total"]
        source = row["source_blueprint_type_id"]
        decryptor = row["decryptor"]["key"] if row["decryptor"] else None
        steps = build_plan.expand_steps(cur, type_id, math.ceil(short), corp_ids, decryptor)
        to_copy, attempts = _science_steps(steps)
        if not attempts:
            out["running" if any(s["activity_id"] == INVENT for s in steps) else "ready"].append(name)
            continue
        job = _sizes(attempts, to_copy,
                     *_blueprints.free_copy_runs(cur, source, corp_ids, in_use=in_use))
        if job is None:
            out["busy"].append(name)
            continue
        activity, sizes = job

        units = attempts * row["chance"] * a_copy_makes
        repricing = what_to_start.repricing(row, units)
        # As on the build side: the row's own is for a week of stock.
        each = (row["net_margin"] + row["repricing"]) / a_copy_makes - repricing / units
        if each * a_copy_makes < row["total_build_cost"] * what_to_start.MIN_RETURN:
            out["thin"].append(name)
            continue
        to_do = [(COPY, to_copy), (INVENT, attempts)] if activity == COPY else [(INVENT, n) for n in sizes]
        wanted.append({
            "row": row, "have": have, "activity": activity, "sizes": sizes, "attempts": attempts,
            "short": math.ceil(short), "each": each, "repricing_each": repricing / units,
            "in_a_week": min(units, short) * each,
            "busy": [job_seconds(cur, source, what, runs, whose_skills) for what, runs in to_do]})
    for w, hours in zip(wanted, what_to_start.hours_of_slots([w["busy"] for w in wanted])):
        w["per_hour"] = w["in_a_week"] / hours
    wanted.sort(key=lambda w: (-w["per_hour"], w["row"]["product_name"]))

    for w in wanted:
        row, activity = w["row"], w["activity"]
        source, name = row["source_blueprint_type_id"], row["product_name"]

        def able(what):
            return [c for c in build_plan.suggest_characters(
                        source, what, characters, free_slots=free,
                        decryptor=row["decryptor"]["key"] if row["decryptor"] else None)
                    if row["character_id"] in (None, c["character_id"])]
        inventors = able(INVENT)
        who_can = inventors if activity == INVENT else able(COPY)
        if not any(c["can_do"] for c in inventors) or not any(c["can_do"] for c in who_can):
            lacking = next((c for c in inventors + who_can if not c["can_do"]), {"missing": []})
            out["cannot"].append((name, ", ".join(
                f"{m['name']} {m['required']}" for m in lacking["missing"][:3])))
            continue
        jobs, left = build_plan.give_out(w["sizes"], who_can, free)
        has_a_slot = bool(jobs)
        if not has_a_slot:
            jobs = what_to_start.as_if_there_were_slots(w["sizes"], who_can)

        started = sum(job["runs"] for job in jobs)
        attempts = w["attempts"] if activity == COPY else started
        successes = attempts * row["chance"]
        units = successes * row["total_units_produced"]
        copying_fee = _copying_fee(row, started) if activity == COPY else 0.0
        cost = (copying_fee or 0.0) + successes * row["invention_cost"]
        if has_a_slot and isk_limit is not None and out["cost"] + cost > isk_limit:
            out["too_dear"].append(name)
            continue

        for job in jobs:
            job["seconds"] = job_seconds(cur, source, activity, job["runs"], job["character_id"])
        earns = units * w["each"] - (copying_fee or 0.0)
        if has_a_slot:
            free = left
            out["cost"] += cost
            out["earns"] += earns
        out["rows" if has_a_slot else "more"].append({
            **row, "activity": activity, "jobs": jobs, "attempts": attempts, "have": w["have"],
            "attempts_wanted": w["attempts"] if w["attempts"] > attempts else None,
            "takes": None if any(j["seconds"] is None for j in jobs) else max(j["seconds"] for j in jobs),
            "invent_takes": (job_seconds(cur, source, INVENT, attempts, jobs[0]["character_id"])
                             if activity == COPY else None),
            "plan_units": (w["short"] if attempts == w["attempts"]
                           else max(1, int(successes)) * row["total_units_produced"]),
            "successes": successes, "units": units, "copying_fee": copying_fee, "invent_cost": cost,
            "build_cost": successes * (row["manufacturing_material_cost"] + row["manufacturing_install_cost"]),
            "batch_earns": earns, "repricing": units * w["repricing_each"],
            "lasts_days": (w["have"]["total"] + units) / row["yours_per_day"]})
    conn.close()
    return what_to_start.in_order(out)
