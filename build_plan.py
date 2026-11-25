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
import sqlite3
import time

import db
import restock
from db import get_connection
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

# Time skills per activity, {skill_type_id: percent per level}. Used only
# to RANK characters against each other, never to quote a job duration --
# real job time also depends on the blueprint's TE, the structure and its
# rigs, none of which belong in a "who should do this" comparison.
SPEED_SKILLS = {
    MANUFACTURING: {3380: 4, 3388: 3},            # Industry, Advanced Industry
    RESEARCH_TE: {3403: 5, 3388: 3},              # Research, Advanced Industry
    RESEARCH_ME: {3409: 5, 3388: 3},              # Metallurgy, Advanced Industry
    COPYING: {3402: 5, 3388: 3},                  # Science, Advanced Industry
    INVENTION: {3388: 3},                         # Advanced Industry
}


# --------------------------------------------------------------------------
# The plan itself
# --------------------------------------------------------------------------

def add_item(product_type_id, target_quantity, note=None, assigned_character_id=None):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        "INSERT INTO build_plan_items (product_type_id, target_quantity, note, "
        "assigned_character_id, created_at) VALUES (?, ?, ?, ?, ?)",
        (int(product_type_id), max(1, int(target_quantity)), note or None,
         assigned_character_id, time.time()))
    conn.commit()
    item_id = cur.lastrowid
    conn.close()
    return item_id


def open_plan_products():
    """
    {product_type_id: line} for every plan line still being WATCHED: not
    archived, and with work left to do.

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
            for item in get_plan(with_suggestions=False)
            if item["archived_at"] is None and item["remaining"] > 0}


def add_from_build(products, note=None):
    """
    Record builds a shopping list was just priced for, so their material
    is counted as committed from now on (the maintainer, 2026-10-25, step 3 of the
    committed-materials plan).

    `products` is [{"product_type_id", "quantity", "name"}] -- what the
    list is actually for.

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
        item_id = add_item(type_id, quantity, note=note)
        added.append({
            "product_type_id": type_id,
            "name": product.get("name"),
            "quantity": quantity,
            "item_id": item_id,
            "remaining": quantity,
        })
    return {"added": added, "already_planned": already}


_UNSET = object()


def update_item(item_id, target_quantity=None, quantity_offset=None,
                assigned_character_id=_UNSET, note=_UNSET, archived=None,
                build_location_id=_UNSET):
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
    if not sets:
        return
    conn = get_connection()
    conn.execute(f"UPDATE build_plan_items SET {', '.join(sets)} WHERE id = ?",
                 (*params, int(item_id)))
    conn.commit()
    conn.close()


def delete_item(item_id):
    conn = get_connection()
    conn.execute("DELETE FROM build_plan_items WHERE id = ?", (int(item_id),))
    conn.commit()
    conn.close()


def _rows(cur, include_archived):
    where = "" if include_archived else "WHERE archived_at IS NULL"
    cur.execute(f"""
        SELECT bpi.id, bpi.product_type_id, COALESCE(i.name, 'type_id ' || bpi.product_type_id),
               bpi.target_quantity, bpi.quantity_offset, bpi.assigned_character_id,
               bpi.note, bpi.created_at, bpi.archived_at, bpi.build_location_id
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
          AND end_date >= ?
    """, (product_type_id, MANUFACTURING, since))
    delivered = add(cur.fetchall())

    if corp_ids:
        placeholders = ",".join("?" * len(corp_ids))
        cur.execute(f"""
            SELECT blueprint_type_id, runs FROM corporation_industry_jobs
            WHERE product_type_id = ? AND activity_id = ? AND status = 'delivered'
              AND end_date >= ? AND corporation_id IN ({placeholders})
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


def _speed_score(skill_levels, activity_id):
    """
    A relative "who finishes sooner" number, as a percentage reduction.

    Deliberately NOT a job duration. Real time also depends on the
    blueprint's TE, the structure and its rigs -- none of which vary by
    character, which is the only question being asked here.
    """
    return sum(percent * skill_levels.get(skill_type_id, 0)
               for skill_type_id, percent in SPEED_SKILLS.get(activity_id, {}).items())


def suggest_characters(blueprint_type_id, activity_id, characters=None):
    """
    Every active character ranked for one step, best first.

    Each entry: {character_id, name, can_do, missing, free_slots,
    speed_score, invention_chance, reason}.

    Characters who CAN'T run the job are kept, last, with the skills they
    are missing -- "nobody can do this yet, and here is what Pilot Beta
    needs" is the answer the maintainer actually wants when an alt isn't ready, and
    an empty list would just look broken.
    """
    import industry_calculator

    conn = get_connection()
    cur = conn.cursor()
    requirements = _activity_requirements(cur, blueprint_type_id, activity_id)
    if characters is None:
        characters = db.list_characters(active_only=True)

    rows = []
    for character in characters:
        character_id = character["character_id"]
        cur.execute("SELECT skill_type_id, trained_skill_level FROM character_skills "
                    "WHERE character_id = ?", (character_id,))
        skill_levels = dict(cur.fetchall())
        can_do, missing = _meets_requirements(skill_levels, requirements)

        slots = industry_calculator.get_job_slot_status(character_id)
        free = (slots["manufacturing_slots_free"] if activity_id == MANUFACTURING
                else slots["science_slots_free"])

        chance = None
        if activity_id == INVENTION:
            probability = industry_calculator.get_invention_probability(
                blueprint_type_id, character_id)
            chance = probability["chance"] if probability else None

        rows.append({
            "character_id": character_id,
            "name": character["name"],
            "can_do": can_do,
            "missing": missing,
            "free_slots": free,
            "speed_score": _speed_score(skill_levels, activity_id),
            "invention_chance": chance,
        })
    conn.close()

    def sort_key(row):
        # Can-do first, then someone with a slot open now, then the
        # activity's own measure of doing it WELL: for invention that's
        # the success chance (it decides how many attempts a BPC costs),
        # for everything else it's speed.
        quality = row["invention_chance"] if activity_id == INVENTION else None
        if quality is None:
            quality = row["speed_score"] / 100.0
        return (not row["can_do"], row["free_slots"] <= 0, -quality, -row["free_slots"])

    rows.sort(key=sort_key)
    for row in rows:
        if not row["can_do"]:
            row["reason"] = "missing " + ", ".join(
                f"{m['name']} {m['required']}" for m in row["missing"][:3])
        elif activity_id == INVENTION and row["invention_chance"] is not None:
            row["reason"] = (f"{row['invention_chance'] * 100:.1f}% success, "
                             f"{row['free_slots']} science slot(s) free")
        else:
            row["reason"] = (f"{row['speed_score']}% faster from skills, "
                             f"{row['free_slots']} slot(s) free")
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
    """
    import industry_calculator.blueprints as _blueprints

    originals, bpc_runs = 0, 0
    cur.execute("SELECT quantity, runs FROM character_blueprints WHERE type_id = ?",
                (blueprint_type_id,))
    rows = list(cur.fetchall())
    if corp_ids:
        placeholders = ",".join("?" * len(corp_ids))
        cur.execute(f"SELECT quantity, runs FROM corporation_blueprints "
                    f"WHERE type_id = ? AND corporation_id IN ({placeholders})",
                    (blueprint_type_id, *corp_ids))
        rows.extend(cur.fetchall())
    for quantity, runs in rows:
        if _blueprints.is_blueprint_original(quantity):
            originals += 1
        elif runs and runs > 0:
            bpc_runs += runs
    return originals, bpc_runs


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


def expand_steps(cur, product_type_id, units_remaining, corp_ids=()):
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
    production run stalls halfway.
    """
    steps = []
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
                inventor_type_id, db.get_primary_character_id())
            chance = (probability or {}).get("chance") or base_probability or 0.3
            runs_per_bpc = (probability or {}).get("final_runs") or 1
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
                    "running_attempts": running_attempts,
                    "running_until": running_until,
                    "detail": (f"~{remaining_attempts} more attempts at "
                               f"{chance * 100:.1f}% for {copies_short} usable "
                               f"copies{delivering}"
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
                    "detail": (f"nothing to start -- {running_attempts} attempts "
                               f"already running"
                               + (f", delivering {running_until[:16].replace('T', ' ')}"
                                  if running_until else "")),
                })

    steps.append({
        "activity_id": MANUFACTURING,
        "blueprint_type_id": blueprint_type_id,
        "runs": runs_needed,
        "detail": f"{runs_needed} run(s) x {per_run} = {runs_needed * per_run} units",
    })
    return steps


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
    product, or None if he has never built it.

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
        extra, params = "", [MANUFACTURING, product_type_id]
        if scope:
            extra = f" AND corporation_id IN ({','.join('?' * len(scope))})"
            params.extend(scope)
        cur.execute(f"""
            SELECT facility_id, end_date FROM {table}
            WHERE activity_id = ? AND product_type_id = ? AND status = 'delivered'
              AND facility_id IS NOT NULL{extra}
            ORDER BY end_date DESC LIMIT 1
        """, params)
        row = cur.fetchone()
        if row and (best_date is None or (row[1] or "") > best_date):
            best_facility, best_date = row[0], row[1] or ""
    return best_facility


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

    Shared by committed_materials and get_plan's allocation so the two
    cannot disagree about what a step eats -- the drift that bit the
    restock funnel when it grew its own copy of a ranking rule.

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
    me = (_best_owned_me(cur, step["blueprint_type_id"], corp_ids)
          if activity_id == MANUFACTURING else 0)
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

    * Archived lines are excluded -- that is what archiving means.

    exclude_product_type_ids drops the lines for products the caller is
    pricing right now, so a shopping list for 50 Hobgoblins isn't told
    that its own plan line has already claimed the minerals.

    Returns quantities only. This function deliberately does not know
    what you HOLD: the caller owns the owned-minus-committed arithmetic,
    so that this number means one thing -- "the plan wants this much" --
    whoever asks.
    """
    import industry_calculator as _ic
    import report

    conn = get_connection()
    cur = conn.cursor()
    corp_ids = tuple(report._corp_ids_in_scope(cur, None))

    committed = {}
    for item in get_plan(with_suggestions=False):
        if item["archived_at"] is not None or item["remaining"] <= 0:
            continue
        if item["product_type_id"] in exclude_product_type_ids:
            continue
        for step in item["steps"]:
            for r in _step_materials(cur, step, corp_ids):
                entry = committed.setdefault(
                    r["type_id"], {"name": r.get("name"), "quantity": 0})
                entry["quantity"] += r["quantity"]
                if not entry["name"]:
                    entry["name"] = r.get("name")
    conn.close()
    return committed


def _blueprint_mod():
    import industry_calculator.blueprints as _blueprints
    return _blueprints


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
    me = _best_owned_me(cur, step["blueprint_type_id"], corp_ids)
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
         note, created_at, archived_at, build_location_id) in rows:
        done = _delivered_output(cur, product_type_id, _iso(created_at), corp_ids) + offset
        in_flight = _in_flight(cur, product_type_id, corp_ids)
        remaining = max(0, target - done - in_flight)
        steps = expand_steps(cur, product_type_id, remaining, corp_ids) if remaining else []
        if with_suggestions:
            for step in steps:
                candidates = suggest_characters(step["blueprint_type_id"], step["activity_id"])
                step["candidates"] = candidates
                step["suggested"] = next((c for c in candidates if c["can_do"]), None)
                step["activity_label"] = ACTIVITY_LABELS.get(step["activity_id"], "?")
                _attach_job_count(cur, step, corp_ids, in_use_blueprints)
        # "When do I need to start building more?" (the maintainer, 2026-10-15).
        # Note this uses the steps for a FULL rebuild, not the steps for
        # whatever is left of the current target -- the lead time asked
        # about is "how long until a new batch lands", which doesn't
        # depend on how far through this plan line he happens to be.
        rebuild_steps = steps or expand_steps(cur, product_type_id, 1, corp_ids)
        restock_status = restock.restock_status(
            cur, product_type_id, rebuild_steps, corp_ids, in_flight=in_flight)

        items.append({
            "id": item_id,
            "product_type_id": product_type_id,
            "name": name,
            "target_quantity": target,
            "quantity_offset": offset,
            "done": done,
            "in_flight": in_flight,
            "remaining": remaining,
            "complete": remaining == 0,
            "assigned_character_id": assigned,
            "note": note,
            "created_at": created_at,
            "archived_at": archived_at,
            "steps": steps,
            "restock": restock_status,
            # Explicitly chosen, or the last place he built it. NULL/None
            # means "wherever", which is what every line did before this
            # existed and remains the honest reading of "not pinned".
            "build_location_id": build_location_id,
            "effective_location_id": (build_location_id
                                      if build_location_id is not None
                                      else last_built_location(cur, product_type_id,
                                                               corp_ids)),
            "location_is_default": build_location_id is None,
            # Invented copies this target doesn't reach -- see
            # _idle_copy_capacity for why it reports the cost too.
            "idle_copies": (_idle_copy_capacity(cur, product_type_id, remaining,
                                                corp_ids, in_use_blueprints)
                            if with_suggestions else None),
        })

    if with_materials:
        _attach_materials(cur, items, corp_ids, hub_name=hub_name)
    conn.close()
    return items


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
    live ESI call per material per step. When the cache is cold, prices
    are unavailable and the substitution declines -- quantities are
    still right, which is what the copy button needs.
    """
    import station_trading
    from industry_calculator.substitution import price_with_substitutions

    # THE HUB THE PAGE IS PRICING AT, not whatever the app default
    # happens to be (2026-10-26). The Build Plan grew a hub selector for
    # the profitability figures, and this still read the default -- so a
    # line could say "makes 21,000 ISK at Amarr" with a copy-to-buy list
    # priced at Dodixie right beside it. One row, two hubs, neither of
    # them stated.
    hub_name = hub_name or _app_default_hub()
    try:
        hub_caches = station_trading.peek_full_hub_caches()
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

    # type_id -> units already promised to an earlier step.
    reserved = {}

    for item in items:
        location_id = item.get("effective_location_id")
        for step in item.get("steps") or []:
            requirements = [
                {"type_id": m["type_id"], "name": m["name"],
                 "quantity": m["quantity"], "base_quantity": m["quantity"]}
                for m in _step_materials(cur, step, corp_ids)
            ]
            if not requirements:
                step["materials"] = []
                step["to_buy_count"] = 0
                step["substitutions"] = []
                continue

            (_requirements, line_items, _total, substitutions,
             _notes) = price_with_substitutions(
                requirements, hub_name, location_id,
                reserved_by_type=dict(reserved), hub_caches=hub_caches)

            materials = []
            for line in line_items:
                from_stock = ((line.get("qty_from_cost_basis") or 0)
                              + (line.get("qty_from_untracked_assets") or 0))
                if from_stock:
                    reserved[line["type_id"]] = (
                        reserved.get(line["type_id"], 0) + from_stock)
                materials.append({
                    "type_id": line["type_id"],
                    "name": line["name"],
                    "quantity": line["quantity"],
                    "from_stock": from_stock,
                    # qty_from_market IS "what's left to buy" -- the same
                    # number the shopping list's to-buy button copies.
                    "to_buy": line.get("qty_from_market") or 0,
                })
            step["materials"] = materials
            step["to_buy_count"] = sum(1 for m in materials if m["to_buy"] > 0)
            # What got swapped for its own ingredients, so the page can
            # say "and you'll need to build these first" rather than the
            # minerals appearing from nowhere.
            step["substitutions"] = substitutions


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


def _rank_by_current_value(rows, price_hub):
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
    economics = {}
    if price_hub:
        try:
            economics = db.get_build_economics(
                [row["product_type_id"] for row in rows], price_hub)
        except Exception:
            # A pricing cache problem must not take the panel down; it
            # falls back to the earnings order it has always used.
            economics = {}

    for row in rows:
        current = economics.get(row["product_type_id"])
        row["economics"] = current
        row["current_batch_value"] = None
        if current and current.get("priced") and current.get("per_unit_margin") is not None:
            quantity = max(1, int(row["restock"].get("suggested_quantity") or 1))
            row["current_batch_value"] = current["per_unit_margin"] * quantity

    rows.sort(key=lambda row: (
        0 if row["current_batch_value"] is not None else 1,
        -(row["current_batch_value"] if row["current_batch_value"] is not None
          else row["net_profit"]),
    ))


def restock_scope(limit=None, window_days=None, price_hub=None):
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
                "stock_fine".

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
    for product_type_id in sorted(top_earner_ids):
        steps = expand_steps(cur, product_type_id, 1, corp_ids)
        if not steps:
            held_out.append({
                "product_type_id": product_type_id,
                "name": name_of(product_type_id),
                "net_profit": profit_by_type.get(product_type_id, 0.0),
                "reason": "no_chain",
                "detail": "no blueprint chain found, so there is nothing to tell you to start",
            })
            continue
        in_flight = _in_flight(cur, product_type_id, corp_ids)
        status = restock.restock_status(cur, product_type_id, steps, corp_ids,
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
            held_out.append({
                "product_type_id": product_type_id,
                "name": name_of(product_type_id),
                "net_profit": profit_by_type.get(product_type_id, 0.0),
                "reason": "not_selling",
                "detail": status["reason"],
            })
            continue
        # One or two sales cannot carry a rate. This is the gate that
        # holds the Dominix Navy Issue back on a single sale in thirty
        # days, and the maintainer confirmed that is what he wants (2026-10-25:
        # "The dominix doesn't need to be included") -- so it stays, and
        # now says so out loud instead of dropping the item in silence.
        if not rate["is_live"]:
            held_out.append({
                "product_type_id": product_type_id,
                "name": name_of(product_type_id),
                "net_profit": profit_by_type.get(product_type_id, 0.0),
                "reason": "too_thin",
                "detail": (f"{rate['sales']} sale"
                           f"{'' if rate['sales'] == 1 else 's'} in "
                           f"{rate['window_days']} days is too thin to read a rate from"),
            })
            continue
        if not status["should_start"] or status["suggested_quantity"] <= 0:
            held_out.append({
                "product_type_id": product_type_id,
                "name": name_of(product_type_id),
                "net_profit": profit_by_type.get(product_type_id, 0.0),
                "reason": "stock_fine",
                "detail": status["reason"],
            })
            continue
        out.append({
            "product_type_id": product_type_id,
            "name": name_of(product_type_id),
            "restock": status,
            # What put it in the pool, so the panel can show its ranking
            # rather than asking him to take "top earner" on trust.
            "net_profit": profit_by_type.get(product_type_id, 0.0),
        })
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
    # Prices come from the cache only (db.get_build_economics), never a
    # fetch: this runs on every render of the page.
    _rank_by_current_value(out, price_hub)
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


def restock_suggestions(limit=None, window_days=None):
    """
    Just the rows, for callers that don't need the funnel.

    A thin wrapper on restock_scope rather than a second implementation:
    see that function's note on what a parallel copy of this gate costs.
    """
    return restock_scope(limit=limit, window_days=window_days)["suggestions"]
