"""
The Build Plan: what the maintainer intends to build, and who should build it.

The maintainer, 2026-10-15: "What would be a good way to keep track of what I
intend to build? I would [like] a shopping list of what I am going to
build, but I usually have to build it in batches and lose track of what
I need to make. Also it might be useful to know which character is best
suited to manufacture, research, copy, and invent for each task.
Character with invention skills invents and manufactures those, other
characters can create tech 1 stuff until they learn more."

THE THINGS THAT CAN QUIETLY BE WRONG:

  1. PROGRESS IS DERIVED, NOT STORED. It comes from his real delivered
     jobs, so it can't drift when he delivers one in-game. Two ways to
     get that wrong: counting RUNS instead of units (one run of an ammo
     blueprint is 100 charges, so a 5,000-round plan would look finished
     after 50), and counting his whole manufacturing history instead of
     jobs since the line was added (which would mark every new plan
     complete the moment he made it).

  2. CORP JOBS COUNT. Most of his blueprints are corp-owned. A plan that
     only read character_industry_jobs would show zero progress on
     exactly the builds he does most.

  3. A TECH 2 ITEM IS NOT ONE JOB. It's copy, then invent, then
     manufacture, and the first two are the ones he loses track of.
     Invention has to be planned in expected ATTEMPTS at his real
     success chance -- one attempt per copy is how a run stalls halfway.

  4. THE RIGHT CHARACTER. A hard skill gate from the blueprint's own
     requirements, then a free slot, then doing it well. A character who
     can't run the job must never be suggested, and must still be listed
     with what they're missing.
"""
import sys
import tempfile
import time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import build_plan

AUFAY = 60011929
MAIN, ALT, NOVICE = 1001, 1002, 1003
CORP = 98000001

T1_BP, T1_ITEM = 100, 300            # plain Tech 1: one manufacturing job
AMMO_BP, AMMO_ITEM = 110, 310        # 100 units per run -- the runs-vs-units trap
T2_BP, T2_ITEM = 120, 320            # invented from T1_BP
CORP_BP, CORP_ITEM = 130, 330        # built from a corp blueprint

INDUSTRY, ADVANCED_INDUSTRY, SCIENCE = 3380, 3388, 3402
MASS_PRODUCTION, LAB_OPERATION = 3387, 3406
T2_ONLY_SKILL = 11444                # something only MAIN has

conn = db.get_connection()
cur = conn.cursor()
for type_id, name in [(T1_BP, "Widget Blueprint"), (T1_ITEM, "Widget"),
                      (AMMO_BP, "Charge Blueprint"), (AMMO_ITEM, "Charge"),
                      (T2_BP, "Widget II Blueprint"), (T2_ITEM, "Widget II"),
                      (CORP_BP, "Corp Thing Blueprint"), (CORP_ITEM, "Corp Thing"),
                      (INDUSTRY, "Industry"), (ADVANCED_INDUSTRY, "Advanced Industry"),
                      (SCIENCE, "Science"), (MASS_PRODUCTION, "Mass Production"),
                      (LAB_OPERATION, "Laboratory Operation"),
                      (T2_ONLY_SKILL, "Gallente Encryption Methods")]:
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Aufay V - Moon 1', 30000001, 0)", (AUFAY,))
for character_id, name, primary in [(MAIN, "Pilot Alpha", 1), (ALT, "Pilot Beta", 0), (NOVICE, "Pilot Delta", 0)]:
    cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at, "
                "corporation_id) VALUES (?, ?, ?, 1, ?, ?)",
                (character_id, name, primary, time.time(), CORP))
cur.execute("INSERT INTO corporations (corporation_id, name, fetched_at) "
            "VALUES (?, 'Main Corp', ?)", (CORP, time.time()))

# MAIN can do everything and is quick. ALT can manufacture but not invent.
# NOVICE can't even manufacture -- "other characters can create tech 1
# stuff until they learn more" is the case being modelled.
SKILLS = {
    MAIN:   {INDUSTRY: 5, ADVANCED_INDUSTRY: 4, SCIENCE: 5, MASS_PRODUCTION: 4,
             LAB_OPERATION: 4, T2_ONLY_SKILL: 4},
    ALT:    {INDUSTRY: 2, ADVANCED_INDUSTRY: 1, SCIENCE: 3, MASS_PRODUCTION: 1,
             LAB_OPERATION: 1},
    NOVICE: {SCIENCE: 1},
}
for character_id, levels in SKILLS.items():
    for skill_type_id, level in levels.items():
        cur.execute("INSERT INTO character_skills (character_id, skill_type_id, "
                    "trained_skill_level, skillpoints_in_skill, active_skill_level) "
                    "VALUES (?, ?, ?, 0, ?)", (character_id, skill_type_id, level, level))

# Recipes. The ammo blueprint makes 100 per run; everything else makes 1.
for blueprint_type_id, product_type_id, per_run in [
        (T1_BP, T1_ITEM, 1), (AMMO_BP, AMMO_ITEM, 100),
        (T2_BP, T2_ITEM, 1), (CORP_BP, CORP_ITEM, 1)]:
    cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
                "product_type_id, quantity, probability) VALUES (?, 1, ?, ?, NULL)",
                (blueprint_type_id, product_type_id, per_run))
# T2_BP is INVENTED from T1_BP at a 30% base chance -- this is what makes
# the Widget II line three jobs instead of one.
cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
            "product_type_id, quantity, probability) VALUES (?, 8, ?, 1, 0.3)", (T1_BP, T2_BP))

# Manufacturing needs Industry 1; inventing needs the encryption skill
# only MAIN has.
for blueprint_type_id in (T1_BP, AMMO_BP, T2_BP, CORP_BP):
    cur.execute("INSERT INTO sde_activity_skills (blueprint_type_id, activity_id, "
                "skill_type_id, level) VALUES (?, 1, ?, 1)", (blueprint_type_id, INDUSTRY))
cur.execute("INSERT INTO sde_activity_skills (blueprint_type_id, activity_id, skill_type_id, "
            "level) VALUES (?, 8, ?, 3)", (T1_BP, T2_ONLY_SKILL))
cur.execute("INSERT INTO sde_activity_skills (blueprint_type_id, activity_id, skill_type_id, "
            "level) VALUES (?, 5, ?, 1)", (T1_BP, SCIENCE))

cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, "
            "quantity, material_efficiency, time_efficiency, runs) VALUES (9001, ?, ?, ?, -1, 0, 0, -1)",
            (MAIN, T1_BP, AUFAY))
cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, "
            "quantity, material_efficiency, time_efficiency, runs) VALUES (9002, ?, ?, ?, -1, 0, 0, -1)",
            (MAIN, AMMO_BP, AUFAY))

# A retired SDE leftover and a blueprint he does NOT own, both with real
# manufacturing recipes -- the two kinds of thing that filled the item
# dropdown with things he can't build.
cur.execute("INSERT INTO items (type_id, name) VALUES (777, 'OLD Retired Thing Blueprint')")
cur.execute("INSERT INTO items (type_id, name) VALUES (778, 'OLD Retired Thing')")
cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, "
            "quantity, probability) VALUES (777, 1, 778, 1, NULL)")
cur.execute("INSERT INTO items (type_id, name) VALUES (888, 'Zzz Unowned Blueprint')")
cur.execute("INSERT INTO items (type_id, name) VALUES (889, 'Zzz Unowned Thing')")
cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, "
            "quantity, probability) VALUES (888, 1, 889, 1, NULL)")

# Bulk filler so the no-truncation check below is a real check. The maintainer's
# own database has 4,452 manufacturable products and the first version
# of the query capped it at 4,000 ordered by name -- a five-item fixture
# would never have noticed. These sort BEFORE "Zzz Unowned Thing" on
# purpose, so a cap would drop that one and the assertion would see it.
FILLER = 4100
for index in range(FILLER):
    blueprint_type_id = 500000 + index * 2
    product_type_id = blueprint_type_id + 1
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)",
                (blueprint_type_id, f"Filler {index:05d} Blueprint"))
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)",
                (product_type_id, f"Filler {index:05d}"))
    cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
                "product_type_id, quantity, probability) VALUES (?, 1, ?, 1, NULL)",
                (blueprint_type_id, product_type_id))
conn.commit()
conn.close()

print("=" * 72)
print("1. Progress counts UNITS from delivered jobs, not runs, and not history")
print("=" * 72)

ammo_item = build_plan.add_item(AMMO_ITEM, 5000, note="the runs-vs-units trap")
plan = {i["product_type_id"]: i for i in build_plan.get_plan()}
assert plan[AMMO_ITEM]["done"] == 0, "a brand-new line starts at zero"

conn = db.get_connection()
cur = conn.cursor()
# Two delivered jobs of 5 runs each = 10 runs = 1,000 charges.
for job_id, runs in [(1, 5), (2, 5)]:
    cur.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
                "blueprint_type_id, product_type_id, runs, status, start_date, end_date) "
                "VALUES (?, ?, 1, ?, ?, ?, 'delivered', '2030-01-01T00:00:00Z', "
                "'2030-01-02T00:00:00Z')", (job_id, MAIN, AMMO_BP, AMMO_ITEM, runs))
# ... and one delivered LONG ago, before the plan line existed.
cur.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
            "blueprint_type_id, product_type_id, runs, status, start_date, end_date) "
            "VALUES (3, ?, 1, ?, ?, 40, 'delivered', '2001-01-01T00:00:00Z', "
            "'2001-01-02T00:00:00Z')", (MAIN, AMMO_BP, AMMO_ITEM))
# ... and one still running.
cur.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
            "blueprint_type_id, product_type_id, runs, status, start_date, end_date) "
            "VALUES (4, ?, 1, ?, ?, 3, 'active', '2030-01-03T00:00:00Z', "
            "'2030-01-04T00:00:00Z')", (MAIN, AMMO_BP, AMMO_ITEM))
conn.commit()
conn.close()

plan = {i["product_type_id"]: i for i in build_plan.get_plan()}
ammo = plan[AMMO_ITEM]
assert ammo["done"] == 1000, (
    f"done is {ammo['done']}, expected 1,000. Two delivered jobs of 5 runs each at 100 charges per "
    f"run is 1,000 charges, not 10 -- counting RUNS would call a 5,000-round plan finished after 50."
)
assert ammo["in_flight"] == 300, (
    f"in flight is {ammo['in_flight']}, expected 300. A running job's materials are already spent, so "
    f"it has to count against what's left to start -- but it isn't in the hangar, so it isn't 'done'."
)
assert ammo["remaining"] == 3700, ammo["remaining"]
print(f"   1,000 done, 300 in flight, 3,700 left -- and the 4,000 charges built in 2001 are ignored")

# The old job is exactly what quantity_offset is for.
build_plan.update_item(ammo_item, quantity_offset=4000)
plan = {i["product_type_id"]: i for i in build_plan.get_plan()}
assert plan[AMMO_ITEM]["done"] == 5000 and plan[AMMO_ITEM]["remaining"] == 0
print("   'already have 4,000' closes the line out")

print("=" * 72)
print("2. Corp jobs count toward the plan")
print("=" * 72)

corp_item = build_plan.add_item(CORP_ITEM, 10)
conn = db.get_connection()
cur = conn.cursor()
cur.execute("INSERT INTO corporation_blueprints (item_id, corporation_id, type_id, location_id, "
            "quantity, material_efficiency, time_efficiency, runs) "
            "VALUES (9500, ?, ?, ?, -1, 0, 0, -1)", (CORP, CORP_BP, AUFAY))
cur.execute("INSERT INTO corporation_industry_jobs (job_id, corporation_id, installer_id, "
            "activity_id, blueprint_type_id, product_type_id, runs, status, start_date, end_date) "
            "VALUES (500, ?, ?, 1, ?, ?, 4, 'delivered', '2030-01-01T00:00:00Z', "
            "'2030-01-02T00:00:00Z')", (CORP, MAIN, CORP_BP, CORP_ITEM))
conn.commit()
conn.close()

plan = {i["product_type_id"]: i for i in build_plan.get_plan()}
assert plan[CORP_ITEM]["done"] == 4, (
    f"a corp job produced 4 and the plan counted {plan[CORP_ITEM]['done']}. Most of the maintainer's blueprints "
    f"are corp-owned -- reading only character_industry_jobs would show no progress on the builds he "
    f"does most."
)
print("   4 of 10 done, from a job run off a corp blueprint")

print("=" * 72)
print("3. A Tech 2 line expands into copy -> invent -> manufacture")
print("=" * 72)

build_plan.add_item(T2_ITEM, 10)
plan = {i["product_type_id"]: i for i in build_plan.get_plan()}
steps = plan[T2_ITEM]["steps"]
activities = [s["activity_id"] for s in steps]
assert activities == [build_plan.COPYING, build_plan.INVENTION, build_plan.MANUFACTURING], (
    f"a Tech 2 item came back as {activities}. It is three jobs, and the two before manufacturing are "
    f"the ones the maintainer said he loses track of."
)
invention = steps[1]
assert invention["runs"] > 10, (
    f"planned {invention['runs']} invention attempts for 10 copies at a {invention['chance']:.0%} "
    f"chance. One attempt per copy is how a production run stalls halfway through."
)
print(f"   copy x{steps[0]['runs']}, invent ~{invention['runs']} attempts at "
      f"{invention['chance']:.0%}, manufacture {steps[2]['runs']} runs")

t1_steps = build_plan.get_plan()
t1 = {i["product_type_id"]: i for i in t1_steps}
build_plan.add_item(T1_ITEM, 5)
plan = {i["product_type_id"]: i for i in build_plan.get_plan()}
assert [s["activity_id"] for s in plan[T1_ITEM]["steps"]] == [build_plan.MANUFACTURING], (
    "a plain Tech 1 item must stay a single manufacturing step -- it owns a BPO and invents from nothing"
)
print("   a Tech 1 item stays one job")

print("=" * 72)
print("4. The suggested character can actually run the job")
print("=" * 72)

plan = {i["product_type_id"]: i for i in build_plan.get_plan()}
manufacture = plan[T1_ITEM]["steps"][0]
names = [c["name"] for c in manufacture["candidates"]]
assert manufacture["suggested"]["name"] == "Pilot Alpha", (
    f"suggested {manufacture['suggested']['name']} for manufacturing; Pilot Alpha has Industry 5 to "
    f"Pilot Beta's 2 and more free slots. Got the ranking {names}."
)
novice = next(c for c in manufacture["candidates"] if c["name"] == "Pilot Delta")
assert not novice["can_do"] and novice["missing"], (
    "Pilot Delta has no Industry at all and must be marked as unable, with what she's missing -- "
    "'other characters can create tech 1 stuff until they learn more' is the whole point"
)
assert names[-1] == "Pilot Delta", f"a character who can't run the job must rank last, got {names}"
print(f"   manufacture -> Pilot Alpha; ranking {names}; Pilot Delta is missing "
      f"{novice['missing'][0]['name']} {novice['missing'][0]['required']}")

invent = plan[T2_ITEM]["steps"][1]
assert invent["suggested"]["name"] == "Pilot Alpha", invent["suggested"]
unable = [c["name"] for c in invent["candidates"] if not c["can_do"]]
assert "Pilot Beta" in unable and "Pilot Delta" in unable, (
    f"only Pilot Alpha has the encryption skill, so the other two must be marked unable for invention. "
    f"Unable: {unable}"
)
print(f"   invent -> Pilot Alpha; {', '.join(unable)} can't invent this yet")

# A character with no free slot is ranked below one who has one, but is
# never hidden -- a slot frees up in an hour.
conn = db.get_connection()
cur = conn.cursor()
for job_id in range(600, 600 + 10):
    cur.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
                "blueprint_type_id, product_type_id, runs, status, start_date, end_date) "
                "VALUES (?, ?, 1, ?, ?, 1, 'active', '2030-01-01T00:00:00Z', "
                "'2030-01-09T00:00:00Z')", (job_id, MAIN, T1_BP, T1_ITEM))
conn.commit()
conn.close()
candidates = build_plan.suggest_characters(T1_BP, build_plan.MANUFACTURING)
busy = next(c for c in candidates if c["name"] == "Pilot Alpha")
assert busy["free_slots"] == 0, busy
assert [c["name"] for c in candidates][0] == "Pilot Beta", (
    f"with every one of Pilot Alpha's slots full, the suggestion should move to Pilot Beta. Got "
    f"{[c['name'] for c in candidates]}"
)
assert any(c["name"] == "Pilot Alpha" for c in candidates), "a busy character must still be listed"
print("   with Pilot Alpha's slots full the suggestion moves to Pilot Beta, and Pilot Alpha is still listed")

print("=" * 72)
print("5. The item dropdown offers what he can build, and never truncates")
print("=" * 72)

# app first: app_routes modules import `app`, so pulling a route module
# in on its own leaves a half-initialised circular import.
import app as flaskapp
import app_routes.build_plan_routes as build_plan_routes

buildable, everything, everything_count = build_plan_routes._buildable_products(
    include_everything=True)
buildable_names = {p["name"] for p in buildable}
all_names = {p["name"] for p in everything}

assert "Widget" in buildable_names, "he owns the Widget BPO -- it has to be offered"
assert "Widget II" in buildable_names, (
    "he owns the T1 original that invents into Widget II, so it's reachable and belongs in the "
    "default list -- inventing is most of what he does"
)
widget_ii_reach = {p["reach"] for p in buildable if p["name"] == "Widget II"}
assert widget_ii_reach == {"can invent"}, (
    f"Widget II should be labelled 'can invent' (he owns the T1 original, not a T2 blueprint); "
    f"got {widget_ii_reach or 'nothing'} out of {len(buildable)} buildable entries"
)
assert "Zzz Unowned Thing" not in buildable_names, (
    "he owns no blueprint for this and can't invent it, so it is not something he can build. "
    "the maintainer, 2026-10-16: 'It appears to have a lot of items that are not buildable.'"
)
assert "Zzz Unowned Thing" in all_names, (
    "...but it must still be offered under 'show everything' -- a plan is a statement of intent, "
    "and he may mean to buy that blueprint"
)
print(f"   {len(buildable)} buildable of {everything_count} with a recipe; "
      f"Widget II is offered as 'can invent'")

assert not any(name.startswith("OLD ") for name in all_names), (
    "a retired 'OLD ...' item reached the list. CCP renames removed items with that prefix rather "
    "than deleting the recipe, and nobody can build them."
)
print("   retired 'OLD ...' entries are excluded from both lists")

# The first version of this query was LIMIT 4000 ORDER BY name, which
# silently cut 452 items off the end of the alphabet on the maintainer's real
# data -- Vexor, Vexor Navy Issue, Tristan and Tormentor among them, all
# things he has actually built. A dropdown that can't offer what you
# build is worse than a long dropdown.
conn = db.get_connection()
recipe_count = conn.execute("""
    SELECT COUNT(DISTINCT sbp.product_type_id) FROM sde_blueprint_products sbp
    JOIN items i ON i.type_id = sbp.product_type_id
    WHERE sbp.activity_id = 1 AND i.name NOT LIKE 'OLD %'
""").fetchone()[0]
conn.close()
assert len(everything) == recipe_count == everything_count, (
    f"the list offers {len(everything)} items but {recipe_count} have a manufacturing recipe. Any "
    f"gap is a silent truncation, and the last thing alphabetically is the first thing lost."
)
assert recipe_count > 4000, (
    f"only {recipe_count} products in the fixture -- the filler rows are missing, so this check "
    f"could not catch the LIMIT 4000 that caused the bug"
)
print(f"   every one of the {recipe_count} manufacturable products is offered -- no cap")

# ...and the page he opens every day must not ship the long list.
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()
default_page = client.get("/plan").get_data(as_text=True)
full_page = client.get("/plan?all=1").get_data(as_text=True)
assert "Zzz Unowned Thing" not in default_page, (
    "the default page shipped the full list. On the maintainer's data that is 4,358 options and over half a "
    "megabyte of HTML on a page he opens constantly."
)
assert "Zzz Unowned Thing" in full_page, "?all=1 has to actually render the long list"
assert len(full_page) > len(default_page), (len(default_page), len(full_page))
print(f"   default page {len(default_page):,} bytes; the full list loads only on request")

print()
print("ALL CASES PASSED")

