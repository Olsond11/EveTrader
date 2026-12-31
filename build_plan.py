"""
build_plan.py -- what the maintainer intends to build, and who should build it.

The maintainer, 2026-10-15: "I would [like] a shopping list of what I am going to
build, but I usually have to build it in batches and lose track of what
I need to make. Also it might be useful to know which character is best
suited to manufacture, research, copy, and invent for each task."

TWO PROBLEMS, ONE PAGE.

1. LOSING TRACK ACROSS BATCHES. A plan item is "build 50 of X". How many
   are DONE is never stored -- it is counted from his own delivered
   industry jobs. Storing a counter would drift the moment he delivers a
   job in-game without telling the app, which is the exact failure he
   described. Derived, it is right every time the page loads, whether he
   ran the batch an hour ago or last week.

   The window matters: only jobs delivered AFTER the plan item was
   created count toward it, or a long manufacturing history would mark
   every new plan instantly complete. Stock that exists for some other
   reason -- built before the line was added, or bought -- is the
   quantity_offset column, set by hand.

2. WHICH CHARACTER. A Tech 2 item is not one job, it is copy -> invent ->
   manufacture, and his six characters are not interchangeable: "Character
   with invention skills invents and manufactures those, other characters
   can create tech 1 stuff until they learn more." So each step of the
   chain is scored per character on the four things he asked for:

     - CAN they: every skill in sde_activity_skills for that blueprint
       and activity, at the required level. A hard gate, not a penalty --
       a character who can't run the job is not a candidate at all.
     - SLOTS: free manufacturing or science slots right now
       (get_job_slot_status, which already counts corp jobs against the
       installer).
     - SPEED: the time skills that apply to that activity.
     - INVENTION CHANCE: for invention steps only, the real per-character
       success probability, since it decides how many attempts a T2 BPC
       actually costs.

   Ranking is "can they" first, then free slots, then the activity's own
   quality measure (success chance for invention, speed elsewhere). A
   character with no free slot still appears, ranked below one who has
   one, rather than vanishing -- a slot frees up in an hour, and hiding
   the only character who can do the job would be worse than useless.
"""
import datetime
import math
import sqlite3
import time
import traceback

import db
import market_universe
import restock
from db import get_connection
from industry_calculator import job_time
from industry_calculator.constants import BASE_INVENTED_ME, BASE_INVENTED_TE
from industry_calculator.skills import STILL_OCCUPYING_SLOT_STATUSES

MANUFACTURING = 1
RESEARCH_TE = 3
RESEARCH_ME = 4
COPYING = 5
INVENTION = 8

ACTIVITY_LABELS = {
    MANUFACTURING: "Manufacture",
    RESEARCH_TE: "Research: Time Efficiency",
    RESEARCH_ME: "Research: Material Efficiency",
    COPYING: "Copy",
    INVENTION: "Invent",
}

# Slot pools. Manufacturing jobs take a manufacturing slot; research,
# copying and invention all share the science pool.
SCIENCE_ACTIVITIES = (RESEARCH_TE, RESEARCH_ME, COPYING, INVENTION)


# --------------------------------------------------------------------------
# The plan itself
# --------------------------------------------------------------------------

# For a line's decryptor: "whichever is worth its price", not one of them.
BEST = "best"


def add_item(product_type_id, target_quantity, note=None, assigned_character_id=None, decryptor=None,
             sell_hub=None, own_use=False):
    """decryptor is a DECRYPTORS key, None for none, or BEST: pick_decryptors then fills it in."""
    from industry_calculator import decryptors

    to_pick = decryptor == BEST and decryptors.are_used()
    decryptor = None if decryptor == BEST else decryptor
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO build_plan_items (product_type_id, target_quantity, note, "
        "assigned_character_id, created_at, decryptor, decryptor_to_pick, sell_hub, own_use) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (int(product_type_id), max(1, int(target_quantity)), note or None,
         assigned_character_id, time.time(), decryptor or None, int(to_pick), sell_hub or None, int(bool(own_use))))
    conn.commit()
    item_id = cur.lastrowid
    conn.close()
    return item_id


def made_for_own_use(cur):
    """The products he last planned for his own builds, and not to sell: none of them is waiting to be listed."""
    return {row[0] for row in cur.execute("""
        SELECT product_type_id FROM build_plan_items line WHERE own_use = 1 AND NOT EXISTS (
            SELECT 1 FROM build_plan_items later WHERE later.product_type_id = line.product_type_id AND later.id > line.id)""")}


def open_plan_products(**how):
    """
    {product_type_id: line} for every plan line still being WATCHED: not
    archived, and with work left to do. The lines have no suggestions on
    them unless asked for: how is get_plan's.

    One definition, two callers, because they disagreed (the maintainer,
    2026-10-26: "When a plan is completed, what should I do with the
    completed plan?"). This button-level rule -- a line with nothing
    left to start isn't watching anything -- was already what
    add_from_build used, so a finished line never stopped him planning
    the next batch. But the running-low panel asked the database
    directly for `archived_at IS NULL`, with no test for whether the
    line was done, so a completed line he hadn't archived hid that
    product from his restock suggestions permanently: he would finish a
    batch and the app would never mention the item again.

    Archiving is still worth doing -- it clears the line off the page --
    but forgetting to no longer costs him a suggestion.

    Note this is derived, not stored: `remaining` is target - done -
    in flight, and `done` is counted from his delivered jobs since the
    line was created. So a line completes itself when the jobs land, and
    releases its product here the moment it does, with nothing to press.
    """
    return {item["product_type_id"]: item
            for item in get_plan(**{"with_suggestions": False, **how})
            if item["archived_at"] is None and item["remaining"] > 0}


def add_from_build(products, note=None):
    """
    Record builds a shopping list was just priced for, so their material
    is counted as committed from now on (the maintainer, 2026-10-25, step 3 of the
    committed-materials plan).

    `products` is [{"product_type_id", "quantity", "name"}] -- what the
    list is actually for -- with a "decryptor" when that has been decided
    (None for going without; left out, the best one is picked), a "sell_hub" when it is made for another hub than the plan
    prices at, and "own_use" when it is for his own builds.

    AN OPEN LINE FOR THE SAME PRODUCT IS NEVER DUPLICATED, and never
    silently topped up either. The maintainer's call, and the one that keeps this
    feature honest: re-pricing a batch you already planned is the common
    case, and a second line for it would reserve the same material
    twice. Over-reserving is the failure that makes a reservation system
    worth ignoring -- it tells you you're short when you aren't, so you
    buy again, which is the very thing this is supposed to stop.

    Returns {"added": [...], "already_planned": [...]}, both lists of
    {"product_type_id", "name", "quantity", "item_id", "remaining"}, so
    the page can say what it did rather than claiming a silent success.
    """
    existing = open_plan_products()

    added, already = [], []
    for product in products:
        type_id = product.get("product_type_id")
        if type_id is None:
            continue
        quantity = max(1, int(product.get("quantity") or 1))
        open_line = existing.get(type_id)
        if open_line is not None:
            already.append({
                "product_type_id": type_id,
                "name": product.get("name") or open_line["name"],
                "quantity": quantity,
                "item_id": open_line["id"],
                "remaining": open_line["remaining"],
            })
            continue
        item_id = add_item(type_id, quantity, note=note, decryptor=product.get("decryptor", BEST),
                           sell_hub=product.get("sell_hub"), own_use=product.get("own_use"))
        added.append({
            "product_type_id": type_id,
            "name": product.get("name"),
            "quantity": quantity,
            "item_id": item_id,
            "remaining": quantity,
            "sell_hub": product.get("sell_hub"),
        })
    pick_decryptors()
    return {"added": added, "already_planned": already}


_UNSET = object()


def update_item(item_id, target_quantity=None, quantity_offset=None,
                assigned_character_id=_UNSET, note=_UNSET, archived=None,
                build_location_id=_UNSET, decryptor=_UNSET, sell_hub=_UNSET, own_use=None):
    """Only the fields passed are touched; assignment and note can be set
    to None deliberately, which is why they use a sentinel rather than
    None as their default."""
    sets, params = [], []
    if target_quantity is not None:
        sets.append("target_quantity = ?")
        params.append(max(1, int(target_quantity)))
    if quantity_offset is not None:
        sets.append("quantity_offset = ?")
        params.append(int(quantity_offset))
    if assigned_character_id is not _UNSET:
        sets.append("assigned_character_id = ?")
        params.append(assigned_character_id)
    if note is not _UNSET:
        sets.append("note = ?")
        params.append(note)
    if archived is not None:
        sets.append("archived_at = ?")
        params.append(time.time() if archived else None)
    # Sentinel, not None: None is a real value here meaning "unpin this,
    # go back to wherever" -- the same reason assignment and note use
    # one.
    if build_location_id is not _UNSET:
        sets.append("build_location_id = ?")
        params.append(int(build_location_id) if build_location_id else None)
    if decryptor is not _UNSET:
        sets.append("decryptor = ?, decryptor_to_pick = ?")
        params.extend([None if decryptor == BEST else decryptor or None, int(decryptor == BEST)])
    if sell_hub is not _UNSET:
        sets.append("sell_hub = ?")
        params.append(sell_hub or None)
    if own_use is not None:
        sets.append("own_use = ?")
        params.append(int(bool(own_use)))
    if not sets:
        return
    conn = get_connection()
    conn.execute(f"UPDATE build_plan_items SET {', '.join(sets)} WHERE id = ?",
                 (*params, int(item_id)))
    conn.commit()
    conn.close()


def pick_decryptors(hub_name=None, allow_live=False):
    """
    Fill in the decryptor of every line that wants the best one, as soon as it
    can be told which that is (2026-12-29). Only lines from What to start and
    Potential inventions had one: what he added from Running low, the Add box or
    a shopping list was to be invented without, whatever would have paid.

    It goes by prices of the last hour, as those two do, or live ones with
    allow_live. Until there are any the line says that the best one is to be
    picked, and "Price now" or loading the prices on any page does it. Once
    picked it stays, like one he picked himself. A line that has all the copies
    it needs isn't inventing anything, and keeps waiting in case it will.
    """
    from industry_calculator import build_economics
    import station_trading

    # Only what is invented at all: the box on the page takes anything.
    conn = get_connection()
    waiting = {row[0] for row in conn.execute("""
        SELECT id FROM build_plan_items WHERE decryptor_to_pick = 1 AND archived_at IS NULL AND EXISTS (
            SELECT 1 FROM sde_blueprint_products made
            JOIN sde_blueprint_products invented ON invented.product_type_id = made.blueprint_type_id AND invented.activity_id = ?
            WHERE made.product_type_id = build_plan_items.product_type_id AND made.activity_id = ?)""", (INVENTION, MANUFACTURING))}
    conn.close()
    hub_caches = station_trading.peek_recent_hub_caches()
    if not waiting or (hub_caches is None and not allow_live):
        return
    hub_name = _or_price_hub(hub_name)
    lines = [item for item in get_plan(with_suggestions=False) if item["id"] in waiting and has_to_be_invented(item["steps"])]
    orders = build_economics.decryptor_orders(hub_name) if lines and hub_caches is None else None
    conn = get_connection()
    cur = conn.cursor()
    picked = {}
    for item in lines:
        try:
            known, key = build_economics.best_decryptor(
                cur, item["product_type_id"], hub_name, hub_caches=hub_caches, location_id=item["effective_location_id"],
                sell_hub=item["sell_hub"], orders=orders)
        except Exception:
            # The line is on the plan, whatever is the matter with this.
            traceback.print_exc()
            continue
        if known:
            picked[item["id"]] = key
    conn.close()
    for item_id, key in picked.items():
        update_item(item_id, decryptor=key)


def has_to_be_invented(steps):
    """Whether expand_steps has attempts left to start."""
    return any(step["activity_id"] == INVENTION and step["runs"] for step in steps)


def delete_item(item_id):
    conn = get_connection()
    conn.execute("DELETE FROM build_plan_items WHERE id = ?", (int(item_id),))
    conn.commit()
    conn.close()


def archive_finished():
    """
    Takes every line that is done off the list, and says how many. The maintainer,
    2026-12-25: "I would like a button that clears all finished jobs at once".
    He had just done nine of them by hand.
    """
    finished = [item["id"] for item in get_plan(with_suggestions=False) if item["complete"]]
    for item_id in finished:
        update_item(item_id, archived=True)
    return len(finished)


def _rows(cur, include_archived):
    where = "" if include_archived else "WHERE archived_at IS NULL"
    cur.execute(f"""
        SELECT bpi.id, bpi.product_type_id, COALESCE(i.name, 'type_id ' || bpi.product_type_id),
               bpi.target_quantity, bpi.quantity_offset, bpi.assigned_character_id,
               bpi.note, bpi.created_at, bpi.archived_at, bpi.build_location_id, bpi.decryptor, bpi.sell_hub,
               bpi.own_use, bpi.decryptor_to_pick
        FROM build_plan_items bpi
        LEFT JOIN items i ON i.type_id = bpi.product_type_id
        {where}
        ORDER BY bpi.created_at
    """)
    return cur.fetchall()


# --------------------------------------------------------------------------
# Progress, counted from the jobs he actually ran
# --------------------------------------------------------------------------

def _iso(timestamp):
    """
    ESI stores job dates as ISO-8601 text ("2026-10-01T12:00:00Z"), and
    build_plan_items.created_at is a float. Compared as text, since
    ISO-8601 sorts correctly as a string and converting every job row to
    a timestamp would mean parsing thousands of dates to answer one
    question.
    """
    return datetime.datetime.utcfromtimestamp(timestamp).strftime("%Y-%m-%dT%H:%M:%SZ")


def _units_per_run(cur, blueprint_type_id, activity_id=MANUFACTURING):
    cur.execute("SELECT quantity FROM sde_blueprint_products WHERE blueprint_type_id = ? "
                "AND activity_id = ?", (blueprint_type_id, activity_id))
    row = cur.fetchone()
    return row[0] if row else 1


def _delivered_output(cur, product_type_id, since, corp_ids=()):
    """
    Units of product_type_id delivered by industry jobs since `since`.

    Counts personal and corp jobs alike: most of the maintainer's blueprints are
    corp-owned, so a plan that only looked at character_industry_jobs
    would show no progress at all on exactly the builds he does most.

    A job's output is runs x the blueprint's units per run, NOT runs --
    one run of an ammo blueprint is 100 charges, and counting runs would
    report a 5,000-round plan as finished after 50.

    "Since" is about when the job was DELIVERED. It went by end_date until
    2026-12-22, and a job that had finished but was still waiting to be
    collected when the line was added then vanished from the plan: in
    flight until he delivered it, and too old to count afterwards, so the
    line asked for the same units a second time.
    """
    units_by_blueprint = {}

    def add(rows):
        total = 0
        for blueprint_type_id, runs in rows:
            per_run = units_by_blueprint.get(blueprint_type_id)
            if per_run is None:
                per_run = _units_per_run(cur, blueprint_type_id)
                units_by_blueprint[blueprint_type_id] = per_run
            total += (runs or 0) * per_run
        return total

    cur.execute("""
        SELECT blueprint_type_id, runs FROM character_industry_jobs
        WHERE product_type_id = ? AND activity_id = ? AND status = 'delivered'
          AND COALESCE(completed_date, end_date) >= ?
    """, (product_type_id, MANUFACTURING, since))
    delivered = add(cur.fetchall())

    if corp_ids:
        placeholders = ",".join("?" * len(corp_ids))
        cur.execute(f"""
            SELECT blueprint_type_id, runs FROM corporation_industry_jobs
            WHERE product_type_id = ? AND activity_id = ? AND status = 'delivered'
              AND COALESCE(completed_date, end_date) >= ? AND corporation_id IN ({placeholders})
        """, (product_type_id, MANUFACTURING, since, *corp_ids))
        delivered += add(cur.fetchall())
    return delivered


def _in_flight(cur, product_type_id, corp_ids=()):
    """Units already committed to jobs that are running or waiting to be
    delivered. Shown separately from done: the ISK is spent and the
    materials are gone, but they aren't in the hangar yet."""
    units_by_blueprint = {}

    def add(rows):
        total = 0
        for blueprint_type_id, runs in rows:
            per_run = units_by_blueprint.setdefault(
                blueprint_type_id, _units_per_run(cur, blueprint_type_id))
            total += (runs or 0) * per_run
        return total

    cur.execute("""
        SELECT blueprint_type_id, runs FROM character_industry_jobs
        WHERE product_type_id = ? AND activity_id = ? AND status IN ('active', 'paused', 'ready')
    """, (product_type_id, MANUFACTURING))
    running = add(cur.fetchall())
    if corp_ids:
        placeholders = ",".join("?" * len(corp_ids))
        cur.execute(f"""
            SELECT blueprint_type_id, runs FROM corporation_industry_jobs
            WHERE product_type_id = ? AND activity_id = ?
              AND status IN ('active', 'paused', 'ready')
              AND corporation_id IN ({placeholders})
        """, (product_type_id, MANUFACTURING, *corp_ids))
        running += add(cur.fetchall())
    return running


# --------------------------------------------------------------------------
# Which character should run a given step
# --------------------------------------------------------------------------

def _invention_in_flight(cur, inventor_type_id, corp_ids=()):
    """
    (attempts, soonest_delivery) already running on invention jobs for
    this T1 blueprint.

    The maintainer, 2026-10-25: the plan told him to copy and invent while an
    invention job for exactly that blueprint was already running and
    delivering the next morning. _in_flight above only looks at
    MANUFACTURING jobs for the finished product, so work underway one
    step up the chain was counted nowhere.

    Counted in ATTEMPTS, which is the same unit expand_steps asks for
    ("~3 attempts at 34%"). Comparing attempts to attempts avoids
    running the success probability a second time and avoids assuming
    how many runs each invented copy carries -- two guesses that would
    only make the subtraction shakier than the thing it is correcting.

    Jobs in the statuses that still occupy a slot: active and paused are
    running, and `ready` is finished but not collected, so its copies
    are still coming.
    """
    statuses = ",".join("?" for _ in STILL_OCCUPYING_SLOT_STATUSES)
    attempts, soonest = 0, None
    cur.execute(f"""
        SELECT runs, end_date FROM character_industry_jobs
        WHERE blueprint_type_id = ? AND activity_id = ?
          AND status IN ({statuses})
    """, (inventor_type_id, INVENTION, *STILL_OCCUPYING_SLOT_STATUSES))
    rows = list(cur.fetchall())
    if corp_ids:
        placeholders = ",".join("?" * len(corp_ids))
        cur.execute(f"""
            SELECT runs, end_date FROM corporation_industry_jobs
            WHERE blueprint_type_id = ? AND activity_id = ?
              AND status IN ({statuses})
              AND corporation_id IN ({placeholders})
        """, (inventor_type_id, INVENTION, *STILL_OCCUPYING_SLOT_STATUSES, *corp_ids))
        rows.extend(cur.fetchall())
    for runs, end_date in rows:
        attempts += runs or 0
        if end_date and (soonest is None or end_date < soonest):
            soonest = end_date
    return attempts, soonest


def _meets_requirements(skill_levels, requirements):
    """(bool, [missing]) for one character against one activity's skills."""
    missing = []
    for skill_type_id, required, name in requirements:
        have = skill_levels.get(skill_type_id, 0)
        if have < required:
            missing.append({"skill_type_id": skill_type_id, "name": name,
                            "required": required, "have": have})
    return (not missing), missing


def _activity_requirements(cur, blueprint_type_id, activity_id):
    cur.execute("""
        SELECT sas.skill_type_id, sas.level, COALESCE(i.name, 'skill ' || sas.skill_type_id)
        FROM sde_activity_skills sas
        LEFT JOIN items i ON i.type_id = sas.skill_type_id
        WHERE sas.blueprint_type_id = ? AND sas.activity_id = ?
    """, (blueprint_type_id, activity_id))
    return cur.fetchall()


def _tech2_hands(cur, characters):
    """
    The characters who can run most of the Tech 2 blueprints he has or could
    invent. "Character with invention skills invents and manufactures those,
    other characters can create tech 1 stuff until they learn more."
    """
    def work_out():
        from industry_calculator.blueprints import WITHIN_REACH

        tech2 = f"""
            WITH {WITHIN_REACH}
            SELECT DISTINCT type_id FROM reach
            JOIN sde_blueprint_products i ON i.product_type_id = reach.type_id AND i.activity_id = {INVENTION}"""
        total = cur.execute(f"SELECT COUNT(*) FROM ({tech2})").fetchone()[0]
        out = set()
        for character in characters:
            can = cur.execute(f"""
                SELECT COUNT(*) FROM ({tech2}) t WHERE NOT EXISTS (
                    SELECT 1 FROM sde_activity_skills s
                    LEFT JOIN character_skills c ON c.skill_type_id = s.skill_type_id AND c.character_id = ?
                    WHERE s.blueprint_type_id = t.type_id AND s.activity_id = {MANUFACTURING}
                      AND COALESCE(c.trained_skill_level, 0) < s.level)""",
                (character["character_id"],)).fetchone()[0]
            if total and can * 2 > total:
                out.add(character["character_id"])
        return out
    return db.remembered(("tech 2 hands", tuple(c["character_id"] for c in characters)), work_out)


def _with(decryptor):
    """The argument that says so, for the functions that take one: none at all when there is none."""
    return {"decryptor_key": decryptor} if decryptor else {}


def suggest_characters(blueprint_type_id, activity_id, characters=None, free_slots=None, decryptor=None):
    """
    Every active character ranked for one step, best first.

    Each entry: {character_id, name, can_do, missing, free_slots,
    speed_score, invention_chance, reason}.

    Characters who CAN'T run the job are kept, last, with the skills they
    are missing -- "nobody can do this yet, and here is what Pilot Beta
    needs" is the answer the maintainer actually wants when an alt isn't ready, and
    an empty list would just look broken.

    free_slots, {character_id: how many}, is for a caller handing out slots
    as it goes: what is free now is not what is left after the last item.
    decryptor is the one the invention is to use, for the chance.
    """
    import industry_calculator

    conn = get_connection()
    cur = conn.cursor()
    requirements = _activity_requirements(cur, blueprint_type_id, activity_id)
    if characters is None:
        characters = db.list_characters(active_only=True)
    # Kept for what only they can do, when somebody else is free.
    wanted_elsewhere = (set() if activity_id == INVENTION or _inventor_of(cur, blueprint_type_id)
                        else _tech2_hands(cur, characters))

    rows = []
    for character in characters:
        character_id = character["character_id"]
        skill_levels = job_time.skill_levels(cur, character_id)
        can_do, missing = _meets_requirements(skill_levels, requirements)

        if free_slots is not None:
            free = free_slots.get(character_id, 0)
        else:
            slots = industry_calculator.get_job_slot_status(character_id)
            free = (slots["manufacturing_slots_free"] if activity_id == MANUFACTURING
                    else slots["science_slots_free"])

        chance = None
        if activity_id == INVENTION:
            probability = industry_calculator.get_invention_probability(
                blueprint_type_id, character_id, **_with(decryptor))
            chance = probability["chance"] if probability else None

        rows.append({
            "character_id": character_id,
            "name": character["name"],
            "can_do": can_do,
            "missing": missing,
            "free_slots": free,
            # What his skills take off the time, in per cent.
            "speed_score": round(100 * (1 - job_time.skill_factor(
                cur, blueprint_type_id, activity_id, skill_levels))),
            "invention_chance": chance,
        })
    conn.close()

    def sort_key(row):
        # Can-do first, then someone with a slot open now, then the
        # activity's own measure of doing it WELL: for invention that's
        # the success chance (it decides how many attempts a BPC costs),
        # for everything else it's speed. Among equals, someone who can't do
        # T2. And they always come first for building a T1 item or a
        # component, quick or not: "I have slots on lower skilled characters
        # that could always be producing those" (2026-12-27).
        quality = row["invention_chance"] if activity_id == INVENTION else None
        if quality is None:
            quality = row["speed_score"] / 100.0
        needed = row["character_id"] in wanted_elsewhere
        return (not row["can_do"], row["free_slots"] <= 0, needed and activity_id == MANUFACTURING,
                -quality, needed, -row["free_slots"])

    rows.sort(key=sort_key)
    for row in rows:
        if not row["can_do"]:
            row["reason"] = "missing " + ", ".join(
                f"{m['name']} {m['required']}" for m in row["missing"][:3])
        elif activity_id == INVENTION and row["invention_chance"] is not None:
            row["reason"] = (f"{row['invention_chance'] * 100:.1f}% success, "
                             f"{row['free_slots']} science slot{'' if row['free_slots'] == 1 else 's'} free")
        else:
            row["reason"] = (f"{row['speed_score']}% faster from skills, "
                             f"{row['free_slots']} slot{'' if row['free_slots'] == 1 else 's'} free")
    return rows


# --------------------------------------------------------------------------
# The chain: a Tech 2 item is not one job
# --------------------------------------------------------------------------

def _blueprint_for_product(cur, product_type_id):
    cur.execute("SELECT blueprint_type_id, quantity FROM sde_blueprint_products "
                "WHERE product_type_id = ? AND activity_id = ?",
                (product_type_id, MANUFACTURING))
    return cur.fetchone()


def _inventor_of(cur, blueprint_type_id):
    """
    The T1 blueprint whose INVENTION produces this blueprint, or None if
    this blueprint isn't invented (a plain T1 BPO).

    This is what makes a Tech 2 line three jobs instead of one, and it is
    read from the recipe data rather than guessed from the item's name --
    "Tech 2" isn't a field anywhere, but "something invents into this"
    is exactly what an activity-8 product row means.
    """
    cur.execute("SELECT blueprint_type_id, probability FROM sde_blueprint_products "
                "WHERE product_type_id = ? AND activity_id = ?",
                (blueprint_type_id, INVENTION))
    return cur.fetchone()


def _owned_blueprint(cur, blueprint_type_id, corp_ids=()):
    """
    (count_of_originals, total_bpc_runs) for a blueprint type across his
    own and his corp's hangars. Originals and copies are counted
    separately because they answer different questions: a BPO means he
    can copy and invent forever, while BPC runs are a finite stock that
    the plan is about to consume.

    RUNS A RUNNING JOB IS USING ARE NOT IN THAT STOCK (2026-12-22). ESI
    lists a copy at its full run count until the job is delivered, and
    _in_flight already counts what that job will make, so the same runs
    were covering the plan twice: a 10-run copy in a 10-run job made the
    NEXT ten units look covered too, and the plan never said to invent.
    """
    import industry_calculator.blueprints as _blueprints

    originals, bpc_runs = 0, 0
    cur.execute("SELECT item_id, quantity, runs FROM character_blueprints WHERE type_id = ?",
                (blueprint_type_id,))
    rows = list(cur.fetchall())
    if corp_ids:
        placeholders = ",".join("?" * len(corp_ids))
        cur.execute(f"SELECT item_id, quantity, runs FROM corporation_blueprints "
                    f"WHERE type_id = ? AND corporation_id IN ({placeholders})",
                    (blueprint_type_id, *corp_ids))
        rows.extend(cur.fetchall())

    # UNION, not UNION ALL: one job seen through both endpoints is one job.
    statuses = ",".join("?" for _ in STILL_OCCUPYING_SLOT_STATUSES)
    cur.execute(f"""
        SELECT blueprint_id, SUM(runs) FROM (
            SELECT job_id, blueprint_id, runs FROM character_industry_jobs
            WHERE blueprint_type_id = ? AND activity_id = ? AND status IN ({statuses})
            UNION
            SELECT job_id, blueprint_id, runs FROM corporation_industry_jobs
            WHERE blueprint_type_id = ? AND activity_id = ? AND status IN ({statuses})
        ) GROUP BY blueprint_id
    """, (blueprint_type_id, MANUFACTURING, *STILL_OCCUPYING_SLOT_STATUSES) * 2)
    being_used = dict(cur.fetchall())

    for item_id, quantity, runs in rows:
        if _blueprints.is_blueprint_original(quantity):
            originals += 1
        elif runs and runs > 0:
            bpc_runs += max(0, runs - (being_used.get(item_id) or 0))
    return originals, bpc_runs


def _runs_there_are(cur, product_type_id, corp_ids=()):
    """
    How many runs of an item his blueprints are good for: None for as many as he
    likes (an original, or something to invent it from), 0 when he has none left.
    """
    import industry_calculator.blueprints as _blueprints

    blueprint_type_id = _blueprint_for_product(cur, product_type_id)[0]
    inventor = _inventor_of(cur, blueprint_type_id)
    if inventor is not None and any(_owned_blueprint(cur, inventor[0], corp_ids)):
        return None
    originals, runs = _owned_blueprint(cur, blueprint_type_id, corp_ids)
    unlimited = _blueprints.free_copy_runs(cur, blueprint_type_id, corp_ids)[1]
    return None if originals or unlimited else runs


def _owned_copy_runs(cur, blueprint_type_id, corp_ids=()):
    """
    Total runs on the COPIES of this blueprint he can actually use right
    now -- originals excluded, copies locked in a job excluded.

    Originals are excluded because of what this is for: invention needs
    a copy, so a shelf full of BPOs supplies no attempts at all. Copies
    in a job are excluded because they cannot be fed to a second one.
    """
    import industry_calculator.blueprints as _blueprints

    runs, _has_unlimited = _blueprints.free_copy_runs(
        cur, blueprint_type_id, corp_ids)
    return sum(runs)


def expand_steps(cur, product_type_id, units_remaining, corp_ids=(), decryptor=None):
    """
    The jobs still needed to make `units_remaining` of a product, in the
    order they have to happen.

    For a Tech 1 item that's one manufacturing step. For a Tech 2 item it
    is copy -> invent -> manufacture, which is the part the maintainer said he
    loses track of: the manufacturing job is the only one that feels like
    "building", and the two jobs that have to happen first are the ones
    that quietly aren't done.

    EACH STEP'S SIZE IS IN `runs`, AND runs ARE NOT JOBS. This key was
    called "jobs" until 2026-10-26 and never held a job count: it holds
    runs to manufacture, copies to make, or invention attempts to
    install, depending on the step. The name cost me a wrong claim to
    the maintainer's face on 2026-10-25 ("understated by a factor of twelve"), and
    it became untenable once a REAL job count arrived beside it -- see
    industry_calculator/job_count.py, where twelve 1-run copies is
    twelve jobs for the same twelve runs.

    Invention steps carry expected_attempts, from the per-character
    success chance where one is resolvable -- a 30% chance means roughly
    three attempts per BPC, and planning one attempt per BPC is how a
    production run stalls halfway. decryptor, a DECRYPTORS key, is one he
    means to use on each of them: it changes the chance and the runs on a
    copy, so how many it takes, and the step says so. BEST is one that is still
    to be picked: counted as none, and the step has "decryptor_to_pick".

    While he has no blueprint for it at all, the manufacturing step has
    "invented", what the copies will be like: {"runs", "me", "te"}.
    """
    steps = []
    invented = None
    to_pick, decryptor = decryptor == BEST, None if decryptor == BEST else decryptor
    blueprint = _blueprint_for_product(cur, product_type_id)
    if blueprint is None:
        return steps
    blueprint_type_id, per_run = blueprint
    per_run = per_run or 1
    runs_needed = -(-units_remaining // per_run)      # ceil

    originals, bpc_runs = _owned_blueprint(cur, blueprint_type_id, corp_ids)
    inventor = _inventor_of(cur, blueprint_type_id)

    if inventor is not None and originals == 0:
        # Tech 2: the blueprint itself has to be invented first, and only
        # the runs he doesn't already hold as copies need inventing.
        inventor_type_id, base_probability = inventor
        runs_short = max(0, runs_needed - bpc_runs)
        if runs_short > 0:
            import industry_calculator
            probability = industry_calculator.get_invention_probability(
                inventor_type_id, db.get_primary_character_id(), **_with(decryptor))
            chance = (probability or {}).get("chance") or base_probability or 0.3
            runs_per_bpc = (probability or {}).get("final_runs") or 1
            if not bpc_runs:
                invented = {"runs": runs_per_bpc,
                            "me": (probability or {}).get("final_me", BASE_INVENTED_ME),
                            "te": (probability or {}).get("final_te", BASE_INVENTED_TE)}
            copies_short = -(-runs_short // max(1, runs_per_bpc))
            expected_attempts = -(-copies_short // max(1e-9, chance)) if chance else None

            # Attempts already running come off what to start. Same unit
            # on both sides -- see _invention_in_flight.
            running_attempts, running_until = _invention_in_flight(
                cur, inventor_type_id, corp_ids)
            wanted_attempts = (int(expected_attempts) if expected_attempts
                               else copies_short)
            remaining_attempts = max(0, wanted_attempts - running_attempts)
            delivering = (f", {running_attempts} already running"
                          + (f" until {running_until[:16].replace('T', ' ')}"
                             if running_until else "")
                          ) if running_attempts else ""

            # T1 COPY RUNS HE ALREADY HOLDS (the maintainer, 2026-10-26: "It is
            # suggesting I make 10 copies of the nanofiber internal
            # structure, but I already have 2 copies with a total of 330
            # runs").
            #
            # The copy step was sized from the T2 copies the plan wants
            # and NEVER looked at the T1 copies in his hangar -- so it
            # asked him to copy a blueprint he had hundreds of runs of.
            # _owned_blueprint above checks the T2 blueprint; nothing
            # checked this one.
            #
            # Counted in RUNS, because an invention attempt consumes one
            # run of the T1 copy: two copies of 165 runs are 330
            # attempts, not two. The app already reads an invention
            # job's `runs` as its attempt count (_invention_in_flight),
            # so this is the same unit it has used all along.
            #
            # An ORIGINAL is worth nothing here, however many he owns:
            # invention needs a COPY, which is the entire reason this
            # step exists. free_copy_runs reports originals separately
            # and they are deliberately ignored.
            owned_attempt_runs = _owned_copy_runs(cur, inventor_type_id, corp_ids)
            attempts_needing_copies = max(0, remaining_attempts - owned_attempt_runs)

            if remaining_attempts > 0:
                if attempts_needing_copies > 0:
                    # One copy run per attempt. This used to ask for
                    # `copies_short` -- the number of T2 copies wanted --
                    # which is the wrong unit and always too few: at a
                    # 34% chance, six attempts are needed for two usable
                    # copies, and copying twice leaves the run stalled
                    # four attempts in. The step's own docstring warned
                    # about exactly that while the code did it.
                    steps.append({
                        "activity_id": COPYING,
                        "blueprint_type_id": inventor_type_id,
                        "runs": attempts_needing_copies,
                        "detail": (
                            f"{attempts_needing_copies} T1 copy run"
                            + ("" if attempts_needing_copies == 1 else "s")
                            + " to invent from"
                            + (f" ({owned_attempt_runs} already in your hangar)"
                               if owned_attempt_runs else "")),
                    })
                steps.append({
                    "activity_id": INVENTION,
                    "blueprint_type_id": inventor_type_id,
                    "runs": remaining_attempts,
                    "chance": chance,
                    "decryptor": decryptor,
                    "decryptor_to_pick": to_pick,
                    "running_attempts": running_attempts,
                    "running_until": running_until,
                    "detail": (f"~{remaining_attempts} more attempts at "
                               f"{chance * 100:.1f}% for {copies_short} usable "
                               f"copies"
                               + (f", one {industry_calculator.decryptors.name_of(decryptor)} on each"
                                  if decryptor else ", the best decryptor, picked once prices are loaded" if to_pick else ", no decryptor")
                               + delivering
                               + (f", on the {owned_attempt_runs} T1 copy runs you "
                                  f"already hold" if owned_attempt_runs
                                  and attempts_needing_copies <= 0 else "")),
                })
            elif running_attempts:
                # Enough is already in the oven. Say so rather than
                # dropping the step silently -- "no invention step"
                # reads identically to "it never looked".
                steps.append({
                    "activity_id": INVENTION,
                    "blueprint_type_id": inventor_type_id,
                    "runs": 0,
                    "chance": chance,
                    "running_attempts": running_attempts,
                    "running_until": running_until,
                    "detail": (f"nothing to start: {running_attempts} attempts "
                               f"already running"
                               + (f", delivering {running_until[:16].replace('T', ' ')}"
                                  if running_until else "")),
                })

    steps.append({
        "activity_id": MANUFACTURING,
        "blueprint_type_id": blueprint_type_id,
        "invented": invented,
        "runs": runs_needed,
        "detail": f"{runs_needed:,} run{'' if runs_needed == 1 else 's'}"
                  + (f" of {per_run:,}, {runs_needed * per_run:,} units" if per_run != 1 else ""),
    })
    return steps


def _me_of(cur, step, corp_ids=()):
    """The ME a manufacturing step runs at. A part has a blueprint picked for it already, at its station."""
    return step["part"]["me"] if step.get("part") else _best_owned_me(cur, step["blueprint_type_id"], corp_ids)


def _best_owned_me(cur, blueprint_type_id, corp_ids=()):
    """
    The ME of the copy he'd actually use for this blueprint -- the best
    one he owns, since that is the one a sensible person reaches for.

    0 when he owns none: the plan can name something he has yet to get a
    blueprint for, and ME 0 is the conservative reading (it asks for the
    MOST material, so a commitment figure built on it never
    under-reserves).
    """
    best = 0
    cur.execute("SELECT material_efficiency FROM character_blueprints WHERE type_id = ?",
                (blueprint_type_id,))
    rows = list(cur.fetchall())
    if corp_ids:
        placeholders = ",".join("?" * len(corp_ids))
        cur.execute(f"SELECT material_efficiency FROM corporation_blueprints "
                    f"WHERE type_id = ? AND corporation_id IN ({placeholders})",
                    (blueprint_type_id, *corp_ids))
        rows.extend(cur.fetchall())
    for (me,) in rows:
        if (me or 0) > best:
            best = me or 0
    return best


def last_built_location(cur, product_type_id, corp_ids=()):
    """
    The facility of the most recent DELIVERED manufacturing job for this
    product, or None if he has never built it. With product_type_id None,
    of the most recent one for anything at all.

    The maintainer, 2026-10-25: a plan line's station should "default to the last
    place it was built". His own history is a better guess than any
    setting -- it is where the blueprint, the materials and the job
    slots already are.

    Corp jobs count alongside personal ones: a corp-run job still
    happened at a station, and most of his manufacturing is corp-owned.
    """
    best_date, best_facility = None, None
    for table, scope in (("character_industry_jobs", None),
                         ("corporation_industry_jobs", corp_ids)):
        if table.startswith("corporation") and not corp_ids:
            continue
        extra, params = "", [MANUFACTURING]
        if product_type_id is not None:
            extra = " AND product_type_id = ?"
            params.append(product_type_id)
        if scope:
            extra += f" AND corporation_id IN ({','.join('?' * len(scope))})"
            params.extend(scope)
        cur.execute(f"""
            SELECT facility_id, end_date FROM {table}
            WHERE activity_id = ? AND status = 'delivered'
              AND facility_id IS NOT NULL{extra}
            ORDER BY end_date DESC LIMIT 1
        """, params)
        row = cur.fetchone()
        if row and (best_date is None or (row[1] or "") > best_date):
            best_facility, best_date = row[0], row[1] or ""
    return best_facility


def usual_location(cur, product_type_id, corp_ids=()):
    """
    Where a line is built unless he says otherwise: where he last built that,
    or for something new, where he last built anything. None when he has never
    built a thing.

    Until 2026-12-25 a new product had no station here, while its profit was
    worked out at the second of these. So its profit counted building the
    Tech 1 item in it, from the blueprint he has there, and its list of what to
    buy, with no "there" to look for one, had the item itself on it.
    """
    return (last_built_location(cur, product_type_id, corp_ids)
            or last_built_location(cur, None, corp_ids))


def build_locations(cur, product_type_id=None, corp_ids=()):
    """
    [{location_id, name, built_here}] -- stations to offer for a plan
    line, his own manufacturing sites only.

    The maintainer's choice over "anywhere I hold blueprints" and over every
    station in the game: these are the places he actually builds, which
    is a handful rather than thousands, and a dropdown he has to search
    is one he won't use.

    built_here marks the ones where THIS product has been made, so the
    page can show them first -- the default is the most recent of those.
    """
    facilities, for_product = {}, set()
    for table, scope in (("character_industry_jobs", None),
                         ("corporation_industry_jobs", corp_ids)):
        if table.startswith("corporation") and not corp_ids:
            continue
        extra, params = "", [MANUFACTURING]
        if scope:
            extra = f" AND corporation_id IN ({','.join('?' * len(scope))})"
            params.extend(scope)
        cur.execute(f"""
            SELECT DISTINCT facility_id, product_type_id FROM {table}
            WHERE activity_id = ? AND facility_id IS NOT NULL{extra}
        """, params)
        for facility_id, made in cur.fetchall():
            facilities.setdefault(facility_id, None)
            if product_type_id is not None and made == product_type_id:
                for_product.add(facility_id)

    if not facilities:
        return []
    placeholders = ",".join("?" * len(facilities))
    cur.execute(f"SELECT location_id, name FROM stations WHERE location_id IN ({placeholders})",
                tuple(facilities))
    names = dict(cur.fetchall())
    out = [{"location_id": location_id,
            # An unresolved structure still has to be selectable: it is
            # very likely exactly where he builds, and hiding it would
            # leave the dropdown missing his main site.
            "name": names.get(location_id) or f"Structure #{location_id}",
            "built_here": location_id in for_product}
           for location_id in facilities]
    out.sort(key=lambda s: (not s["built_here"], s["name"]))
    return out


def list_build_locations(product_type_id=None):
    """Connection-managing wrapper around build_locations, for routes."""
    import report

    conn = get_connection()
    cur = conn.cursor()
    corp_ids = tuple(report._corp_ids_in_scope(cur, None))
    out = build_locations(cur, product_type_id, corp_ids)
    conn.close()
    return out


def _step_materials(cur, step, corp_ids=()):
    """
    What one step of a plan consumes, as [{type_id, name, quantity}].

    For _attach_materials alone. committed_materials had its own way through
    here, which knew nothing of the parts the other one builds.

    ME applies to MANUFACTURING only: invention and copying inputs
    aren't reduced by blueprint ME, so applying it there would
    understate them. A step with nothing to start (jobs 0, because the
    work is already running) consumes nothing.
    """
    # Imported here, OUTSIDE the try below, on purpose: the first
    # version left this to the caller's own local import and the name
    # resolved to nothing, so every call raised NameError, got caught by
    # that broad `except Exception`, and returned an empty list. Every
    # material silently vanished and the only symptom was a figure of
    # zero. A catch-all around an import is how a typo becomes "no
    # materials needed".
    import industry_calculator as _industry
    import industry_calculator.blueprints as _blueprints

    runs = step.get("runs") or 0
    if runs <= 0:
        return []
    activity_id = step["activity_id"]
    me = 0
    if activity_id == MANUFACTURING:
        me = step["invented"]["me"] if step.get("invented") else _me_of(cur, step, corp_ids)
    # PER JOB, not per run total. CCP rounds each job's materials up on
    # its own, so a step run as several jobs needs strictly more than the
    # same runs in one -- the shortfall that made the opportunities
    # shopping list come up short (the maintainer, 2026-11-23) reaches the plan
    # through this same function, and through committed_materials it
    # reaches that list a second time: under-counting what open lines
    # will eat means the next list over-credits stock it hasn't got.
    #
    # Only manufacturing splits. Invention and copying aren't ME-reduced
    # (me is 0 above), and with modifier 1 the formula is exactly
    # runs * base_quantity whatever the split -- so computing one there
    # would cost queries to arrive at the same number.
    if activity_id == MANUFACTURING:
        try:
            plan = _blueprints.job_plan(cur, step["blueprint_type_id"], runs,
                                        corp_ids=corp_ids, material_efficiency=me)
            run_split = plan.get("run_split") or [runs]
        except (KeyError, TypeError, ValueError, sqlite3.Error):
            # A cap we can't read is not a reason to lose the step. One
            # job is the old behaviour and understates rather than
            # inventing a split that may not happen.
            run_split = [runs]
    else:
        run_split = [runs]
    try:
        requirements = _industry.get_material_requirements_for_jobs(
            step["blueprint_type_id"], run_split, me, activity_id=activity_id)
        if activity_id == INVENTION and step.get("decryptor"):
            # One on each attempt, on top of the recipe.
            one = _industry.DECRYPTORS[step["decryptor"]]
            requirements = [*requirements, {"type_id": one["type_id"], "name": one["name"], "quantity": runs}]
    except (KeyError, TypeError, ValueError, sqlite3.Error):
        # A step whose recipe isn't imported contributes nothing rather
        # than taking the whole figure down with it. That under-states,
        # which is the direction that can't invent a shortage from
        # nowhere. Deliberately NOT a bare `except Exception` -- see the
        # import note above for what that hid.
        return []
    return [{"type_id": r["type_id"], "name": r.get("name"),
             "quantity": r["quantity"]} for r in requirements]


def committed_materials(exclude_product_type_ids=()):
    """
    {type_id: {"name", "quantity"}} -- material the OPEN plan lines are
    going to eat, pooled across every line.

    The maintainer, 2026-10-25: "it doesn't take into account the other times I
    have used it and haven't finished building everything. I end up
    being short on items a lot."

    A shopping list prices one build as though the hangar were entirely
    free, so material bought for a build you haven't started yet gets
    counted again by the next list. This is the other half of the sum:
    what is already spoken for.

    WHAT IS AND ISN'T COUNTED, and why each one matters:

    * Only work STILL TO DO. get_plan's `remaining` is already
      target - done - in_flight, which is exactly right here for a
      reason that is easy to get wrong: EVE consumes a job's materials
      when the job is INSTALLED, not when it is delivered. So the
      moment a job starts, its materials have left the hangar and the
      holdings figure has already dropped. Reserving them on top of
      that would subtract the same material twice and report a
      shortage that isn't real.

    * Every step with a recipe, not just manufacturing. A T2 line
      commits datacores to its invention attempts as surely as it
      commits minerals to the build, and running out of datacores
      stalls the chain just as hard. Invention steps use their
      EXPECTED attempt count (expand_steps already derives it from the
      per-character success chance), since planning one attempt per
      copy is its own way to come up short.

    * ME applies to manufacturing only. Invention and copying inputs
      aren't reduced by blueprint ME, so applying it there would
      understate the commitment.

    * A part the plan builds itself is claimed as what IT is made of, since
      2026-12-25. Fifty Tech 1 guns that come out of a job of their own are
      no claim on guns; the minerals for them are one.

    * Archived lines are excluded -- that is what archiving means.

    exclude_product_type_ids drops the lines for products the caller is
    pricing right now, so a shopping list for 50 Hobgoblins isn't told
    that its own plan line has already claimed the minerals.

    Returns quantities only. This function deliberately does not know
    what you HOLD: the caller owns the owned-minus-committed arithmetic,
    so that this number means one thing -- "the plan wants this much" --
    whoever asks.
    """
    committed = {}
    for item in get_plan(with_suggestions=False, with_materials=True):
        if item["archived_at"] is not None or item["remaining"] <= 0:
            continue
        if item["product_type_id"] in exclude_product_type_ids:
            continue
        for step in item["steps"]:
            for r in step["materials"]:
                quantity = r["quantity"] - r["to_build"] - r["coming"]
                if quantity <= 0:
                    continue
                entry = committed.setdefault(
                    r["type_id"], {"name": r.get("name"), "quantity": 0})
                entry["quantity"] += quantity
                if not entry["name"]:
                    entry["name"] = r.get("name")
    return committed


def _blueprint_mod():
    import industry_calculator.blueprints as _blueprints
    return _blueprints


def give_out(sizes, able, free):
    """
    One slot for each size, to the first of `able` who can and has one left.
    ([{"character_id", "who", "runs"}], what is left of free), and free itself
    is not touched. Fewer than asked for when the slots run out.
    """
    jobs, left = [], dict(free)
    for runs in sizes:
        who = next((c for c in able if c["can_do"] and left[c["character_id"]] > 0), None)
        if who is None:
            break
        left[who["character_id"]] -= 1
        jobs.append({"character_id": who["character_id"], "who": who["name"], "runs": runs})
    return jobs, left


def _sizes_to_start(cur, step, to_copy, corp_ids, in_use):
    """
    How many runs each job of this step has that could start right now, and
    none at all for what has to wait: a T2 item with no copy invented yet or
    without the T1 one it is made out of, an invention with nothing to invent
    from, a copy of an original that is itself in a job.
    """
    if step["activity_id"] == MANUFACTURING:
        plan = step.get("job_count") or {}
        # Not the ones whose parts are still to be made.
        left, sizes = step["runs"] - step.get("waiting_runs", 0), []
        for runs in (plan.get("run_split") or [])[:plan.get("jobs") or 0]:
            if runs > left:
                break
            sizes.append(runs)
            left -= runs
        return sizes
    from industry_calculator import job_count

    copies, original_free = _blueprint_mod().free_copy_runs(
        cur, step["blueprint_type_id"], corp_ids, in_use=in_use)
    if step["activity_id"] == COPYING:
        return [step["runs"]] if original_free else []
    return job_count.job_run_split(max(0, step["runs"] - to_copy), copies)


def hand_out(items, activities, free):
    """
    The plan's own claim on the free slots: which of its jobs could start now,
    and who starts each. For get_plan's items with their suggestions on.

    Each job goes to the best character who still has a slot. The ones that
    fewest characters can run are handed out first, or an item everybody can
    build takes the last slot of the only one who can build the next; apart
    from that, lines in the plan's order and steps in theirs. free is
    {character_id: slots}, of the one kind these activities take.

    ([{"item", "step", "activity_id", "character_id", "who", "runs",
    "seconds"}], what is left of free, how many jobs could start if there
    were slots enough)
    """
    import report

    conn = get_connection()
    cur = conn.cursor()
    corp_ids = tuple(report._corp_ids_in_scope(cur, None))
    in_use = set(_blueprint_mod().get_blueprint_item_ids_in_use(cur))
    characters = db.list_characters(active_only=True)
    todo = []
    for item in items:
        to_copy = sum(s["runs"] for s in item["steps"] if s["activity_id"] == COPYING)
        for step in item["steps"]:
            if step["activity_id"] not in activities:
                continue
            sizes = _sizes_to_start(cur, step, to_copy, corp_ids, in_use)
            if sizes:
                able = sum(c["can_do"] for c in suggest_characters(
                    step["blueprint_type_id"], step["activity_id"], characters, free_slots=free,
                    decryptor=step.get("decryptor")))
                todo.append((able, len(todo), item, step, sizes))

    out = []
    for _able, place, item, step, sizes in sorted(todo, key=lambda t: t[:2]):
        what = step["blueprint_type_id"], step["activity_id"]
        jobs, free = give_out(sizes, suggest_characters(
            *what, characters, free_slots=free, decryptor=step.get("decryptor")), free)
        for job in jobs:
            te = (step.get("job_count") or {}).get("time_efficiency") or 0
            out.append((place, {
                **job, "item": item, "step": step, "activity_id": step["activity_id"],
                "seconds": job_time.job_seconds(cur, *what, job["runs"], job["character_id"], te)}))
    conn.close()
    out.sort(key=lambda o: o[0])
    return [job for _place, job in out], free, sum(len(sizes) for *_, sizes in todo)


def _attach_time(cur, step):
    """
    step["seconds"]: how long its longest job takes the character suggested
    for it. No key when nobody can run it or EVE's time isn't here.

    One job for copying and for inventing, which is how he does them unless
    his copies are too small. For manufacturing, the biggest of the jobs that
    were just counted, on the blueprint they were counted on, or on one of the
    copies he has yet to invent, which have only so many runs each.
    """
    who, runs = step["suggested"], step.get("runs") or 0
    if who is None or runs <= 0:
        return
    plan = step.get("job_count") or {}
    biggest, te = max(plan.get("run_split") or [runs]), plan.get("time_efficiency") or 0
    invented = step.get("invented")
    if invented:
        biggest, te = min(biggest, invented["runs"]), invented["te"]
    seconds = job_time.job_seconds(
        cur, step["blueprint_type_id"], step["activity_id"], biggest, who["character_id"], te)
    if seconds is not None:
        step["seconds"] = seconds


def _attach_job_count(cur, step, corp_ids, in_use):
    """
    How many separate INSTALLS this step really is (JOB_COUNT_PLAN.md).

    MANUFACTURING ONLY, for now. A job can't span two copies, so twelve
    1-run copies is twelve trips to the industry window where one 12-run
    copy is one -- and the step line has always quoted runs as though
    they were free of that. Copying and invention have the same shape
    and their own mechanics; they are deliberately left until this one
    has been looked at on real data (open question 4 in the plan).

    Counted against the SAME ME the materials were quoted at. Runs on a
    copy at another ME are runs this step's shopping list doesn't cover,
    so counting them would promise a job he can't actually run on the
    materials he has been told to buy.

    A step that can't be counted gets no key at all rather than a zero:
    the template shows nothing, which is the honest rendering of "not
    known", where a 0 would read as "no jobs needed".
    """
    if step.get("activity_id") != MANUFACTURING:
        return
    runs = step.get("runs") or 0
    if runs <= 0:
        return
    blueprints = _blueprint_mod()
    me = _me_of(cur, step, corp_ids)
    plan = blueprints.job_plan(cur, step["blueprint_type_id"], runs, corp_ids,
                               material_efficiency=me, in_use=in_use)
    if plan.get("blocked") or plan.get("jobs"):
        from industry_calculator import job_count as _job_count
        step["job_count"] = plan
        step["job_count_detail"] = _job_count.describe(plan, runs)


def _idle_copy_capacity(cur, product_type_id, remaining, corp_ids=(), in_use=None):
    """
    Copies of this product's blueprint that the plan line has no use for
    -- and what using them would cost.

    The maintainer, 2026-10-26: "Medium Core Defense Field Extender II already has
    25 t2 blueprints created. The plan is only asking me manufacture 4."
    Nothing was wrong with the 4 -- that was his target -- but the app
    had no way to say that twenty-one invented copies were sitting idle
    behind it. Each one cost an invention attempt to make, so they are
    paid-for stock doing nothing.

    BOTH HALVES OR NEITHER. The surplus is only half the story: the
    copies are single-run, so using them is one install each, and
    twenty-one idle copies means twenty-one more trips to the industry
    window. A note that showed only the ISK sitting idle would be
    nagging him toward work he may well have declined on purpose.

    Returns None when there is nothing to say: no copies, no surplus, or
    an ORIGINAL in hand -- a BPO has no idle capacity to speak of, it is
    simply always available.

    Scoped to the same ME the step's job count uses, so the two numbers
    on one line can't contradict each other.
    """
    from industry_calculator import job_count as _job_count

    blueprints = _blueprint_mod()
    blueprint = _blueprint_for_product(cur, product_type_id)
    if blueprint is None:
        return None
    blueprint_type_id, _per_run = blueprint
    me = _best_owned_me(cur, blueprint_type_id, corp_ids)
    runs, has_unlimited = blueprints.free_copy_runs(
        cur, blueprint_type_id, corp_ids, material_efficiency=me, in_use=in_use)
    if has_unlimited or not runs:
        return None

    total_runs = sum(runs)
    surplus_runs = max(0, total_runs - max(0, remaining))
    if surplus_runs <= 0:
        return None
    used = _job_count.minimum_jobs(max(0, remaining), runs)
    surplus_copies = len(runs) - (used.get("copies_used") or 0)
    if surplus_copies <= 0:
        return None
    return {
        "copies": len(runs),
        "runs": total_runs,
        "surplus_runs": surplus_runs,
        # One install per copy, which is what makes the surplus a cost
        # as well as an opportunity.
        "surplus_jobs": surplus_copies,
        "surplus_copies": surplus_copies,
    }


def get_plan(include_archived=False, with_suggestions=True, with_materials=False,
             hub_name=None):
    """
    The whole plan, each line with where it actually stands.

    Per item: target, done (from delivered jobs since the line was
    added), in flight (jobs running now), still to do, and the chain of
    steps left with a suggested character for each.

    with_materials attaches each step's materials, AND -- the part that
    matters -- shares the stock you already hold out across the whole
    plan ONCE (the maintainer, 2026-10-25).

    WHY THAT HAS TO HAPPEN HERE, ACROSS EVERYTHING

    Work out a step's "what's left to buy" on its own and every step
    that wants Tritanium is told it can have the same Tritanium. Two
    lines each see a full hangar, each report nothing to buy, and you
    come up short building the second -- the 2026-10-13 shortage, one
    level further down. The only place that can be got right is
    somewhere that sees every claim at once, which is here.

    Stock is handed out in PLAN ORDER, oldest line first, and within a
    line in step order. That is arbitrary but it is explainable and
    stable: the line you planned first keeps what it was promised
    yesterday rather than losing it to something added this morning.
    Allocation is not optimisation -- there is no "best" split, only one
    you can predict.

    Holdings are pooled across locations, because a plan line has no
    build location to scope them to. Where the shopping list can say
    "at this station", this can only say "somewhere you own it", and a
    step's to_buy is therefore optimistic for anyone whose stock is
    spread across regions.
    """
    import report

    conn = get_connection()
    cur = conn.cursor()
    corp_ids = tuple(report._corp_ids_in_scope(cur, None))
    rows = _rows(cur, include_archived)

    items = []
    # Which blueprints are busy right now, resolved ONCE. It means
    # grouping over both industry-job tables, and the job count below
    # wants it for every line on the page.
    in_use_blueprints = (set(_blueprint_mod().get_blueprint_item_ids_in_use(cur))
                         if with_suggestions else set())

    for (item_id, product_type_id, name, target, offset, assigned,
         note, created_at, archived_at, build_location_id, decryptor, sell_hub, own_use, decryptor_to_pick) in rows:
        done = _delivered_output(cur, product_type_id, _iso(created_at), corp_ids) + offset
        in_flight = _in_flight(cur, product_type_id, corp_ids)
        remaining = max(0, target - done - in_flight)
        steps = expand_steps(cur, product_type_id, remaining, corp_ids, BEST if decryptor_to_pick else decryptor) if remaining else []
        items.append({
            "id": item_id,
            "product_type_id": product_type_id,
            "name": name,
            "target_quantity": target,
            "quantity_offset": offset,
            "done": done,
            "in_flight": in_flight,
            "remaining": remaining,
            # Delivered, all of it. Nothing left to START is not that: until
            # 2026-12-25 a line said "Done" with 0 of its 200 in the hangar,
            # because the other 200 were in jobs.
            "complete": done >= target,
            "assigned_character_id": assigned,
            "note": note,
            "decryptor": decryptor,
            # The best one is still to be picked: pick_decryptors.
            "decryptor_to_pick": bool(decryptor_to_pick),
            # The hub it is made for, or None for the one the page prices at.
            "sell_hub": sell_hub,
            # For his own builds, and not to be sold.
            "own_use": bool(own_use),
            "created_at": created_at,
            "archived_at": archived_at,
            "steps": steps,
            # Explicitly chosen, or else usual_location.
            "build_location_id": build_location_id,
            "effective_location_id": (build_location_id
                                      if build_location_id is not None
                                      else usual_location(cur, product_type_id, corp_ids)),
            "location_is_default": build_location_id is None,
            # Invented copies this target doesn't reach -- see
            # _idle_copy_capacity for why it reports the cost too.
            "idle_copies": (_idle_copy_capacity(cur, product_type_id, remaining,
                                                corp_ids, in_use_blueprints)
                            if with_suggestions else None),
        })

    # A line with nothing left to start is asked about the batch after it.
    # Behind the others, so that it isn't promised what they are to use.
    next_ones = {item["id"]: _new_batch(cur, item["product_type_id"], corp_ids, item["effective_location_id"],
                                        item["decryptor"])
                 for item in items if with_suggestions and not item["steps"]}
    everything = items + list(next_ones.values())
    if with_materials:
        _attach_materials(cur, everything, corp_ids, hub_name=hub_name)
    if with_suggestions:
        _attach_people(cur, everything, corp_ids, in_use_blueprints)
        # "When do I need to start building more?" (the maintainer, 2026-10-15).
        for item in items:
            item["restock"] = restock.restock_status(
                cur, item["product_type_id"], next_ones.get(item["id"], item)["steps"], corp_ids,
                in_flight=item["in_flight"])
    conn.close()
    return items


def _new_batch(cur, product_type_id, corp_ids, place, decryptor=None):
    """
    A line for as many as he wants to have in stock (his days of cover), which
    isn't on the plan: only to see how long it would take. See
    restock.lead_time_days.
    """
    units = restock.how_fast(cur, product_type_id)["per_day"] * restock.get_target_cover_days()
    return {"product_type_id": product_type_id, "effective_location_id": place, "archived_at": None,
            "target_quantity": 0, "done": 0, "in_flight": 0,
            "steps": expand_steps(cur, product_type_id, max(1, math.ceil(units)), corp_ids, decryptor)}


def _attach_people(cur, items, corp_ids, in_use):
    """Who can run each step, in how many jobs, and how long it takes them."""
    for step in (step for item in items for step in item["steps"]):
        candidates = suggest_characters(step["blueprint_type_id"], step["activity_id"],
                                        decryptor=step.get("decryptor"))
        step["candidates"] = candidates
        step["suggested"] = next((c for c in candidates if c["can_do"]), None)
        step["activity_label"] = ACTIVITY_LABELS.get(step["activity_id"], "?")
        _attach_job_count(cur, step, corp_ids, in_use)
        _attach_time(cur, step)


def _attach_materials(cur, items, corp_ids=(), hub_name=None):
    """
    Give every step its shopping list, through the SAME pipeline the
    Production page's shopping list uses (the maintainer, 2026-10-25: "I think the
    get_shopping_list should act the same for the planned list. The only
    difference is I don't want to see all the materials I need, I just
    want to be able to import that list into Eve").

    So each step is priced by substitution.price_with_substitutions --
    cost-basis netting, build-instead-of-buy swaps, the lot. The plan
    page simply doesn't render the table.

    A PART THAT IS BUILT IS A STEP OF ITS OWN (2026-12-25), before the one
    that needs it: runs, who, how long, what to buy for it. Until then its
    ingredients were quietly put on the list in its place, and nothing said
    there was another job to run first. The maintainer wants a T2 item to count
    building the T1 one it is made of ("If I built 1 I would save around 1.5
    million on the 2", 2026-12-24), and the line's profit did. Which parts:

      * the T1 item in a T2 one, whenever that saves what he asks of a swap;
      * any other part, as on the shopping list, while "Build parts that
        save 10%" is on there.

    With prices over an hour old, what the line's profit was last worked out
    with (build_economics' built_parts) stands: a page he opens all day must
    not say "build it" at noon and "buy it" at two.

    What is in a job already comes off first, less what a plan line for the
    part itself is waiting for: fifty guns that are being built are not fifty
    guns to buy. And a run that makes more than one step needs covers the
    next one that needs it.

    On each step then:
        materials     [{"type_id", "name", "quantity", "from_stock", "coming",
                      "to_build", "to_buy"}], the last four adding up to the
                      third. coming is out of a job that is running, to_build
                      out of one that is on the plan
        to_buy_count  how many of those there is anything to buy of
        waits_for     the ones that are coming or to be built, out of materials
        waiting_runs  how many of its runs can't start before they are there
        parts         the steps right before it that are for it
        running_parts [{"name", "until"}], when the jobs end that make what is
                      coming
        part          on a step for a part: {"type_id", "name", "me", "units",
                      "buy_cost", "build_cost"}, units being how many are
                      needed. The costs are None when they aren't known, and
                      buy_cost when there is none on sale

    HOW STOCK IS SHARED, GIVEN EACH STEP IS PRICED SEPARATELY

    price_materials credits the stock you hold against whatever list it
    is given, so calling it once per step would hand the same Tritanium
    to every step that wants it. `reserved_by_type` is the way out: it
    accumulates what earlier steps have already taken, and each later
    call treats that as stock that isn't there. Walking the plan in
    order and growing that dict gives one allocation across everything,
    which is the property the per-step pricing would otherwise destroy.

    Stations: a line pinned to one can only draw on material sitting
    there, which price_materials does itself via location_id +
    build_location_stock_only. A line with no station keeps the pooled
    reading, because "wherever" is genuinely what is known about it.

    hub_caches is a snapshot read ONCE here and passed down, so a page
    with ten plan lines reads prices from memory rather than making a
    live ESI call per material per step. Up to an hour old, like the lists
    on Production: it only decides what to build. When the cache is cold,
    prices are unavailable and the substitution declines -- quantities are
    still right, which is what the copy button needs.
    """
    import station_trading
    from industry_calculator import substitution

    # THE HUB THE PAGE IS PRICING AT, not whatever the app default
    # happens to be (2026-10-26). The Build Plan grew a hub selector for
    # the profitability figures, and this still read the default -- so a
    # line could say "makes 21,000 ISK at Amarr" with a copy-to-buy list
    # priced at Dodixie right beside it. One row, two hubs, neither of
    # them stated.
    hub_name = hub_name or price_hub()
    try:
        hub_caches = station_trading.peek_recent_hub_caches()
    except Exception:
        hub_caches = None
    # COLD SNAPSHOT MEANS NO PRICES, NOT LIVE FETCHES (2026-10-26).
    #
    # This passed None when the snapshot was cold, and None is
    # price_materials' signal to go and FETCH each material's order book
    # itself -- so every render of this page, with a cold cache, quietly
    # made a live ESI call per distinct material across every step of
    # every line. The docstring above has always said the opposite
    # ("when the cache is cold, prices are unavailable"), so the
    # intention was right and the code didn't match it.
    #
    # {} is snapshot-mode-with-nothing-in-it: prices come back
    # unavailable, the substitution declines, and the QUANTITIES -- the
    # only thing the copy button needs -- are unaffected. Same policy
    # the profitability figures use: a page he opens constantly does not
    # spend ESI calls on its own.
    if hub_caches is None:
        hub_caches = {}
    any_part = db.is_substitute_buildable_enabled()

    # type_id -> units already promised to an earlier step.
    reserved = {}
    # type_id -> units nobody is waiting for yet: out of jobs that are
    # running, and what the plan's own jobs for parts make too many of.
    running, spare = {}, {}

    def priced(wanted, place, **how):
        return substitution.price_with_substitutions(
            wanted, hub_name, place, reserved_by_type=dict(reserved), hub_caches=hub_caches, **how)

    def take(pool, type_id, units):
        units = min(units, pool.get(type_id, 0))
        if units > 0:
            pool[type_id] -= units
        return units

    def worth_building(item, step, wanted, place, short):
        """evaluate_substitution's answers for the parts to build and not buy."""
        can = {type_id: blueprint for type_id, blueprint in
               substitution.part_blueprints([step["blueprint_type_id"]], place).items()
               if type_id in short and not blueprint.get("in_batches")}
        if hub_caches:
            return priced(wanted, place, substitute_buildable=True, max_depth=1, even_if_not_on_sale=True,
                          only=None if any_part else set(can))[3]
        saved = _last_priced([item["product_type_id"]], hub_name).get(item["product_type_id"]) or {}
        out = []
        for part in saved.get("built_parts") or ():
            type_id = part["type_id"]
            if type_id not in can:
                continue
            blueprint, units = can[type_id], short[type_id]
            runs = -(-units // blueprint["product_qty_per_run"])
            if blueprint["runs_available"] is None or runs <= blueprint["runs_available"]:
                out.append({
                    "type_id": type_id, "name": part["name"], "blueprint_type_id": blueprint["blueprint_type_id"],
                    "material_efficiency": blueprint["material_efficiency"], "qty_needed": units, "runs": runs,
                    "produced": runs * blueprint["product_qty_per_run"], "buy_cost": None, "build_cost": None})
        return out

    def fill_in(item, step, depth):
        """All of the above on this step. Returns the steps that go before it."""
        place = item.get("effective_location_id")
        wanted = [{**m, "base_quantity": m["quantity"]} for m in _step_materials(cur, step, corp_ids)]
        needs = list(wanted)
        coming, to_build, parts = {}, {}, []

        def without(taken):
            return substitution.rebuild_requirements(
                wanted, [{"type_id": t, "qty_needed": units, "requirements": ()} for t, units in taken.items()])

        def short_of():
            return {line["type_id"]: line["qty_from_market"] for line in lines if line.get("qty_from_market")}
        lines = priced(wanted, place, substitute_buildable=False)[1] if wanted else []
        for type_id, units in short_of().items():
            if type_id not in running:
                running[type_id] = _not_spoken_for(cur, items, type_id, corp_ids)
            coming[type_id] = take(running, type_id, units)
            to_build[type_id] = take(spare, type_id, units - coming[type_id])
        if any(coming.values()) or any(to_build.values()):
            wanted = without({t: coming[t] + to_build[t] for t in coming})
            lines = priced(wanted, place, substitute_buildable=False)[1]
        short = short_of()
        if short and depth < substitution.MAX_DEPTH:
            parts = worth_building(item, step, wanted, place, short)
        if parts:
            wanted = without({part["type_id"]: part["qty_needed"] for part in parts})
            lines = priced(wanted, place, substitute_buildable=False)[1]
        for part in parts:
            to_build[part["type_id"]] = to_build.get(part["type_id"], 0) + part["qty_needed"]
            spare[part["type_id"]] = part["produced"] - part["qty_needed"]      # there were none left

        lines = {line["type_id"]: line for line in lines}
        step["materials"] = []
        for need in needs:
            type_id = need["type_id"]
            line = lines.get(type_id, {})
            from_stock = (line.get("qty_from_cost_basis") or 0) + (line.get("qty_from_untracked_assets") or 0)
            if from_stock:
                reserved[type_id] = reserved.get(type_id, 0) + from_stock
            step["materials"].append({
                "type_id": type_id, "name": need["name"], "quantity": need["quantity"], "from_stock": from_stock,
                "coming": coming.get(type_id, 0), "to_build": to_build.get(type_id, 0),
                # qty_from_market IS "what's left to buy" -- the same
                # number the shopping list's to-buy button copies.
                "to_buy": line.get("qty_from_market") or 0})
        step["to_buy_count"] = sum(1 for m in step["materials"] if m["to_buy"] > 0)
        step["waits_for"] = [m for m in step["materials"] if m["coming"] + m["to_build"]]
        step["waiting_runs"] = max((math.ceil((m["coming"] + m["to_build"]) * step["runs"] / m["quantity"])
                                    for m in step["waits_for"]), default=0)
        step["running_parts"] = [{"name": m["name"], "until": _running_until(cur, m["type_id"], corp_ids)}
                                 for m in step["waits_for"] if m["coming"]]

        before, step["parts"] = [], []
        for part in parts:
            runs = part["runs"]
            job = {"activity_id": MANUFACTURING, "blueprint_type_id": part["blueprint_type_id"], "invented": None, "runs": runs,
                   "part": {"units": part["qty_needed"], "me": part["material_efficiency"],
                            **{k: part[k] for k in ("type_id", "name", "buy_cost", "build_cost")}},
                   "detail": f"{runs:,} run{'' if runs == 1 else 's'} of {part['name']}"
                             + (f", {part['produced']:,} of them" if part["produced"] != runs else "")}
            before += fill_in(item, job, depth + 1) + [job]
            step["parts"].append(job)
        return before

    for item in items:
        item["steps"] = [job for step in item["steps"] for job in fill_in(item, step, 0) + [step]]


def _not_spoken_for(cur, items, type_id, corp_ids):
    """
    How many of it are coming out of jobs, less what a plan line for it is
    waiting for: unless that line is for his own builds, because this is one.
    """
    waiting = sum(min(item["in_flight"], max(0, item["target_quantity"] - item["done"]))
                  for item in items if item["product_type_id"] == type_id and item["archived_at"] is None
                  and not item.get("own_use"))
    return max(0, _in_flight(cur, type_id, corp_ids) - waiting)


def _running_until(cur, type_id, corp_ids=()):
    """When the last job that is making this ends, as ESI writes it."""
    ends = [row[0] for row in cur.execute(
        "SELECT end_date FROM character_industry_jobs WHERE product_type_id = ? AND activity_id = ? "
        "AND status IN ('active', 'paused', 'ready')", (type_id, MANUFACTURING))]
    if corp_ids:
        ends += [row[0] for row in cur.execute(
            f"SELECT end_date FROM corporation_industry_jobs WHERE product_type_id = ? AND activity_id = ? "
            f"AND status IN ('active', 'paused', 'ready') AND corporation_id IN ({','.join('?' * len(corp_ids))})",
            (type_id, MANUFACTURING, *corp_ids))]
    return max(ends)


def price_hub():
    """
    The hub the Build Plan prices at: his last choice, validated on READ.

    Same pattern as app.get_default_hub, and for the same reason -- a
    saved value that is no longer one of TRADE_HUBS (renamed, removed,
    or set by something other than the form) would otherwise be priced
    against silently, and every figure on the page would come back "no
    market data" with nothing saying why.
    """
    default = _app_default_hub()
    saved = db.get_build_plan_price_hub(default)
    return saved if saved in market_universe.HUBS else default


def _or_price_hub(hub_name):
    return hub_name or price_hub()


def _app_default_hub():
    """The hub to price against -- the app's configured default."""
    try:
        import app as _app
        return _app.get_default_hub()
    except Exception:
        # The plan must still render if the app module isn't importable
        # (tests import build_plan directly). Jita is the app's own
        # fallback everywhere else.
        return "Jita"


def manufactured_product_ids(cur, corp_ids=()):
    """
    Every product he has actually FINISHED a manufacturing job for,
    personal and corp.

    product_type_id is nullable -- ESI rows synced before that column
    was captured don't carry it (see Schema.sql's note on blueprint_id)
    -- so this falls back to the blueprint's own recipe rather than
    losing those jobs, which would quietly exclude the oldest and most
    established product lines.

    Its own function because two callers need the same answer and one of
    them is `diagnose_blueprint.py --restock`, whose whole job is to
    explain this page. A second copy of this query there would report a
    different "items you've built" than the page does the moment either
    changed -- which is exactly how that diagnostic went wrong once
    already.
    """
    cur.execute("""
        SELECT DISTINCT COALESCE(j.product_type_id, p.product_type_id)
        FROM character_industry_jobs j
        LEFT JOIN sde_blueprint_products p
               ON p.blueprint_type_id = j.blueprint_type_id AND p.activity_id = j.activity_id
        WHERE j.activity_id = ? AND j.status = 'delivered'
    """, (MANUFACTURING,))
    built = {row[0] for row in cur.fetchall() if row[0] is not None}
    if corp_ids:
        placeholders = ",".join("?" * len(corp_ids))
        cur.execute(f"""
            SELECT DISTINCT COALESCE(j.product_type_id, p.product_type_id)
            FROM corporation_industry_jobs j
            LEFT JOIN sde_blueprint_products p
                   ON p.blueprint_type_id = j.blueprint_type_id AND p.activity_id = j.activity_id
            WHERE j.activity_id = ? AND j.status = 'delivered'
              AND j.corporation_id IN ({placeholders})
        """, (MANUFACTURING, *corp_ids))
        built |= {row[0] for row in cur.fetchall() if row[0] is not None}
    return built


def product_economics(product_type_ids, hub_name, lines=(), sell_hubs=None, allow_live=False, decryptors=None):
    """
    {product_type_id: build_economics' answer} at the best ME he owns for each,
    built where it is usually built. lines are get_plan's: for what is on one of
    those it is that line's station, decryptor and hub, and the ME the step's
    materials and job count already use, so that the numbers on a line can't
    contradict each other. sell_hubs is {product_type_id: hub} for the others,
    and decryptors {product_type_id: key}.
    With None for the products it is every line that isn't archived.
    """
    import report
    from industry_calculator import build_economics

    conn = get_connection()
    cur = conn.cursor()
    corp_ids = tuple(report._corp_ids_in_scope(cur, None))
    lines = {item["product_type_id"]: item for item in lines if item.get("archived_at") is None}
    product_type_ids = list(lines) if product_type_ids is None else product_type_ids
    me_by_product, built_at, decryptors, sell_hubs = {}, {}, dict(decryptors or {}), dict(sell_hubs or {})
    for product_type_id in set(product_type_ids):
        line = lines.get(product_type_id)
        built_at[product_type_id] = ((line and line["effective_location_id"])
                                     or usual_location(cur, product_type_id, corp_ids))
        blueprint = _blueprint_for_product(cur, product_type_id)
        if blueprint is not None:
            me_by_product[product_type_id] = _best_owned_me(cur, blueprint[0], corp_ids)
        if line is not None:
            decryptors[product_type_id] = line["decryptor"]
            sell_hubs[product_type_id] = line["sell_hub"]
        steps = line["steps"] if line is not None else expand_steps(
            cur, product_type_id, 1, corp_ids, decryptors.get(product_type_id))
        # Copies he has yet to invent will be better than none at all.
        invented = next((s["invented"] for s in steps if s.get("invented")), None)
        if invented:
            me_by_product[product_type_id] = invented["me"]
    conn.close()
    return build_economics.economics_for_products(
        product_type_ids, hub_name, me_by_product=me_by_product, allow_live=allow_live,
        location_by_product=built_at, decryptor_by_product=decryptors, sell_hub_by_product=sell_hubs)


def _last_priced(product_type_ids, hub_name):
    """
    db.get_build_economics, for a caller that can do without: a pricing cache
    problem must not take the panel down.
    """
    try:
        return db.get_build_economics(product_type_ids, hub_name)
    except Exception:
        return {}


def _at_their_best_hub(rows, hub_name, refresh=True, allow_live=False):
    """
    Price each suggestion at the hub it is best made for, out of the ones he
    sells at (what_to_start.at_best_hub, 2026-12-26). On each row then:

        economics   build_economics' answer for that hub, or None
        sell_hub    its name, or None for hub_name
        picked      at_best_hub's row, for the page, or None when there were no
                    prices to pick by
        decryptor   for one that has to be invented ("to_invent"), the one that
                    is worth its price (build_economics.best_decryptor): it is
                    in the economics then. None for going without

    and for another hub, "suggested_quantity" is no more than sells THERE in his
    days of stock. Nor is it more than he has been selling, all hubs together,
    however many would go at Jita: this is about keeping up what he sells. What
    to start is for more of it.

    While the prices are too old to work the profit out again, the last answer
    stands, hub and all. With refresh=False it always does: for the Overview.
    """
    import industry_calculator
    from industry_calculator import build_economics
    import market_share
    import station_trading
    import what_to_start            # they import this module

    ids = [row["product_type_id"] for row in rows]
    economics = _last_priced(ids, hub_name)
    hubs = {type_id: found.get("sell_hub") for type_id, found in economics.items()}
    to_invent = {row["product_type_id"] for row in rows if row["to_invent"]} if industry_calculator.decryptors.are_used() else set()
    decryptors = {type_id: found.get("decryptor") for type_id, found in economics.items() if type_id in to_invent}
    books = station_trading.peek_full_hub_caches() if refresh and rows else None

    def priced(ids):
        return product_economics(ids, hub_name, sell_hubs=hubs, decryptors=decryptors, allow_live=allow_live)
    if refresh and rows:
        economics = priced(ids)
        # Nobody has any up at the hub it was for, so no price to go by there.
        # It would have stayed that hub's, and "can't price this", for good.
        stuck = [t for t in ids if hubs.get(t) and not (economics.get(t) or {}).get("priced")]
        if stuck:
            hubs.update(dict.fromkeys(stuck))
            economics = {**economics, **priced(stuck)}
    # Nor has anybody at the hub he picked, so it is for another or for none.
    where = lambda type_id: books and industry_calculator.first_with_a_price(
        books, [hub_name, *what_to_start.hubs_besides(hub_name)], type_id)
    elsewhere = {t: where(t) for t in ids if books and (economics.get(t) or {}).get("home_price") is None
                 and where(t) not in (hub_name, None)}
    if elsewhere:
        hubs.update(elsewhere)
        economics = {**economics, **priced(list(elsewhere))}
    if books:
        cover_days = restock.get_target_cover_days()
        shares = market_share.measure()
        pick = what_to_start.at_best_hub(hub_name, cover_days)
        moved = set()
        for row in rows:
            type_id, found = row["product_type_id"], economics.get(row["product_type_id"]) or {}
            units, cost = found.get("units"), found.get("build_cost")
            sold_at = elsewhere.get(type_id, hub_name)
            home = units and industry_calculator.selling(
                sold_at, type_id, books.get(sold_at, {}).get(type_id), units, cost, shares)
            if not home:
                continue
            best, have = pick({**home, "product_type_id": type_id, "units_per_run": units, "none_here": sold_at != hub_name},
                              row["restock"]["position"], units, cost)
            row["picked"] = best
            chosen = best["sell_hub"] if best["instead"] else None
            if chosen:
                short = best["yours_per_day"] * cover_days - have["total"]
                row["restock"]["suggested_quantity"] = min(
                    row["restock"]["suggested_quantity"], math.ceil(short / units) * units)
            if chosen != hubs.get(type_id):
                hubs[type_id] = chosen
                moved.add(type_id)
        if to_invent:
            conn = get_connection()
            cur = conn.cursor()
            for type_id in to_invent:
                known, key = build_economics.best_decryptor(
                    cur, type_id, hub_name, hub_caches=books, sell_hub=hubs.get(type_id),
                    location_id=(economics.get(type_id) or {}).get("location_id"))
                if known and key != decryptors.get(type_id):
                    decryptors[type_id] = key
                    moved.add(type_id)
            conn.close()
        if moved:
            economics = {**economics, **priced(list(moved))}
    for row in rows:
        row.setdefault("picked", None)
        row["economics"] = economics.get(row["product_type_id"])
        row["sell_hub"] = (row["economics"] or {}).get("sell_hub")
        row["decryptor"] = (row["economics"] or {}).get("decryptor") if row["product_type_id"] in to_invent else None


def _rank_by_current_value(rows):
    """
    Sort suggestion rows by what building the suggested batch would make
    at today's prices, and attach the figure that decided it.

    Rows with no cached price keep their place BELOW every priced row,
    ordered among themselves by realised earnings. Mixing the two in one
    sort would be comparing "ISK this batch would make" against "ISK this
    line made over ninety days" -- different units, and the ninety-day
    number is always the bigger one, so unpriced rows would take the top
    of the list purely for being unpriced.

    An underwater row scores negative and sinks, which is the right
    order for a panel about what to go and build: it is still there, with
    its loss and the material behind it, just not at the top of the
    build-this list.
    """
    for row in rows:
        current = row["economics"]
        row["current_batch_value"] = None
        if current and current.get("priced") and current.get("per_unit_margin") is not None:
            quantity = max(1, int(row["restock"].get("suggested_quantity") or 1))
            row["current_batch_value"] = current["per_unit_margin"] * quantity

    rows.sort(key=lambda row: (
        0 if row["current_batch_value"] is not None else 1,
        -(row["current_batch_value"] if row["current_batch_value"] is not None
          else row["net_profit"]),
    ))


# Past this, a stored price is shown with its age and decides nothing. His were
# twelve days old on 2026-12-26: they held back an item that made money by then,
# and called another good that lost it.
OLD_PRICES_SECONDS = 86400


def restock_scope(limit=None, window_days=None, price_hub=None, refresh=True, allow_live=False):
    """
    The running-low panel's WHOLE answer: the suggestions, and the
    funnel that produced them.

    Items he SELLS and has built before, is running low on, and hasn't
    planned (the maintainer chose "planned items, plus suggestions").

    Gated on having manufactured it at least once: this is a list of
    things to go build, so something he buys and resells has no business
    on it. Gated on should_start so it stays a short, actionable list
    rather than an inventory report -- a panel that is always full is a
    panel nobody reads.

    AND gated on earning him money (the maintainer, 2026-10-25: "can you have the
    running low section only show my top isk making items. Maybe start
    with top 15").

    `limit` is the size of the CANDIDATE POOL, not of the output. His
    top-15 earners are considered, and whichever of them are running low
    are shown -- so the panel can come back with six rows, or none.
    That is the maintainer's choice and the right one: backfilling to a full
    fifteen would pad the bottom of the list with things he barely earns
    from, which is exactly the noise this is meant to remove.

    WHY THIS RETURNS THE FUNNEL AND NOT JUST THE ROWS (the maintainer, 2026-10-25)
    -------------------------------------------------------------------
    Four gates stand between "I build this" and a row in the panel, and
    every one of them is silent. When the panel came back empty -- which
    it did for days -- it simply wasn't there, and an empty panel is
    indistinguishable from a panel that never ran, from one whose pool
    was empty, and from one that held everything back. The maintainer asked about
    exactly that: a Dominix Navy Issue at one sale in thirty days is
    correctly held out (one sale cannot carry a sales rate), but nothing
    anywhere said so, so the only way to find out was to ask me to read
    the code.

    So the gates now report themselves. `held_out` carries one entry per
    pool member that produced no row, with the reason and a sentence of
    detail, and `funnel` carries the stage counts. The panel states its
    scope instead of vanishing, and `diagnose_blueprint.py --restock`
    prints these numbers rather than recomputing them -- a diagnostic
    that reimplements what it explains drifts from it the moment the
    logic changes, which has already happened once here.

    Returns {"suggestions", "limit", "window_days", "funnel", "held_out"}:

      funnel    {"built", "unplanned", "ranked", "pool"} -- the stage
                counts, each the input to the next.
      held_out  [{"product_type_id", "name", "reason", "detail"}] with
                reason one of "no_chain", "too_thin", "not_selling",
                "stock_fine", "no_blueprint", "at_a_loss".

    WHAT HE HAS RUN OUT OF IS RUNNING LOW TOO (2026-12-26). Asked whether it
    should "also have it list good sellers you've run out of": "yes". His two
    best earners had been off this list since November, because with none to
    sell he sold none for a month, which is how it tells a line he has given
    up. So one that sold in the last ninety days, and of which none is up for
    sale now, goes by how fast it went while he had it
    (restock.how_fast), and has "ran_out", the day of its last sale.
    Only if building it would make money now: he may have stopped for a reason.
    When the last prices are more than a day old (OLD_PRICES_SECONDS) they don't
    say what it would do now, and it stays on the list with their age.

    Each is for the hub it earns the most at: see _at_their_best_hub, which
    also says what refresh and allow_live are about.

    Ranked on realized profit over the last `window_days` (90 by
    default), NOT on the two-week window the restock RATE uses. Those
    windows want opposite things: the rate wants to react to how fast
    stock is moving right now, while "what earns me money" wants to sit
    still rather than reshuffle after one good week.

    An item with no sales in the window has no earnings to rank, so it
    falls outside the pool. That is deliberate -- something he has built
    but never sold is not a top ISK maker -- but it does mean a brand
    new product line won't appear here until it has sold something.
    """
    import report

    hub_name = _or_price_hub(price_hub)
    conn = get_connection()
    cur = conn.cursor()
    corp_ids = tuple(report._corp_ids_in_scope(cur, None))

    # Lines still being watched, by the same rule the shopping list's
    # "add this build to my plan" button uses -- see open_plan_products
    # for why asking the database for `archived_at IS NULL` here was
    # wrong. A COMPLETED line is not watching anything, so its product
    # is a candidate again.
    planned = set(open_plan_products())

    # The candidate pool: his best earners over the ranking window.
    if limit is None:
        limit = db.get_top_earners_limit()
    if window_days is None:
        window_days = db.get_top_earners_window_days()
    since = (datetime.datetime.now(datetime.timezone.utc)
             - datetime.timedelta(days=window_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    profit_by_type = report.get_net_profit_by_type_id(since=since)

    built = manufactured_product_ids(cur, corp_ids)

    # RANK ONLY WHAT HE PRODUCES, and rank it BEFORE cutting to `limit`
    # (the maintainer, 2026-10-25: "Astro-Inertial Compact Missile Guidance and
    # Pithum C-Type EM Shield Amplifier are not buildable items... You
    # can't rely strictly on top selling items. It needs to be top
    # sellers that I produce").
    #
    # The first version ranked ALL earners and intersected with `built`
    # afterwards. Items he trades rather than makes -- faction modules,
    # filaments, boosters -- took five of his fifteen slots, so a "top
    # 15" was really a top 10 of things he could act on, and the five
    # that displaced them could never be suggested by a panel about
    # going and building something.
    #
    # Items an OPEN line is watching come out before ranking too, for
    # the same reason: one already being tracked above shouldn't hold a
    # slot here. A line he has FINISHED watches nothing, so its product
    # is a candidate again -- see open_plan_products.
    #
    # Only items he actually MADE money on. A line that lost ISK over
    # the window is not a top earner, and ranking by a negative number
    # would let the worst of them in whenever he has fewer than `limit`
    # profitable lines.
    candidates = built - planned
    earners = sorted(
        ((type_id, net) for type_id, net in profit_by_type.items()
         if net > 0 and type_id in candidates),
        key=lambda kv: -kv[1])
    top_earner_ids = {type_id for type_id, _net in earners[:limit]}

    def name_of(type_id):
        cur.execute("SELECT name FROM items WHERE type_id = ?", (type_id,))
        row = cur.fetchone()
        return row[0] if row else f"type_id {type_id}"

    out, held_out = [], []

    def hold(type_id, reason, detail):
        held_out.append({"product_type_id": type_id, "name": name_of(type_id),
                         "net_profit": profit_by_type.get(type_id, 0.0), "reason": reason, "detail": detail})
    in_use = set(_blueprint_mod().get_blueprint_item_ids_in_use(cur))
    # How long a batch takes goes by the attempts it takes, so by the decryptor.
    decryptors = {type_id: found.get("decryptor") for type_id, found in _last_priced(sorted(top_earner_ids), hub_name).items()}
    for product_type_id in sorted(top_earner_ids):
        steps = expand_steps(cur, product_type_id, 1, corp_ids)
        if not steps:
            hold(product_type_id, "no_chain", "no blueprint chain found, so there is nothing to tell you to start")
            continue
        in_flight = _in_flight(cur, product_type_id, corp_ids)
        # How long a batch takes is worked out further down, for what gets
        # that far.
        status = restock.restock_status(cur, product_type_id, (), corp_ids,
                                        in_flight=in_flight)
        rate = status["rate"]

        # THE RATE GATES COME BEFORE THE STOCK MATHS, because the stock
        # maths is built on the rate. Days of cover, the trigger and the
        # suggested quantity all divide by units-per-day, so when the
        # rate is noise, "0.0 days of cover, start now" is not a finding
        # -- it is the noise talking. Without these the list fills with
        # things he built once and sold out of months ago, which read as
        # "start now" forever and drown the few that need it.
        #
        # Their ORDER decides nothing about which rows appear -- every
        # gate here has to pass -- but it decides which REASON the panel
        # gives, so each one covers the case it can describe precisely:
        # nothing selling at all, then a rate too thin to divide by,
        # then the stock itself.
        if status["days_of_cover"] is None:
            # Nothing sold in the rate window, so there is no rate and
            # no cover to compute. Reachable whenever the RANKING window
            # is longer than the rate window: something that earned well
            # six months ago still ranks, and still isn't selling.
            hold(product_type_id, "not_selling", status["reason"])
            continue
        # One or two sales cannot carry a rate. This is the gate that
        # holds the Dominix Navy Issue back on a single sale in thirty
        # days, and the maintainer confirmed that is what he wants (2026-10-25:
        # "The dominix doesn't need to be included") -- so it stays, and
        # now says so out loud instead of dropping the item in silence.
        #
        # NOT THE SAME AS HAVING RUN OUT (2026-12-26). His two best sellers
        # were "too seldom to tell how fast" after 256 and 333 sales, because
        # the last of them went five weeks before. That is not seldom.
        ran_out = rate["none_for_sale"]
        sold = f"{rate['sales']} sales in {rate['window_days']} days, the last on {rate['last_sale'][:10]}"
        if not (rate["is_live"] or ran_out) and rate["sales"] >= restock.MIN_SALES_FOR_SHORT_WINDOW:
            hold(product_type_id, "not_selling", f"{sold}. {status['position']['listed']:,} up for sale now")
            continue
        if not (rate["is_live"] or ran_out):
            hold(product_type_id, "too_thin", f"{rate['sales']} sale{'' if rate['sales'] == 1 else 's'} in "
                                              f"{rate['window_days']} days is too thin to read a rate from")
            continue
        batch = _new_batch(cur, product_type_id, corp_ids, usual_location(cur, product_type_id, corp_ids),
                           decryptors.get(product_type_id))
        _attach_materials(cur, [batch], corp_ids, hub_name=hub_name)
        _attach_people(cur, [batch], corp_ids, in_use)
        status = restock.restock_status(cur, product_type_id, batch["steps"], corp_ids, in_flight=in_flight)
        if not status["should_start"] or status["suggested_quantity"] <= 0:
            if ran_out:
                hold(product_type_id, "not_selling", f"{sold}. None is up for sale now, and you have {status['position']['total']:,}")
            else:
                hold(product_type_id, "stock_fine", status["reason"])
            continue
        # It told him to build 31 of a thing whose one copy he had used up two
        # months before (2026-12-28).
        runs = _runs_there_are(cur, product_type_id, corp_ids)
        if runs == 0:
            hold(product_type_id, "no_blueprint", f"{status['reason'].split(';')[0]}, but you have no blueprint for it any more")
            continue
        if runs is not None:
            status["suggested_quantity"] = min(status["suggested_quantity"], runs * (_blueprint_for_product(cur, product_type_id)[1] or 1))
        out.append({
            "product_type_id": product_type_id,
            "name": name_of(product_type_id),
            "restock": status,
            "ran_out": ran_out,
            "to_invent": has_to_be_invented(expand_steps(cur, product_type_id, status["suggested_quantity"], corp_ids)),
            # What put it in the pool, so the panel can show its ranking
            # rather than asking him to take "top earner" on trust.
            "net_profit": profit_by_type.get(product_type_id, 0.0),
        })
    try:
        _at_their_best_hub(out, hub_name, refresh=refresh, allow_live=allow_live)
    except Exception:
        # A pricing problem must not take the panel down. It falls back to
        # the earnings order it has always used.
        traceback.print_exc()
        for row in out:
            row.update(economics=None, sell_hub=None, picked=None, decryptor=None)
    for row in [row for row in out if row["ran_out"] and row["economics"]]:
        found = row["economics"]
        if not found.get("underwater") or found["age_seconds"] > OLD_PRICES_SECONDS:
            continue
        out.remove(row)
        hold(row["product_type_id"], "at_a_loss",
             f"The last one sold on {row['ran_out']}. Building one now would lose {-found['per_unit_margin']:,.0f} ISK at "
             f"{found['sold_at']}")
    conn.close()
    # Most profitable first. This used to sort by units moved, which was
    # the best available answer when the list was everything he builds;
    # now that the pool IS his top earners, ranking them by anything but
    # earnings would undo the gate at the point of display.
    # ORDERED BY WHAT THE BATCH IS WORTH TODAY, not by what the line
    # earned over the ranking window (the maintainer, 2026-10-26).
    #
    # The pool is still chosen on realised earnings, deliberately: a line
    # that is currently underwater has to stay IN, because "your top
    # seller is losing money" is the most useful thing this panel can
    # say, and ranking it out would hide exactly that. What changes is
    # the order the survivors appear in.
    #
    # The score is per-unit margin x the quantity this panel is
    # suggesting -- "building this batch makes 2.1M, that one makes
    # 300k". Not margin PER UNIT, which would float an expensive thing he
    # sells twice a month above the cheap line he shifts in volume; the
    # original ranking avoided that trap and this must not reintroduce
    # it.
    #
    # Never a fetch, unless allow_live: this runs on every render of the page.
    _rank_by_current_value(out)
    held_out.sort(key=lambda e: -e["net_profit"])
    # No second cut here: `limit` already bounded the pool, and applying
    # it again would be a no-op that reads like a second, different cap.
    return {
        "suggestions": out,
        "limit": limit,
        "window_days": window_days,
        "funnel": {
            "built": len(built),
            "unplanned": len(candidates),
            "ranked": len(earners),
            "pool": len(top_earner_ids),
        },
        "held_out": held_out,
    }


def work_out_prices(hub_name=None, include_archived=False, allow_live=False):
    """
    Price every line and the running-low list again, and keep the answers for
    when the page is next opened. "Price now" does it, and so does loading the
    hubs' prices for any other page (2026-12-26): the plan only took part when
    it was opened within five minutes of that, so with prices loaded several
    times a day its own were twelve days old.
    """
    hub_name = _or_price_hub(hub_name)
    pick_decryptors(hub_name, allow_live=allow_live)
    product_economics(None, hub_name, lines=get_plan(include_archived=include_archived), allow_live=allow_live)
    restock_scope(price_hub=hub_name, allow_live=allow_live)


def restock_suggestions(limit=None, window_days=None):
    """
    Just the rows, for callers that don't need the funnel.

    A thin wrapper on restock_scope rather than a second implementation:
    see that function's note on what a parallel copy of this gate costs.
    """
    return restock_scope(limit=limit, window_days=window_days, refresh=False)["suggestions"]
