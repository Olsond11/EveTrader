"""
my_jobs.py -- the job slots of every character, one login at a time
(2026-12-24).

Over the month before it was written about two of his 48 manufacturing slots
were busy, with 31 jobs waiting on his Build Plan. The app had when every job
ends and no page that said so: what has finished was only to be found by
logging every character in.

So for each character: what to COLLECT, what to START, what is RUNNING. The
first and the last are EVE's own list of jobs. What to start is his Build
Plan's (build_plan.hand_out says who gets which), because those he has decided
on; What to start, the tab, is where he decides.

A JOB IS FINISHED WHEN ITS END HAS PASSED. EVE says "active" for a while after
that, and "ready" when it notices.

THE SLOTS OF FINISHED JOBS COUNT AS FREE HERE, and nowhere else: he is told to
collect those first, and then they are.

EVE's list is a few minutes old, so a job he has just collected stays in
"collect" until the next refresh.
"""
import collections
import datetime
import threading
import time
import traceback

import app_window
import build_plan
import db
import industry_calculator
from industry_calculator.constants import COPYING_ACTIVITY_ID, INVENTION_ACTIVITY_ID, MANUFACTURING_ACTIVITY_ID
from industry_calculator.skills import STILL_OCCUPYING_SLOT_STATUSES

DOING = {1: "Manufacture", 3: "TE research", 4: "ME research", 5: "Copy", 8: "Invent", 9: "React", 11: "React"}
SCIENCE = (COPYING_ACTIVITY_ID, INVENTION_ACTIVITY_ID)

TELL_KEY = "tell_when_jobs_finish"      # "1" unless Settings says no
LOOK_EVERY_SECONDS = 30
NAME_AT_MOST = 4                        # in one message

# EVE's list, both halves of it: a job reported through both is one job.
_JOBS = f"""
    SELECT job_id, character_id, activity_id, blueprint_type_id, product_type_id, runs, status, end_date, facility_id
    FROM character_industry_jobs WHERE status IN ({{0}})
    UNION
    SELECT job_id, installer_id, activity_id, blueprint_type_id, product_type_id, runs, status, end_date, facility_id
    FROM corporation_industry_jobs WHERE status IN ({{0}})
""".format(", ".join(f"'{status}'" for status in STILL_OCCUPYING_SLOT_STATUSES))


def _utc(moment):
    return datetime.datetime.fromtimestamp(moment, datetime.timezone.utc)


def in_slots(now=None):
    """
    Every job that has a slot of one of his characters, the one that ends first
    first: [{"job_id", "character_id", "who", "doing", "activity_id", "name",
    "runs", "makes", "place", "ends", "seconds_left", "finished"}].

    seconds_left is below zero for one that has finished. makes is how many come
    out of a manufacturing job, and None for the rest. A corporation's job
    belongs to whoever started it, so one of somebody else's isn't here.
    """
    now = time.time() if now is None else now
    conn = db.get_connection()
    rows = conn.execute(f"""
        SELECT j.job_id, j.character_id, c.name, j.activity_id, j.runs, j.status, j.end_date,
               COALESCE(made.name, blueprint.name), p.quantity, s.name
        FROM ({_JOBS}) j
        JOIN characters c ON c.character_id = j.character_id AND c.is_active = 1
        LEFT JOIN items made ON made.type_id = j.product_type_id
        LEFT JOIN items blueprint ON blueprint.type_id = j.blueprint_type_id
        LEFT JOIN sde_blueprint_products p ON p.blueprint_type_id = j.blueprint_type_id
             AND p.activity_id = j.activity_id AND p.product_type_id = j.product_type_id
        LEFT JOIN stations s ON s.location_id = j.facility_id
        ORDER BY j.end_date, j.job_id""").fetchall()
    conn.close()
    out = []
    for job_id, character_id, who, activity_id, runs, status, end_date, name, per_run, place in rows:
        ends = datetime.datetime.fromisoformat(end_date.replace("Z", "+00:00"))
        left = (ends - _utc(now)).total_seconds()
        out.append({
            "job_id": job_id, "character_id": character_id, "who": who, "activity_id": activity_id,
            "doing": DOING.get(activity_id, "Job"), "name": name or "an item EVE hasn't named", "runs": runs,
            "makes": runs * per_run if activity_id == MANUFACTURING_ACTIVITY_ID and per_run else None,
            "place": place, "ends": ends, "seconds_left": left,
            "finished": status == "ready" or (status == "active" and left <= 0)})
    return out


def how_many_finished():
    """For the side menu, on every page: nothing but this one count."""
    conn = db.get_connection()
    count = conn.execute(f"""
        SELECT COUNT(*) FROM ({_JOBS}) j JOIN characters c ON c.character_id = j.character_id AND c.is_active = 1
        WHERE j.status = 'ready' OR (j.status = 'active' AND j.end_date <= ?)""",
        (_utc(time.time()).strftime("%Y-%m-%dT%H:%M:%SZ"),)).fetchone()[0]
    conn.close()
    return count


def _start_rows(jobs):
    """Jobs of the same step and size as one row, with "jobs" how many of them there are."""
    rows = collections.OrderedDict()
    for job in jobs:
        key = job["item"]["id"], job["activity_id"], job["step"]["blueprint_type_id"], job["runs"]
        row = rows.setdefault(key, {**job, "jobs": 0})
        row["jobs"] += 1
    return list(rows.values())


def by_character(hub_name, now=None):
    """
    {"characters", "finished", "running", "next", "no_slot"}. characters is one
    entry each, in the order of the menu:
        id, name
        collect, running   in_slots' jobs
        start              [{"item", "step", "doing", "who", "runs", "jobs",
                           "seconds", "decryptor"}], for the slots free once he
                           has collected. decryptor is the name of the one that
                           goes on each attempt of an invention, or None
        manufacturing, science   {"total", "free", "spare"}: free once he has
                           collected, spare after what there is to start

    next is the job that ends next, or None. no_slot is how many of the Build
    Plan's jobs could start and have no slot. hub_name is where what is still to
    buy for them is priced: which parts are worth building goes by that.
    """
    jobs = in_slots(now)
    characters = db.list_characters(active_only=True)
    slots = {c["character_id"]: industry_calculator.get_job_slot_status(c["character_id"]) for c in characters}
    items = build_plan.get_plan(with_materials=True, hub_name=hub_name)
    pools, start, no_slot = {}, [], 0
    for pool, activities in (("manufacturing", (MANUFACTURING_ACTIVITY_ID,)), ("science", SCIENCE)):
        done = collections.Counter(
            j["character_id"] for j in jobs
            if j["finished"] and (j["activity_id"] == MANUFACTURING_ACTIVITY_ID) == (pool == "manufacturing"))
        free = {who: max(0, s[f"{pool}_slots_total"] - s[f"{pool}_slots_used"] + done[who]) for who, s in slots.items()}
        given, spare, wanted = build_plan.hand_out(items, activities, free)
        pools[pool] = {who: {"total": s[f"{pool}_slots_total"], "free": free[who], "spare": spare[who]}
                       for who, s in slots.items()}
        start.extend(given)
        no_slot += wanted - len(given)

    out = []
    for character in characters:
        who = character["character_id"]
        mine = [j for j in jobs if j["character_id"] == who]
        out.append({
            "id": who, "name": character["name"],
            "collect": [j for j in mine if j["finished"]], "running": [j for j in mine if not j["finished"]],
            "start": [{**row, "doing": DOING[row["activity_id"]],
                       "decryptor": industry_calculator.decryptors.name_of(row["step"].get("decryptor"))}
                      for row in _start_rows(j for j in start if j["character_id"] == who)],
            "manufacturing": pools["manufacturing"][who], "science": pools["science"][who]})
    running = [j for j in jobs if not j["finished"]]
    return {"characters": out, "finished": len(jobs) - len(running), "running": len(running),
            "next": next((j for j in running if j["seconds_left"] > 0), None), "no_slot": no_slot}


# ---- Telling him.

def is_telling():
    return db.get_setting(TELL_KEY, "1") == "1"


def set_telling(on):
    db.set_setting(TELL_KEY, "1" if on else "0")


def message(jobs):
    """(title, text) for jobs that have just finished."""
    lines = [f"{j['who']}: {j['name']}" + (f", {j['makes']:,}" if j["makes"] else f" ({j['doing']})") for j in jobs]
    more = len(lines) - NAME_AT_MOST
    if more > 0:
        lines[NAME_AT_MOST:] = [f"and {more} more"]
    return ("A job has finished" if len(jobs) == 1 else f"{len(jobs)} jobs have finished"), "\n".join(lines)


def tell_since(before, now):
    """
    Say so if any ended after `before` and up to `now`. What had finished
    already when the app was started is on the page and in the menu.
    """
    if not is_telling():
        return
    ended = [j for j in in_slots(now) if _utc(before) < j["ends"] <= _utc(now)]
    if ended:
        app_window.notify(*message(ended), page="/jobs")


def finished_jobs_watcher():
    before = time.time()
    while True:
        time.sleep(LOOK_EVERY_SECONDS)
        now = time.time()
        try:
            tell_since(before, now)
        except Exception:
            print("Looking for finished jobs failed --")
            traceback.print_exc()
        before = now


def start_watching():
    threading.Thread(target=finished_jobs_watcher, daemon=True, name="finished-jobs").start()
