"""
industry_calculator.skills -- job-slot skill gating (how many concurrent
jobs a character can run), per-activity skill requirement checks, active
jobs by product type, per-run material requirements (ME-adjusted), and
invention materials/probability. Pulled out of the original flat
industry_calculator.py during the 2026-09 package split (see
PACKAGING_PLAN.md) -- purely a physical move, no behavior changed.

Unlike pricing.py/blueprints.py, nothing in this file calls another
monkeypatched name from within itself (it only DEFINES several of them:
check_activity_skills, get_material_requirements,
get_invention_materials, get_invention_probability) so no
`import industry_calculator as _ic` qualification is needed here --
callers in OTHER submodules are the ones that qualify their calls into
this file, not the other way around.
"""
import math

from db import get_connection, get_primary_character_id

from .constants import (
    MANUFACTURING_ACTIVITY_ID,
    TIME_EFFICIENCY_ACTIVITY_ID,
    MATERIAL_EFFICIENCY_ACTIVITY_ID,
    INVENTION_ACTIVITY_ID,
    BASE_INVENTED_ME,
    BASE_INVENTED_TE,
    DECRYPTORS,
)

# ---------------------------------------------------------------------------
# Skill-gating + job slots
# ---------------------------------------------------------------------------

# Job SLOT skills (how many jobs you can run at once) -- NOT the same as
# sde_activity_skills (which skill LEVEL a specific blueprint's activity
# requires to run at all; see check_activity_skills below). Confirmed via
# two independent sources while adding this (everef.net's in-game skill
# descriptions, cross-checked against support.eveonline.com's "Activities
# and Job Types" article): manufacturing jobs draw from one slot pool,
# research/copying/invention jobs share a SEPARATE "Science" pool --
# "Manufacturing Activities do not compete with Science Activities for
# their respective Job availability" (support.eveonline.com). Reactions
# have their own third pool (Reactor slots) -- out of scope here per
# The maintainer's "I can't do that right now", so reaction jobs are counted in
# neither bucket below rather than miscounted into one.
#
# Both pools start at 1 slot with NO skills trained, +1 per level from
# each of two skills (the "Advanced" skill unlocks only after the base
# skill hits level V, but this formula doesn't need to know that --
# summing both levels is correct either way since the Advanced skill
# can't be above 0 until the prerequisite is met).
MASS_PRODUCTION_SKILL_ID = 3387          # "+1 additional manufacturing job per level"
ADVANCED_MASS_PRODUCTION_SKILL_ID = 24625  # "+1 additional manufacturing job per level"
LABORATORY_OPERATION_SKILL_ID = 3406      # "+1 additional research job per level"
ADVANCED_LABORATORY_OPERATION_SKILL_ID = 24624  # "+1 additional research job per level"

# Activity IDs that draw from the shared "Science" job-slot pool --
# includes copying (5) even though this app has no copying calculator,
# since a copying job you have running still occupies a real slot and
# would otherwise make science_slots_used undercount.
SCIENCE_SLOT_ACTIVITY_IDS = (TIME_EFFICIENCY_ACTIVITY_ID, MATERIAL_EFFICIENCY_ACTIVITY_ID, 5, INVENTION_ACTIVITY_ID)


# Job statuses that still occupy a manufacturing/science slot -- everything
# else (delivered/cancelled/reverted) has freed its slot. Before the maintainer,
# 2026-08-29's manufactured_lots.py feature, character_industry_jobs was
# ONLY EVER synced with include_completed=False, so this table held
# nothing but still-in-progress jobs and no status filter was needed here
# at all -- get_job_slot_status and get_active_jobs_by_product_type both
# just counted/listed every row. Once the sync switched to
# include_completed=True (so delivered jobs could become manufactured
# cost-basis lots), that assumption broke silently: without this filter,
# a delivered job from months ago would still count against your slots
# forever. Both functions below now filter on this explicitly.
STILL_OCCUPYING_SLOT_STATUSES = ("active", "paused", "ready")


def _trained_skill_level(cur, character_id, skill_type_id):
    cur.execute(
        "SELECT trained_skill_level FROM character_skills WHERE character_id = ? AND skill_type_id = ?",
        (character_id, skill_type_id),
    )
    row = cur.fetchone()
    return row[0] if row else 0


def get_job_slot_status(character_id):
    """
    Manufacturing and Science (research/copying/invention) job slots for
    ONE character: total (from that character's own trained skill
    levels, see the constants above), used (character_industry_jobs,
    filtered to STILL_OCCUPYING_SLOT_STATUSES -- see that constant's
    comment), and free (total - used, floored at 0 in case a slot skill
    was trained DOWN somehow between syncs -- shouldn't happen, but
    better than a confusing negative number).

    character_id is required, not optional (the maintainer, 2026-08-29 -- multi-
    character support): job slots are a genuinely per-character resource
    (each character trains their own Mass Production/Lab Operation
    skills and has their own slot pool), so there's no meaningful
    "combined" answer the way owned-blueprint listings have -- the
    Production page shows one of these per character instead.
    """
    conn = get_connection()
    cur = conn.cursor()

    manufacturing_slots_total = 1 + _trained_skill_level(cur, character_id, MASS_PRODUCTION_SKILL_ID) \
        + _trained_skill_level(cur, character_id, ADVANCED_MASS_PRODUCTION_SKILL_ID)
    science_slots_total = 1 + _trained_skill_level(cur, character_id, LABORATORY_OPERATION_SKILL_ID) \
        + _trained_skill_level(cur, character_id, ADVANCED_LABORATORY_OPERATION_SKILL_ID)

    # Counts CORP jobs this character installed as well as personal ones
    # (2026-10-04). A job run from a corp blueprint still occupies a slot
    # belonging to whoever placed it -- EVE charges the installer's slot,
    # not the corporation's -- so leaving them out under-reported usage and
    # could show free slots that don't exist. With most of the maintainer's
    # blueprints corp-owned, that was most of his jobs.
    #
    # UNION ALL + a job_id de-dupe for the same reason manufactured_lots
    # does it: job_id is globally unique, so a job reported through both
    # endpoints is still one job and one slot.
    occupied = f"""
        SELECT job_id FROM character_industry_jobs
        WHERE character_id = ? AND activity_id IN ({{activities}})
          AND status IN ({','.join('?' for _ in STILL_OCCUPYING_SLOT_STATUSES)})
        UNION
        SELECT job_id FROM corporation_industry_jobs
        WHERE installer_id = ? AND activity_id IN ({{activities}})
          AND status IN ({','.join('?' for _ in STILL_OCCUPYING_SLOT_STATUSES)})
    """

    def count_slots(activity_ids):
        sql = occupied.format(activities=",".join("?" for _ in activity_ids))
        params = (character_id, *activity_ids, *STILL_OCCUPYING_SLOT_STATUSES,
                  character_id, *activity_ids, *STILL_OCCUPYING_SLOT_STATUSES)
        cur.execute(f"SELECT COUNT(*) FROM ({sql})", params)
        return cur.fetchone()[0]

    manufacturing_slots_used = count_slots((MANUFACTURING_ACTIVITY_ID,))
    science_slots_used = count_slots(tuple(SCIENCE_SLOT_ACTIVITY_IDS))
    conn.close()

    return {
        "character_id": character_id,
        "manufacturing_slots_total": manufacturing_slots_total,
        "manufacturing_slots_used": manufacturing_slots_used,
        "manufacturing_slots_free": max(0, manufacturing_slots_total - manufacturing_slots_used),
        "science_slots_total": science_slots_total,
        "science_slots_used": science_slots_used,
        "science_slots_free": max(0, science_slots_total - science_slots_used),
    }


def check_activity_skills(character_id, blueprint_type_id, activity_id):
    """
    Whether THIS character's TRAINED skill levels actually meet the
    minimum required to run this blueprint's given activity at all --
    different from get_invention_probability's skill bonus (which affects
    invention's success ODDS, not whether you can attempt it). Reads
    required skills from sde_activity_skills (imported by sde_import.py)
    and compares each against character_skills; a required skill with no
    row in character_skills at all is treated as trained_level 0 (never
    trained), same convention as everywhere else in this file.

    character_id is required (the maintainer, 2026-08-29 -- multi-character
    support): skill-gating only means something against a SPECIFIC
    character -- the one who actually owns the blueprint instance being
    checked (character_blueprints.character_id), not some combined or
    ambiguous "your" skills. Every caller now passes the owning
    character's id explicitly rather than this function silently reading
    from a single global character_skills table.

    Returns {meets_requirements, missing (list of {type_id, name,
    required_level, trained_level} for each skill that's short),
    required_skills (the full list, met or not, for display)}. An
    activity with NO required skills (most T1 manufacturing) always
    returns meets_requirements True with an empty list -- a real,
    correct answer, not a "couldn't check" placeholder.
    """
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT sas.skill_type_id, items.name, sas.level
        FROM sde_activity_skills sas
        JOIN items ON items.type_id = sas.skill_type_id
        WHERE sas.blueprint_type_id = ? AND sas.activity_id = ?
        ORDER BY items.name
    """, (blueprint_type_id, activity_id))
    required = cur.fetchall()

    required_skills = []
    missing = []
    for skill_type_id, name, required_level in required:
        trained_level = _trained_skill_level(cur, character_id, skill_type_id)
        entry = {
            "type_id": skill_type_id, "name": name,
            "required_level": required_level, "trained_level": trained_level,
        }
        required_skills.append(entry)
        if trained_level < required_level:
            missing.append(entry)
    conn.close()

    return {
        "meets_requirements": len(missing) == 0,
        "missing": missing,
        "required_skills": required_skills,
    }


def get_active_jobs_by_product_type():
    """
    Active manufacturing jobs, across EVERY character (the maintainer, 2026-08-29
    -- multi-character support: this is a "do I have any of these already
    in progress somewhere" cross-link, not a per-character view, so it
    stays combined rather than needing a character filter), grouped by
    the type_id of the item they're PRODUCING. Built for the Orders page
    cross-link (INDUSTRY_PLAN.md's "flag a sell order when you have an
    open industry job producing this"): a sell order sitting on stock
    you're already building more of is worth knowing about even before
    that job delivers.

    Filtered to STILL_OCCUPYING_SLOT_STATUSES -- character_industry_jobs
    is now synced with include_completed=True (see manufactured_lots.py),
    so unlike before this needs an explicit status filter to keep
    long-delivered jobs from showing up as "still building" forever; see
    that constant's comment for the full story.

    Manufacturing only, deliberately -- a research/invention job's
    product_type_id is the resulting blueprint/BPC, not a market-sellable
    item the way a manufacturing job's product is, so cross-linking those
    against sell orders wouldn't mean anything.

    Returns {product_type_id: [{job_id, blueprint_type_id, runs,
    end_date, character_id, character_name}, ...]} -- a list per product
    since more than one job (possibly from different characters) can be
    building the same item at once.
    """
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(f"""
        SELECT cij.product_type_id, cij.job_id, cij.blueprint_type_id, cij.runs, cij.end_date,
               cij.character_id, c.name
        FROM character_industry_jobs cij
        LEFT JOIN characters c ON c.character_id = cij.character_id
        WHERE cij.activity_id = ? AND cij.product_type_id IS NOT NULL
          AND cij.status IN ({','.join('?' for _ in STILL_OCCUPYING_SLOT_STATUSES)})
    """, (MANUFACTURING_ACTIVITY_ID, *STILL_OCCUPYING_SLOT_STATUSES))
    rows = cur.fetchall()
    conn.close()

    jobs_by_product = {}
    for product_type_id, job_id, blueprint_type_id, runs, end_date, character_id, character_name in rows:
        jobs_by_product.setdefault(product_type_id, []).append({
            "job_id": job_id, "blueprint_type_id": blueprint_type_id,
            "runs": runs, "end_date": end_date,
            "character_id": character_id, "character_name": character_name or f"Character {character_id}",
        })
    return jobs_by_product


def material_for_job(runs, base_quantity, modifier):
    """
    CCP's ME formula for ONE material in ONE job:
    max(runs, ceil(round(runs * base_quantity * modifier, 2))).

    Extracted so the per-job rounding lives in exactly one place. It is
    applied per JOB, never to a run total that will be split across
    several -- doing the latter under-counts, which is what made the
    shopping list come up short (see job_count's module docstring).
    """
    if runs <= 0:
        return 0
    return max(runs, math.ceil(round(runs * base_quantity * modifier, 2)))


def _material_rows(blueprint_type_id, activity_id):
    """
    (material_type_id, name, base_quantity) for one blueprint activity.

    LEFT JOIN, not JOIN -- a material's type_id can be a genuinely real
    SDE requirement whose name just hasn't been synced into `items` yet.
    An INNER join here used to silently DROP that material from the
    requirements list entirely, so build_cost quietly undercounted with
    no flag anywhere. ORDER BY sorts NULL names last.
    """
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT sbm.material_type_id, items.name, sbm.quantity
        FROM sde_blueprint_materials sbm
        LEFT JOIN items ON sbm.material_type_id = items.type_id
        WHERE sbm.blueprint_type_id = ? AND sbm.activity_id = ?
        ORDER BY items.name IS NULL, items.name
    """, (blueprint_type_id, activity_id))
    rows = cur.fetchall()
    conn.close()
    return rows


def get_material_requirements_for_jobs(blueprint_type_id, run_split,
                                       material_efficiency,
                                       activity_id=MANUFACTURING_ACTIVITY_ID):
    """
    Material totals for a build that will be installed as SEVERAL jobs,
    given the per-job run counts from job_count.job_run_split.

    The reason this exists rather than callers passing a run total:
    rounding is per job, so sum(f(job) for job in split) is strictly
    greater than f(sum(split)) whenever the arithmetic lands on a
    fraction -- by 3 units on a 3-per-run material at ME 10 over ten
    1-run jobs, and more as ME and run count rise. Pricing the total as
    one job is what sent the maintainer shopping for too little.

    One query for the whole split rather than one per job: the rows are
    identical every time, and only the arithmetic differs.
    """
    rows = _material_rows(blueprint_type_id, activity_id)
    modifier = 1 - (material_efficiency / 100)
    requirements = []
    for material_type_id, name, base_quantity in rows:
        needed = sum(material_for_job(runs, base_quantity, modifier)
                     for runs in run_split)
        requirements.append({
            "type_id": material_type_id, "name": name or f"type_id {material_type_id}",
            "quantity": needed, "base_quantity": base_quantity,
        })
    return requirements


def get_material_requirements(blueprint_type_id, runs, material_efficiency, activity_id=MANUFACTURING_ACTIVITY_ID):
    """
    Actual material quantities needed for a job, applying CCP's real ME
    formula: required = max(runs, ceil(round(runs * base_quantity * (1 - ME/100), 2))).
    Confirmed against two independent sources while building this: CCP's
    own IndustryFormulas.pdf (eve-industry.org -- "required = max(runs,
    ceil(round(runs * baseQuantity * materialModifier, 2)))") and
    support.eveonline.com's Material Efficiency Research article, which
    separately confirms materials round UP and that a "1 unit per run"
    material is unaffected by ME -- both automatically fall out of the
    max(runs, ...) floor here (when base_quantity == 1, runs * 1 *
    modifier <= runs always, so the floor wins and ME has no effect,
    exactly as documented).
    """
    rows = _material_rows(blueprint_type_id, activity_id)
    modifier = 1 - (material_efficiency / 100)
    requirements = []
    for material_type_id, name, base_quantity in rows:
        needed = material_for_job(runs, base_quantity, modifier)
        requirements.append({
            "type_id": material_type_id, "name": name or f"type_id {material_type_id}",
            "quantity": needed, "base_quantity": base_quantity,
        })
    return requirements


def get_invention_materials(blueprint_type_id, attempts, decryptor_key=None):
    """
    Invention material requirements -- deliberately NOT run through the
    ME reduction formula get_material_requirements uses. Invention
    materials aren't reduced by the input blueprint's ME/TE at all; each
    attempt consumes exactly base_quantity of each material (confirmed by
    inspecting real invention material rows, e.g. 125mm Gatling
    AutoCannon I Blueprint needs exactly 1x Datacore - Nuclear Physics +
    1x Datacore - Mechanical Engineering per attempt). Returns the same
    {type_id, name, quantity, base_quantity} shape as
    get_material_requirements so price_materials can be reused as-is.

    If decryptor_key is given (a DECRYPTORS key), one decryptor per
    attempt is appended as its own line item -- decryptors are "consumed
    with the invention job" (support.eveonline.com), so buying them is a
    real cost, priced the same cost-basis-first/market-fallback way as
    every other material via price_materials rather than tracked
    separately.
    """
    conn = get_connection()
    cur = conn.cursor()
    # LEFT JOIN, not JOIN -- same reasoning as get_material_requirements'
    # identical fix: a material genuinely required by this recipe
    # shouldn't silently disappear (and its cost with it) just because its
    # name hasn't been synced into `items` yet.
    cur.execute("""
        SELECT sbm.material_type_id, items.name, sbm.quantity
        FROM sde_blueprint_materials sbm
        LEFT JOIN items ON sbm.material_type_id = items.type_id
        WHERE sbm.blueprint_type_id = ? AND sbm.activity_id = ?
        ORDER BY items.name IS NULL, items.name
    """, (blueprint_type_id, INVENTION_ACTIVITY_ID))
    rows = cur.fetchall()
    conn.close()

    materials = [
        {"type_id": type_id, "name": name or f"type_id {type_id}", "quantity": base_quantity * attempts, "base_quantity": base_quantity}
        for type_id, name, base_quantity in rows
    ]

    # Only add the decryptor line if this blueprint actually HAS an
    # invention recipe imported (rows non-empty). get_invention_job's
    # "no recipe imported" guard is `if not materials: return None` --
    # appending the decryptor unconditionally used to make `materials`
    # non-empty (just the decryptor, no real materials) even when `rows`
    # was empty, silently bypassing that guard whenever a decryptor was
    # selected for a blueprint with no invention recipe on file. There's
    # also no real-world job for a decryptor to attach to in that case,
    # so skipping it here isn't just a workaround -- it's the correct
    # material list for "no invention job exists to price."
    decryptor = DECRYPTORS.get(decryptor_key) if decryptor_key else None
    if decryptor and materials:
        materials.append({
            "type_id": decryptor["type_id"], "name": decryptor["name"],
            "quantity": attempts, "base_quantity": 1,
        })

    return materials


def get_invention_probability(blueprint_type_id, character_id, decryptor_key=None):
    """
    Invention success chance, adjusted with character_id's REAL trained
    skill levels when resolvable, and with a decryptor's effects when one
    is given -- confirmed formula via wiki.eveuniversity.org/Invention:

        chance = base_chance
                 * (1 + (science_skill_1_level + science_skill_2_level) / 30
                      + encryption_skill_level / 40)
                 * (1 + decryptor_probability_modifier)

    decryptor_key, if given, is a DECRYPTORS key -- its
    probability_modifier feeds the formula above, and its
    run_modifier/me_modifier/te_modifier are added onto the invented
    BPC's base product_runs/BASE_INVENTED_ME/BASE_INVENTED_TE (all
    additive, confirmed via the same source) to get the actual resulting
    BPC's final runs/ME/TE -- see final_runs/final_me/final_te below.
    None (the default) means no decryptor: chance uses a x1 factor and
    final_runs/me/te are just the base values, unchanged from before this
    was added.

    An invention activity always requires exactly two "science" skills
    plus one racial "Encryption Methods" skill -- identified here by name
    pattern (robust to any blueprint/faction) rather than a hardcoded
    per-item list. Falls back to the unmodified SDE base_chance
    (skill_adjusted False) if that 2-science/1-encryption pattern doesn't
    hold, or if character_id's level for any required skill can't be
    found in character_skills (not yet synced, or not trained at all) --
    the decryptor's probability modifier is still applied in that case,
    just on top of the un-skill-adjusted base_chance instead.

    character_id is required (the maintainer, 2026-08-31 fix -- same reasoning as
    check_activity_skills' own character_id: skill levels only mean
    something against a SPECIFIC character, never an ambiguous combined
    "your" skills). Before this fix, the lookup below had no character_id
    filter at all and just took whichever row `cur.fetchone()` happened
    to return first -- harmless with one character, silently arbitrary
    with more than one synced, since character_skills' primary key is
    (character_id, skill_type_id) and more than one row can exist for the
    same skill. Confirmed as a real, live bug while fixing the same
    pattern in market_universe._fetch_skill_levels and
    arbitrage_calculator.get_skill_based_fee_components. Callers pass the
    blueprint's actual owning character_id when there is one
    (character_blueprints.character_id); get_invention_amortization,
    which estimates a FRESH invention with no specific owned blueprint in
    play, uses db.get_primary_character_id() instead -- same "no specific
    owner -> primary character" convention get_skill_based_fee_components
    uses.

    Returns None only if this blueprint has no invention product row at
    all (i.e. get_invention_materials would also be empty).
    """
    decryptor = DECRYPTORS.get(decryptor_key) if decryptor_key else None

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT bp.product_type_id, items.name, bp.quantity, bp.probability
        FROM sde_blueprint_products bp
        LEFT JOIN items ON items.type_id = bp.product_type_id
        WHERE bp.blueprint_type_id = ? AND bp.activity_id = ?
    """, (blueprint_type_id, INVENTION_ACTIVITY_ID))
    product_row = cur.fetchone()
    if product_row is None:
        conn.close()
        return None
    product_type_id, product_name, product_runs, base_chance = product_row

    final_runs = product_runs + (decryptor["run_modifier"] if decryptor else 0) if product_runs is not None else None
    final_me = max(0, BASE_INVENTED_ME + (decryptor["me_modifier"] if decryptor else 0))
    final_te = max(0, BASE_INVENTED_TE + (decryptor["te_modifier"] if decryptor else 0))
    decryptor_factor = 1 + (decryptor["probability_modifier"] if decryptor else 0.0)

    cur.execute("""
        SELECT sas.skill_type_id, items.name
        FROM sde_activity_skills sas
        JOIN items ON items.type_id = sas.skill_type_id
        WHERE sas.blueprint_type_id = ? AND sas.activity_id = ?
    """, (blueprint_type_id, INVENTION_ACTIVITY_ID))
    required_skills = cur.fetchall()

    encryption_skills = [s for s in required_skills if "Encryption Methods" in (s[1] or "")]
    science_skills = [s for s in required_skills if s not in encryption_skills]

    result = {
        "product_type_id": product_type_id,
        "product_name": product_name or (f"type_id {product_type_id}" if product_type_id is not None else None),
        "product_runs": product_runs,
        "base_chance": base_chance,
        "chance": min(1.0, base_chance * decryptor_factor) if base_chance is not None else None,
        "skill_adjusted": False,
        "required_skills": [{"type_id": s[0], "name": s[1]} for s in required_skills],
        "decryptor": decryptor,
        "final_runs": final_runs,
        "final_me": final_me,
        "final_te": final_te,
    }

    if base_chance is None or len(encryption_skills) != 1 or len(science_skills) != 2:
        conn.close()
        return result

    trained_levels = {}
    all_found = True
    for skill_type_id, _ in required_skills:
        cur.execute(
            "SELECT trained_skill_level FROM character_skills WHERE character_id = ? AND skill_type_id = ?",
            (character_id, skill_type_id),
        )
        row = cur.fetchone()
        if row is None:
            all_found = False
            break
        trained_levels[skill_type_id] = row[0]
    conn.close()

    if not all_found:
        return result

    science_total = sum(trained_levels[s[0]] for s in science_skills)
    encryption_level = trained_levels[encryption_skills[0][0]]
    skill_modifier = 1 + (science_total / 30) + (encryption_level / 40)
    chance = min(1.0, base_chance * skill_modifier * decryptor_factor)

    result["chance"] = chance
    result["skill_adjusted"] = True
    result["science_skills"] = [
        {"type_id": s[0], "name": s[1], "trained_level": trained_levels[s[0]]} for s in science_skills
    ]
    result["encryption_skill"] = {
        "type_id": encryption_skills[0][0], "name": encryption_skills[0][1],
        "trained_level": trained_levels[encryption_skills[0][0]],
    }
    return result


