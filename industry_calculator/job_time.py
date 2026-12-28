"""
industry_calculator.job_time -- how long a job takes (2026-12-24).

    time = the blueprint's own time for one run  (sde_activity_times)
         x runs
         x (1 - the blueprint's TE)              manufacturing only
         x (1 - its share) for each skill that speeds the activity up

CHECKED ON 751 OF DAVE'S MANUFACTURING JOBS, 101 inventions, 78 copyings and
218 research jobs, all in NPC stations: EVE's start and end times divided by
everything above leave a round number, the same for every job of a blueprint.
2,700 seconds for a 425mm Railgun I, 13,800 for an attempt at a small Tech 2
module. The odd ones out are from before he trained a level of one of the
skills, and are out by exactly that level.

WHAT IT LEAVES OUT. A player structure's bonus and rigs, and implants: each
makes a job quicker than this says, never slower. EVE doesn't tell the app
about either.

None whenever the blueprint's time isn't here: the table came with 0.6.0 and
is filled in after the first start (sde_import.import_times). Unknown is not
quick.
"""
import db

from .constants import (
    COPYING_ACTIVITY_ID, INVENTION_ACTIVITY_ID, MANUFACTURING_ACTIVITY_ID,
    MATERIAL_EFFICIENCY_ACTIVITY_ID, TIME_EFFICIENCY_ACTIVITY_ID)
from .pricing import RESEARCH_LEVEL_WEIGHTS

# {activity: {skill_type_id: per cent off per level}}. Each one takes its share
# of what the others leave.
SPEED_SKILLS = {
    MANUFACTURING_ACTIVITY_ID: {3380: 4, 3388: 3},      # Industry, Advanced Industry
    TIME_EFFICIENCY_ACTIVITY_ID: {3403: 5, 3388: 3},    # Research, Advanced Industry
    MATERIAL_EFFICIENCY_ACTIVITY_ID: {3409: 5, 3388: 3},    # Metallurgy, Advanced Industry
    COPYING_ACTIVITY_ID: {3402: 5, 3388: 3},            # Science, Advanced Industry
    INVENTION_ACTIVITY_ID: {3388: 3},                   # Advanced Industry
}

# And 1% a level for each of these that a Tech 2 blueprint asks for. Others it
# can ask for (rigging, harvesting) do nothing for the time: that is how the
# list was told apart, on his rigs and Gas Cloud Scoops. By name, because
# that is how CCP groups them; the ids say nothing.
SCIENCE_SKILLS = (
    "Electromagnetic Physics", "Electronic Engineering", "Graviton Physics", "High Energy Physics",
    "Hydromagnetic Physics", "Laser Physics", "Mechanical Engineering", "Molecular Engineering",
    "Nanite Engineering", "Nuclear Physics", "Plasma Physics", "Quantum Physics", "Rocket Science",
    "Triglavian Quantum Engineering", "Amarr Starship Engineering", "Caldari Starship Engineering",
    "Gallente Starship Engineering", "Minmatar Starship Engineering", "Upwell Starship Engineering",
    "Advanced Small Ship Construction", "Advanced Medium Ship Construction",
    "Advanced Large Ship Construction", "Advanced Industrial Ship Construction",
    "Advanced Capital Ship Construction",
)


def skill_levels(cur, character_id):
    """{skill_type_id: level}. Asked once per page for each character."""
    return db.remembered(("skill levels", character_id), lambda: dict(cur.execute(
        "SELECT skill_type_id, trained_skill_level FROM character_skills WHERE character_id = ?",
        (character_id,)).fetchall()))


def skill_factor(cur, blueprint_type_id, activity_id, levels):
    """What is left of the time with these skills: 0.704 for Industry V and Advanced Industry IV."""
    left = 1.0
    for skill_type_id, percent in SPEED_SKILLS.get(activity_id, {}).items():
        left *= 1 - percent / 100 * levels.get(skill_type_id, 0)
    if activity_id == MANUFACTURING_ACTIVITY_ID:
        for skill_type_id, in cur.execute(f"""
                SELECT s.skill_type_id FROM sde_activity_skills s
                JOIN items i ON i.type_id = s.skill_type_id
                WHERE s.blueprint_type_id = ? AND s.activity_id = ?
                  AND i.name IN ({",".join("?" * len(SCIENCE_SKILLS))})""",
                (blueprint_type_id, activity_id, *SCIENCE_SKILLS)).fetchall():
            left *= 1 - levels.get(skill_type_id, 0) / 100
    return left


def job_seconds(cur, blueprint_type_id, activity_id, runs, character_id, time_efficiency=0):
    """
    How long a job of this many runs takes this character, or None when the
    blueprint's time isn't known. For copying, runs is every run on every
    copy: two copies of ten are twenty.
    """
    row = cur.execute("SELECT seconds FROM sde_activity_times WHERE blueprint_type_id = ? AND activity_id = ?",
                      (blueprint_type_id, activity_id)).fetchone()
    if row is None or not row[0]:
        return None
    left = skill_factor(cur, blueprint_type_id, activity_id, skill_levels(cur, character_id))
    if activity_id == MANUFACTURING_ACTIVITY_ID:
        left *= 1 - (time_efficiency or 0) / 100
    return row[0] * runs * left


def research_seconds(cur, blueprint_type_id, activity_id, from_level, to_level, character_id):
    """
    Taking a blueprint's ME or TE from one level to another, 0 to 10. The time
    EVE gives is the first level's, and the rest climb with the fee: see
    pricing.RESEARCH_LEVEL_WEIGHTS.
    """
    return job_seconds(cur, blueprint_type_id, activity_id,
                       sum(RESEARCH_LEVEL_WEIGHTS[from_level:to_level]), character_id)


def time_job(*job, how=job_seconds):
    """job_seconds or research_seconds, for a caller with no cursor of its own."""
    conn = db.get_connection()
    try:
        return how(conn.cursor(), *job)
    finally:
        conn.close()
