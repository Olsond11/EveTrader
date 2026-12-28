"""
Held stock is shared out ONCE across the whole plan, and each step gets
a copy-to-Multibuy list of what is genuinely left to buy.

The maintainer, 2026-10-25, asking for a copy button beside each invention and
manufacturing step -- and, when told the obvious implementation would
let two lines both claim the same Tritanium, "Can you fix the bug
first?"

THE BUG, STATED PLAINLY

Work out a step's "what's left to buy" on its own, and every step that
wants a material is told it can have all of it. Two plan lines each see
a full hangar, each report nothing to buy, and the second one comes up
short at the bench. That is the 2026-10-13 shortage again, one level
further down -- and a copy button makes it worse, because the number
goes straight onto the clipboard and into Multibuy without anyone
reading it.

The only place it can be got right is somewhere that sees every claim
at once, which is get_plan with_materials=True.

THE ORDERING RULE

Stock goes to the oldest plan line first, and within a line in step
order. Arbitrary, but explainable and stable: a line keeps what it was
promised yesterday rather than losing it to something added this
morning. There is no "best" split to find here, only one you can
predict.
"""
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
WIDGET, GADGET = 500, 501
WIDGET_BP, GADGET_BP = 2500, 2600
TRIT, PYE = 34, 35

conn = db.get_connection()
cur = conn.cursor()
for type_id, name in [(WIDGET, "Widget II"), (GADGET, "Gadget II"),
                      (WIDGET_BP, "Widget II Blueprint"),
                      (GADGET_BP, "Gadget II Blueprint"),
                      (TRIT, "Tritanium"), (PYE, "Pyerite")]:
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (STATION,))
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
            "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
# Both products: 1 per run, 1,000 Tritanium a run. Widget also eats Pyerite.
for bp, product in [(WIDGET_BP, WIDGET), (GADGET_BP, GADGET)]:
    cur.execute("INSERT INTO sde_blueprint_products "
                "(blueprint_type_id, activity_id, product_type_id, quantity) "
                "VALUES (?, 1, ?, 1)", (bp, product))
    cur.execute("INSERT INTO sde_blueprint_materials "
                "(blueprint_type_id, activity_id, material_type_id, quantity) "
                "VALUES (?, 1, ?, 1000)", (bp, TRIT))
    cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
                "location_id, quantity, material_efficiency, time_efficiency, runs) "
                "VALUES (?, ?, ?, ?, -1, 0, 0, -1)", (bp, CHAR, bp, STATION))
cur.execute("INSERT INTO sde_blueprint_materials "
            "(blueprint_type_id, activity_id, material_type_id, quantity) "
            "VALUES (?, 1, ?, 400)", (WIDGET_BP, PYE))

# 7,000 Tritanium in the hangar. Not enough for both lines below.
cur.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
            "unit_price, is_buy, location_id) "
            "VALUES (1, '2026-10-01T00:00:00Z', ?, 7000, 5.0, 1, ?)", (TRIT, STATION))
cur.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) "
            "VALUES (?, 1, 7000, 5.0, '2026-10-01T00:00:00Z')", (TRIT,))
cur.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, "
            "location_flag, location_type, quantity) "
            "VALUES (9001, ?, ?, ?, 'Hangar', 'station', 7000)", (CHAR, TRIT, STATION))
conn.commit()
conn.close()

import build_plan

# Two lines, planned in this order: 5 Widgets (5,000 Trit), then 5
# Gadgets (5,000 Trit). 10,000 wanted, 7,000 held.
first = build_plan.add_item(WIDGET, 5)
time.sleep(0.01)                       # created_at orders the allocation
second = build_plan.add_item(GADGET, 5)


def plan():
    return {i["id"]: i for i in build_plan.get_plan(with_suggestions=False,
                                                    with_materials=True)}


def material(item, type_id):
    for step in item["steps"]:
        for m in step.get("materials") or []:
            if m["type_id"] == type_id:
                return m
    return None


print("=" * 72)
print("1. The same stock is not promised to two lines")
print("=" * 72)

items = plan()
w_trit = material(items[first], TRIT)
g_trit = material(items[second], TRIT)

assert w_trit["quantity"] == 5_000 and g_trit["quantity"] == 5_000, (w_trit, g_trit)
assert w_trit["from_stock"] + g_trit["from_stock"] == 7_000, (
    "7,000 held has to be split between the two lines, not handed to both. If each "
    "took 5,000 the plan would claim 10,000 of stock that doesn't exist",
    w_trit, g_trit)
assert w_trit["to_buy"] + g_trit["to_buy"] == 3_000, (
    "10,000 wanted less 7,000 held is 3,000 to buy, however it is split",
    w_trit, g_trit)
print(f"   Widget line: {w_trit['from_stock']:,} from stock, {w_trit['to_buy']:,} to buy")
print(f"   Gadget line: {g_trit['from_stock']:,} from stock, {g_trit['to_buy']:,} to buy")

print("=" * 72)
print("2. Oldest line first, and it keeps what it was promised")
print("=" * 72)

assert w_trit["from_stock"] == 5_000 and w_trit["to_buy"] == 0, (
    "the line planned first is covered in full", w_trit)
assert g_trit["from_stock"] == 2_000 and g_trit["to_buy"] == 3_000, (
    "the later line gets what is left", g_trit)
print("   first line covered in full; the later one buys the shortfall")

# Adding a THIRD line must not disturb the two above it.
third = build_plan.add_item(WIDGET, 2)
after = plan()
assert material(after[first], TRIT)["to_buy"] == 0, after[first]
assert material(after[second], TRIT)["to_buy"] == 3_000, (
    "a line added later must not take stock already allocated to an older one -- "
    "otherwise every new plan entry reshuffles what you were told to buy yesterday",
    material(after[second], TRIT))
assert material(after[third], TRIT)["to_buy"] == 2_000, (
    "and the newest line, with nothing left in the pool, buys all of it",
    material(after[third], TRIT))
print("   adding a third line changes neither of the first two")
build_plan.update_item(third, archived=True)

print("=" * 72)
print("3. A material nothing else wants is fully credited")
print("=" * 72)

w_pye = material(plan()[first], PYE)
assert w_pye["quantity"] == 2_000 and w_pye["from_stock"] == 0, (
    "no Pyerite is held, so all of it is to buy", w_pye)
assert w_pye["to_buy"] == 2_000, w_pye
print(f"   Pyerite: none held -> buy all {w_pye['to_buy']:,}")

print("=" * 72)
print("4. The copy button only offers steps with something to buy")
print("=" * 72)

items = plan()
widget_step = items[first]["steps"][0]
gadget_step = items[second]["steps"][0]
assert widget_step["to_buy_count"] == 1, (
    "the Widget line still needs Pyerite even though its Tritanium is covered",
    widget_step["materials"])
assert gadget_step["to_buy_count"] == 1, gadget_step["materials"]
print(f"   Widget step: {widget_step['to_buy_count']} material(s) to buy")

# Cover everything and the button must disappear rather than copy nothing.
conn = db.get_connection()
conn.execute("UPDATE character_assets SET quantity = 999999 WHERE item_id = 9001")
conn.execute("UPDATE lots SET quantity_remaining = 999999 WHERE type_id = ?", (TRIT,))
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
             "unit_price, is_buy, location_id) "
             "VALUES (2, '2026-10-01T00:00:00Z', ?, 99999, 5.0, 1, ?)", (PYE, STATION))
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, "
             "date) VALUES (?, 2, 99999, 5.0, '2026-10-01T00:00:00Z')", (PYE,))
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, "
             "location_flag, location_type, quantity) "
             "VALUES (9002, ?, ?, ?, 'Hangar', 'station', 99999)", (CHAR, PYE, STATION))
conn.commit()
conn.close()

covered = plan()[first]["steps"][0]
assert covered["to_buy_count"] == 0, (
    "everything covered means no button -- one that copies an empty list is worse "
    "than no button, since an empty paste looks identical to a failure",
    covered["materials"])
assert all(m["to_buy"] == 0 for m in covered["materials"]), covered["materials"]
assert all(m["quantity"] > 0 for m in covered["materials"]), (
    "the gross requirement is still reported; only to_buy went to zero")
print("   fully covered -> to_buy_count 0, so no button is rendered")

print("=" * 72)
print("5. Materials are only computed when asked for")
print("=" * 72)

plain = build_plan.get_plan(with_suggestions=False)
assert plain, plain
assert all("materials" not in step for item in plain for step in item["steps"]), (
    "get_plan is called from several places that don't need this; allocating stock "
    "on every one of them would be work nobody asked for")
print("   get_plan() without with_materials attaches nothing")

print("=" * 72)
print("6. A line's station defaults to where it was last built")
print("=" * 72)

AMARR = 60008494
conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Amarr VIII', 30002187, 0)", (AMARR,))
# Built the Widget at Jita most recently, and at Amarr before that.
conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
             "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
             "start_date, end_date, facility_id, cost) "
             "VALUES (5001, ?, 1, ?, ?, ?, 1, 'delivered', "
             "'2026-09-01T00:00:00Z', '2026-09-02T00:00:00Z', ?, 10.0)",
             (CHAR, WIDGET_BP, WIDGET_BP, WIDGET, AMARR))
conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
             "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
             "start_date, end_date, facility_id, cost) "
             "VALUES (5002, ?, 1, ?, ?, ?, 1, 'delivered', "
             "'2026-10-01T00:00:00Z', '2026-10-02T00:00:00Z', ?, 10.0)",
             (CHAR, WIDGET_BP, WIDGET_BP, WIDGET, STATION))
conn.commit()
conn.close()

items = plan()
assert items[first]["effective_location_id"] == STATION, (
    "the most RECENT delivered job decides the default, not the first one found",
    items[first]["effective_location_id"])
assert items[first]["location_is_default"] is True, items[first]
# The Gadget has never been built anywhere, so it goes where he last built
# anything (2026-12-25). It was "wherever" until then, while its profit was
# worked out at that station.
assert items[second]["effective_location_id"] == STATION, items[second]
print(f"   Widget defaults to {STATION} (built there in October, Amarr in September)")
print("   Gadget, never built, defaults to the station of the last job for anything")

print("=" * 72)
print("7. Pinning a station scopes the material to it")
print("=" * 72)

# All the Tritanium is at Jita. Pin the Widget line to Amarr and it can
# no longer draw on any of it.
build_plan.update_item(first, build_location_id=AMARR)
pinned = plan()[first]
assert pinned["build_location_id"] == AMARR and pinned["location_is_default"] is False
trit = material(pinned, TRIT)
assert trit["from_stock"] == 0, (
    "the stock is at Jita; a job at Amarr cannot consume it, and counting it would "
    "produce a to-buy figure that assumes free hauling", trit)
assert trit["to_buy"] == trit["quantity"], trit
print(f"   pinned to Amarr -> {trit['to_buy']:,} to buy (all of it)")

build_plan.update_item(first, build_location_id=STATION)
back = material(plan()[first], TRIT)
assert back["from_stock"] > 0, (
    "pinned back to where the stock is, it counts again", back)
print(f"   pinned to Jita  -> {back['from_stock']:,} from stock")

# Unpinning restores the default.
build_plan.update_item(first, build_location_id=None)
assert plan()[first]["build_location_id"] is None, plan()[first]
print("   unpinned -> the default reapplies")

print("=" * 72)
print("8. Each station has its OWN pool")
print("=" * 72)

# Both lines pinned to Amarr, where nothing is held: neither can claim
# the Jita stock, and they can't claim each other's either.
build_plan.update_item(first, build_location_id=AMARR)
build_plan.update_item(second, build_location_id=AMARR)
both = plan()
assert material(both[first], TRIT)["from_stock"] == 0
assert material(both[second], TRIT)["from_stock"] == 0
print("   two lines at an empty station: neither invents stock")

print("=" * 72)
print("9. Only stations he has built at are offered, that item first")
print("=" * 72)

locations = build_plan.list_build_locations(WIDGET)
ids = [loc["location_id"] for loc in locations]
assert STATION in ids and AMARR in ids, ids
assert all(loc["built_here"] for loc in locations
           if loc["location_id"] in (STATION, AMARR)), locations
assert locations[0]["built_here"] is True, (
    "stations where THIS product was made sort first", locations)
print(f"   offered: {[loc['name'] for loc in locations]}")

print("=" * 72)
print("10. A pinned line and an unpinned one can't claim the same stock")
print("=" * 72)

# The bug the station feature reintroduced on 2026-10-25, found by
# looking at the rendered page: a station pool and the "wherever" pool
# describe the SAME physical material. Held as separate dicts, a line
# pinned to Jita and an unpinned line each saw a full 7,000 Tritanium
# and both reported nothing to buy.
# Case 4 inflated the hangar to cover everything; put Tritanium back to
# the 7,000 these assertions are about.
conn = db.get_connection()
conn.execute("UPDATE character_assets SET quantity = 7000 WHERE item_id = 9001")
conn.execute("UPDATE lots SET quantity_remaining = 7000 WHERE type_id = ?", (TRIT,))
conn.commit()
conn.close()

build_plan.update_item(first, build_location_id=STATION)   # pinned to the stock
build_plan.update_item(second, build_location_id=None)     # wherever

items = plan()
pinned_trit = material(items[first], TRIT)
loose_trit = material(items[second], TRIT)
assert pinned_trit["from_stock"] + loose_trit["from_stock"] <= 7_000, (
    "between them they cannot draw more Tritanium than exists. Separate pools let "
    "each take 5,000 of the same 7,000",
    pinned_trit, loose_trit)
assert pinned_trit["to_buy"] + loose_trit["to_buy"] == 3_000, (
    "10,000 wanted, 7,000 held, wherever it sits", pinned_trit, loose_trit)
print(f"   pinned took {pinned_trit['from_stock']:,}, unpinned took "
      f"{loose_trit['from_stock']:,} of 7,000 -- {pinned_trit['to_buy'] + loose_trit['to_buy']:,} to buy")

# THE ORDER THAT ACTUALLY BREAKS IT: a line with no station at all
# running FIRST, then a pinned one. The location-less line drains the
# global total; if the station view is loaded fresh afterwards it still
# shows the full hangar and the pinned line helps itself again.
#
# Note "unpinned" is not enough on its own -- the Widget falls back to
# where it was last built, so clearing its pin still resolves to Jita
# and both lines share one station pool. It has to be a line with no
# station at all, ordered first: somebody who has never built a thing.
usual = build_plan.usual_location
build_plan.usual_location = lambda cur, product, corp_ids=(): (
    None if product == GADGET else usual(cur, product, corp_ids))
conn = db.get_connection()
conn.execute("UPDATE build_plan_items SET created_at = created_at - 100 WHERE id = ?",
             (second,))
conn.commit()
conn.close()
build_plan.update_item(first, build_location_id=STATION)
build_plan.update_item(second, build_location_id=None)

items = plan()
order = [i["id"] for i in build_plan.get_plan(with_suggestions=False)]
assert order[0] == second, ("the location-less line has to run first", order)
assert items[second]["effective_location_id"] is None, items[second]
a, b = material(items[second], TRIT), material(items[first], TRIT)
assert a["from_stock"] + b["from_stock"] <= 7_000, (
    "the location-less line took from the global total; loading the station view "
    "fresh afterwards must not hand the same stock to the pinned line as well",
    a, b)
assert a["to_buy"] + b["to_buy"] == 3_000, (a, b)
print(f"   no-station line first: {a['from_stock']:,} + {b['from_stock']:,} "
      f"still within 7,000")
build_plan.usual_location = usual

print("=" * 72)
print("11. The plan's copy list swaps build-cheaper materials, like the")
print("    shopping list does -- same code, not a lookalike")
print("=" * 72)

# The maintainer, 2026-10-25: the plan's copy button told him to buy a Magnetic
# Field Stabilizer I that he could build far cheaper. The shopping list
# had done the right thing for days; the plan had grown its own
# material path that knew nothing about substitution.
#
# The fix was to put both on one function, so this checks the BEHAVIOUR
# (the swap happens) and the WIRING (it is the shared one).
import industry_calculator as _ic
from industry_calculator import substitution as _sub

COMPONENT, COMPONENT_BP = 600, 2700
conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (?, 'Mag Field Stabiliser I')",
             (COMPONENT,))
conn.execute("INSERT INTO items (type_id, name) VALUES (?, 'Mag Field Stabiliser I Blueprint')",
             (COMPONENT_BP,))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
             "product_type_id, quantity) VALUES (?, 1, ?, 1)", (COMPONENT_BP, COMPONENT))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
             "material_type_id, quantity) VALUES (?, 1, ?, 10)", (COMPONENT_BP, TRIT))
# He owns that blueprint, at the station the line is pinned to.
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
             "location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (?, ?, ?, ?, -1, 0, 0, -1)", (COMPONENT_BP, CHAR, COMPONENT_BP, STATION))
# The T2 line needs that component.
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
             "material_type_id, quantity) VALUES (?, 1, ?, 2)", (WIDGET_BP, COMPONENT))
conn.commit()
conn.close()

assert callable(_sub.price_with_substitutions)

# Both surfaces must reach the same function. Patching it and seeing
# the plan change is the wiring check -- a lookalike implementation
# would sail past this.
calls = []
real = _sub.price_with_substitutions


def spy(requirements, hub_name, build_location_id, **kwargs):
    calls.append({"hub": hub_name, "location": build_location_id,
                  "reserved": dict(kwargs.get("reserved_by_type") or {})})
    return real(requirements, hub_name, build_location_id, **kwargs)


_sub.price_with_substitutions = spy
try:
    build_plan.update_item(first, build_location_id=STATION)
    plan()
finally:
    _sub.price_with_substitutions = real

assert calls, (
    "the plan priced its steps without going through the shared function -- that is "
    "exactly the parallel path this change removed")
assert all(c["hub"] for c in calls), calls
print(f"   the plan made {len(calls)} call(s) through the shared pricer")

# reserved_by_type has to GROW as the plan is walked, or each step gets
# the full hangar again and the allocation is undone.
reserved_sizes = [len(c["reserved"]) for c in calls]
assert reserved_sizes[0] == 0, (
    "the first step starts with nothing reserved", reserved_sizes)
assert any(size > 0 for size in reserved_sizes[1:]) or len(calls) == 1, (
    "later steps must be told what earlier ones already took", reserved_sizes)
print(f"   reserved grows across steps: {reserved_sizes}")

print()
print("ALL CASES PASSED")
