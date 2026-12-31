"""
my_blueprints.py -- every blueprint he has: how far it is researched, where it
is and what it is doing (2026-12-29).

The maintainer: "Can you give me a list of all the BPOs I own and their research
levels?" Each of his 199 originals was on some page and no page had them all,
so he got a spreadsheet, which was out of date the next morning. This is that
list, and it says which ones could be researched and aren't.

ALL OF HIS CHARACTERS' AND THEIR CORPORATION'S, whoever is picked in the menu,
as on Jobs: he asked what he owns, and any of them can research any of the
corporation's.

AN ORIGINAL IS A ROW OF ITS OWN, because two of the same are two to research.
Copies of the same thing at the same levels in the same place are one row, with
their runs added up, except those in a job: they come free one at a time.

WHAT IT IS DOING comes from the same list of jobs as the Jobs page
(my_jobs.in_slots). A job somebody else in the corporation started isn't in
there. Its blueprint is still taken, and says so.

WHICH ONE TO RESEARCH NEXT goes by how long his jobs of it have run lately:
TE takes a fifth off that time at the most, and of an ME level the one he
builds most gets the most as well. One he has a second original of that is
there already comes last: he can build with that one.
"""
import datetime
import time

import db
import industry_calculator
import my_jobs
import report
from industry_calculator.constants import (
    MANUFACTURING_ACTIVITY_ID, MATERIAL_EFFICIENCY_ACTIVITY_ID, TIME_EFFICIENCY_ACTIVITY_ID)

MOST_ME, MOST_TE = 10, 20
LATELY_DAYS = 90

ORIGINALS, ME_LEFT, TE_LEFT, DONE, BUSY, COPIES = "originals", "me", "te", "done", "busy", "copies"
VIEWS = (
    (ORIGINALS, "All originals"),
    (ME_LEFT, "ME to do, not in a job"),
    (TE_LEFT, "TE to do, not in a job"),
    (DONE, "Fully researched"),
    (BUSY, "In a job"),
    (COPIES, "Copies"),
)


def _is_in(view, row):
    if view == BUSY:
        return bool(row["job"])
    if row["is_original"] == (view == COPIES):
        return False
    return {ME_LEFT: row["me"] < MOST_ME and not row["job"],
            TE_LEFT: row["te"] < MOST_TE and not row["job"],
            DONE: row["me"] >= MOST_ME and row["te"] >= MOST_TE}.get(view, True)


def _built_lately(cur, now):
    """{blueprint type: (runs, seconds)} of the building jobs started in the last LATELY_DAYS."""
    since = datetime.datetime.fromtimestamp(now - LATELY_DAYS * 86400, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {type_id: (runs, seconds) for type_id, runs, seconds in cur.execute("""
        SELECT blueprint_type_id, SUM(runs), SUM(strftime('%s', end_date) - strftime('%s', start_date)) FROM (
            SELECT job_id, blueprint_type_id, runs, start_date, end_date, activity_id, status FROM character_industry_jobs
            UNION
            SELECT job_id, blueprint_type_id, runs, start_date, end_date, activity_id, status FROM corporation_industry_jobs)
        WHERE activity_id = ? AND status NOT IN ('cancelled', 'reverted') AND start_date >= ?
        GROUP BY blueprint_type_id""", (MANUFACTURING_ACTIVITY_ID, since))}


def _jobs_by_blueprint(cur, now):
    """{the blueprint's item_id: my_jobs.in_slots' job} for those of his own characters."""
    of_job = dict(cur.execute("""
        SELECT job_id, blueprint_id FROM character_industry_jobs WHERE blueprint_id IS NOT NULL
        UNION SELECT job_id, blueprint_id FROM corporation_industry_jobs WHERE blueprint_id IS NOT NULL""").fetchall())
    return {of_job[job["job_id"]]: job for job in my_jobs.in_slots(now) if job["job_id"] in of_job}


def _job_of(blueprint, jobs, now):
    """
    What it is in, or None: {"doing", "who", "ends", "seconds_left", "finished",
    "then"}. then is the level it comes out at, "ME 10", for research. For
    somebody else's job all but ends and seconds_left are None.
    """
    if not blueprint["in_use"]:
        return None
    job = jobs.get(blueprint["item_id"])
    if job is None:
        until = blueprint["in_use_until"]
        ends = datetime.datetime.fromisoformat(until.replace("Z", "+00:00")) if until else None
        return {"doing": None, "who": None, "finished": None, "then": None,
                "ends": ends, "seconds_left": ends and ends.timestamp() - now}
    then = None
    if job["activity_id"] == MATERIAL_EFFICIENCY_ACTIVITY_ID:
        then = f"ME {min(MOST_ME, blueprint['material_efficiency'] + job['runs'])}"
    elif job["activity_id"] == TIME_EFFICIENCY_ACTIVITY_ID:
        then = f"TE {min(MOST_TE, blueprint['time_efficiency'] + 2 * job['runs'])}"
    return {**{key: job[key] for key in ("doing", "who", "ends", "seconds_left", "finished")}, "then": then}


def _not_known_yet(cur):
    """
    The names of those he has that are newer than the app's list of what
    blueprints make. On the day this was written there were six, out of that
    winter's event, and nothing in the app had ever said so.
    """
    corp_ids = tuple(report._corp_ids_in_scope(cur, None))
    return [name for name, _item_id in cur.execute(f"""
        SELECT items.name, mine.item_id FROM (
            SELECT item_id, type_id FROM character_blueprints
            UNION SELECT item_id, type_id FROM corporation_blueprints
            WHERE corporation_id IN ({",".join("?" * len(corp_ids))})) mine
        JOIN items ON items.type_id = mine.type_id
        WHERE items.name LIKE '% Blueprint' AND NOT EXISTS (
            SELECT 1 FROM sde_blueprint_products p WHERE p.blueprint_type_id = mine.type_id)
        ORDER BY items.name""", corp_ids)]


def listing(view=ORIGINALS, exclude_abyssal=False, now=None):
    """
    {"view", "rows", "counts", "originals", "done", "busy", "places", "owners",
     "not_known", "with_corp"}

    rows, each: {"item_id", "type_id", "name", "me", "te", "is_original",
        "copies", "runs", "place", "owner", "asset_safety", "job", "lately_runs",
        "lately_seconds", "other"}. copies is how many a row stands for: of an original
        that is more than one only while they are still a stack as bought. runs
        is what is left on copies, None when that has no end. job is _job_of's.
        other is, for one whose ME or TE the view is about, whether he has
        another original of it that is at the most of that already.
    counts is {view: how many blueprints}, of every view. originals, done and
    busy are how many originals there are, are fully researched, and are in a
    job. not_known is _not_known_yet's names. places and owners are how many different ones the rows have. with_corp
    is False when the corporation's are left out, because he turned that off.
    """
    now = time.time() if now is None else now
    view = view if view in dict(VIEWS) else ORIGINALS
    owned = industry_calculator.list_owned_blueprints_for_activity(MANUFACTURING_ACTIVITY_ID, exclude_abyssal=exclude_abyssal)
    conn = db.get_connection()
    cur = conn.cursor()
    jobs, lately, not_known = _jobs_by_blueprint(cur, now), _built_lately(cur, now), _not_known_yet(cur)
    conn.close()

    rows, alike = [], {}
    for blueprint in owned:
        original, endless = blueprint["is_bpo"], blueprint["is_bpo"] or blueprint["runs_unlimited"]
        runs, seconds = lately.get(blueprint["type_id"], (0, 0))
        row = {
            "item_id": blueprint["item_id"], "type_id": blueprint["type_id"],
            "name": blueprint["blueprint_name"].removesuffix(" Blueprint"),
            "me": blueprint["material_efficiency"] or 0, "te": blueprint["time_efficiency"] or 0,
            "is_original": original, "copies": max(1, blueprint["quantity"] or 1),
            "runs": None if endless else blueprint["runs"] or 0,
            "place": blueprint["location_name"], "owner": blueprint["owner_name"],
            "asset_safety": blueprint["in_asset_safety"], "job": _job_of(blueprint, jobs, now),
            "lately_runs": runs, "lately_seconds": seconds or 0}
        if not original and not row["job"]:
            same = alike.setdefault((row["type_id"], row["me"], row["te"], endless, row["place"], row["owner"],
                                     row["asset_safety"]), row)
            if same is not row:
                same["copies"] += 1
                same["runs"] = None if endless else same["runs"] + row["runs"]
                continue
        rows.append(row)

    count = lambda some: sum(row["copies"] for row in some)
    originals = [row for row in rows if row["is_original"]]
    finished = {(level, row["type_id"]) for row in originals for level, most in (("me", MOST_ME), ("te", MOST_TE)) if row[level] >= most}
    shown = [{**row, "other": (view, row["type_id"]) in finished and view in (ME_LEFT, TE_LEFT)} for row in rows if _is_in(view, row)]
    by_name = lambda row: (row["name"], -row["me"], -row["te"], -row["copies"], row["item_id"])
    shown.sort(key={
        ME_LEFT: lambda row: (row["other"], -row["lately_seconds"], *by_name(row)),
        TE_LEFT: lambda row: (row["other"], -row["lately_seconds"], *by_name(row)),
        BUSY: lambda row: (row["job"]["ends"] is None, row["job"]["ends"] and row["job"]["ends"].timestamp(), *by_name(row)),
    }.get(view, by_name))
    return {
        "view": view, "rows": shown, "counts": {key: count(row for row in rows if _is_in(key, row)) for key, _name in VIEWS},
        "originals": count(originals), "done": count(row for row in originals if _is_in(DONE, row)),
        "busy": count(row for row in originals if row["job"]),
        "places": len({row["place"] for row in shown}), "owners": len({row["owner"] for row in shown}),
        "not_known": not_known, "with_corp": db.is_corp_assets_enabled()}
