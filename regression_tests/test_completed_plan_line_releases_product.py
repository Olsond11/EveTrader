"""
A finished plan line stops hiding its product.

The maintainer, 2026-10-26: "When a plan is completed, what should I do with the
completed plan? Save, archive, or delete?" Checking the code to answer
him turned up a disagreement between the two places that ask "is this
product already being watched?":

  * the shopping list's "add this build to my plan" button asked for an
    unarchived line WITH WORK LEFT, so a finished line never stopped him
    planning the next batch;
  * the running-low panel asked the database for `archived_at IS NULL`
    and nothing else, so a finished line he hadn't archived hid that
    product from his restock suggestions FOREVER. Finish a batch of
    something, forget to press Archive, and the app never mentions the
    item again -- the one restock it is most sure to need.

Both now read build_plan.open_plan_products, so they cannot disagree.
Archiving still clears the line off the page; forgetting to no longer
costs him a suggestion.

THE FIXTURE IS TWO IDENTICAL PRODUCTS. Same sales, same profit, same
empty hangar, same blueprint -- so the ONLY thing that can separate them
is the state of their plan line. Anything else and a passing test
wouldn't mean what it says.
"""
import datetime
import tempfile
import time

import test_support
test_support.install_stubs()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

STATION, CHAR = 60003760, 1001
FINISHED, OPEN = 700, 701        # products; their plan lines differ, nothing else
NAMES = {FINISHED: "Finished Batch Module", OPEN: "Still Building Module"}


def days_ago(n):
    return (datetime.datetime.now(datetime.timezone.utc)
            - datetime.timedelta(days=n)).strftime("%Y-%m-%dT%H:%M:%SZ")


conn = db.get_connection()
cur = conn.cursor()
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (STATION,))
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
            "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))

tx = 1
for type_id, name in NAMES.items():
    bp = type_id + 1000
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (bp, name + " Blueprint"))
    cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
                "product_type_id, quantity) VALUES (?, 1, ?, 1)", (bp, type_id))
    cur.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
                "material_type_id, quantity) VALUES (?, 1, 34, 100)", (bp,))
    cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
                "location_id, quantity, material_efficiency, time_efficiency, runs) "
                "VALUES (?, ?, ?, ?, -1, 0, 0, -1)", (bp, CHAR, bp, STATION))
    # An old delivered job, so both count as things he builds.
    cur.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
                "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
                "start_date, end_date, facility_id, cost) "
                "VALUES (?, ?, 1, ?, ?, ?, 10, 'delivered', ?, ?, ?, 100.0)",
                (type_id, CHAR, bp, bp, type_id, days_ago(60), days_ago(59), STATION))
    # Identical sales and identical earnings.
    for day in range(1, 21):
        when = days_ago(day)
        cur.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
                    "unit_price, is_buy, location_id) VALUES (?, ?, ?, 2, 1000.0, 0, ?)",
                    (tx, when, type_id, STATION))
        cur.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
                    "unit_price, is_buy, location_id) VALUES (?, ?, ?, 2, 500.0, 1, ?)",
                    (tx + 1, when, type_id, STATION))
        cur.execute("INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, "
                    "quantity, gross_profit, fees_total, net_profit, closed_date) "
                    "VALUES (?, ?, ?, 2, 5000.0, 0.0, 5000.0, ?)",
                    (type_id, tx + 1, tx, when))
        tx += 2

# Two plan lines, ten days old. One has been built out since; the other
# hasn't been started.
line_created = time.time() - 10 * 86400
for type_id in (FINISHED, OPEN):
    cur.execute("INSERT INTO build_plan_items (product_type_id, target_quantity, "
                "created_at) VALUES (?, 25, ?)", (type_id, line_created))
# The jobs that finished the first line -- delivered AFTER the line was
# added, which is how `done` is counted. Nothing is "marked" complete:
# the line completes itself when the work lands.
cur.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
            "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
            "start_date, end_date, facility_id, cost) "
            "VALUES (77001, ?, 1, ?, ?, ?, 25, 'delivered', ?, ?, ?, 100.0)",
            (CHAR, FINISHED + 1000, FINISHED + 1000, FINISHED,
             days_ago(6), days_ago(5), STATION))
conn.commit()
conn.close()

import build_plan

print("=" * 72)
print("1. One line is finished, the other isn't -- and nothing else differs")
print("=" * 72)

plan = {item["product_type_id"]: item for item in build_plan.get_plan()}
assert plan[FINISHED]["remaining"] == 0 and plan[FINISHED]["complete"], plan[FINISHED]
assert plan[OPEN]["remaining"] == 25, plan[OPEN]
assert plan[FINISHED]["archived_at"] is None, (
    "the whole point is a line he FORGOT to archive", plan[FINISHED])
print(f"   {NAMES[FINISHED]}: {plan[FINISHED]['done']} of 25 done, not archived")
print(f"   {NAMES[OPEN]}: {plan[OPEN]['done']} of 25 done, 25 still to start")

print("=" * 72)
print("2. The finished line's product is a restock candidate again")
print("=" * 72)

scope = build_plan.restock_scope(limit=10, window_days=90)
names = [s["name"] for s in scope["suggestions"]]
assert NAMES[FINISHED] in names, (
    "a line with nothing left to start is watching nothing, so the panel has to "
    "be free to suggest its product again. Before this, forgetting to press "
    "Archive hid the item from the running-low list permanently -- and it is the "
    "item he JUST sold out of, so it is the one restock he is most sure to need",
    names, scope["held_out"])
assert NAMES[OPEN] not in names, (
    "the open line is still being watched on the plan above, so suggesting it "
    "here would be telling him to start something he is already tracking", names)
assert NAMES[OPEN] not in [h["name"] for h in scope["held_out"]], (
    "and it shouldn't be reported as 'held back' either -- it never entered the "
    "pool, which is a different thing from being considered and rejected",
    scope["held_out"])
assert scope["funnel"]["unplanned"] == 1, (
    "exactly one of the two products is free of an open line", scope["funnel"])
print(f"   suggested: {names}")
print(f"   {NAMES[OPEN]} stays out, because its line still has work left")

print("=" * 72)
print("3. Archiving the finished line changes nothing")
print("=" * 72)

# It is the same answer either way -- which is the point. Archiving is
# for clearing the page, not for unblocking a suggestion.
build_plan.update_item(plan[FINISHED]["id"], archived=True)
after = build_plan.restock_scope(limit=10, window_days=90)
assert [s["name"] for s in after["suggestions"]] == names, (
    "archiving a line that was already finished must not change what the panel "
    "says -- if it does, one of the two rules is still reading the flag",
    [s["name"] for s in after["suggestions"]], names)
assert after["funnel"] == scope["funnel"], (after["funnel"], scope["funnel"])
build_plan.update_item(plan[FINISHED]["id"], archived=False)
print("   same suggestions, archived or not")

print("=" * 72)
print("4. The add button and the panel share one rule")
print("=" * 72)

# add_from_build already ignored finished lines. The bug was that the
# panel didn't -- so assert they AGREE, which is the thing that was
# actually broken, rather than asserting each one separately and letting
# them drift apart again.
watched = build_plan.open_plan_products()
assert set(watched) == {OPEN}, (
    "one definition of 'already being watched', and it is the open line", watched)

result = build_plan.add_from_build([
    {"product_type_id": FINISHED, "quantity": 30, "name": NAMES[FINISHED]},
    {"product_type_id": OPEN, "quantity": 30, "name": NAMES[OPEN]},
])
added = [p["name"] for p in result["added"]]
blocked = [p["name"] for p in result["already_planned"]]
assert added == [NAMES[FINISHED]], (added, blocked)
assert blocked == [NAMES[OPEN]], (added, blocked)
print(f"   add button: added {added}, blocked {blocked}")

# ...and that is exactly the split the panel made, one call earlier.
assert set(added) == set(names), (
    "the two callers have to come to the same answer about the same products. "
    "They disagreed for a week and the disagreement is the bug", added, names)
print("   both callers split the two products the same way")

print()
print("ALL CASES PASSED")
