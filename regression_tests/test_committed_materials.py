"""
"Material my other unfinished builds have already claimed" -- step 1,
the read-only column.

The maintainer, 2026-10-25: "When using the shopping list, it doesn't take into
account the other times I have used it and haven't finished building
everything. I end up being short on items a lot."

A shopping list prices one build as if the hangar were entirely free, so
material bought for a build he hasn't started yet gets credited AGAIN by
the next list. Both lists are individually right; together they are
short by whatever they double-counted.

This step only MEASURES the overlap. The thing it must not do is change
any quantity or cost the list already produced -- he asked to watch the
number agree with reality before it starts moving his shopping.

The subtle one, and the reason this isn't just "sum the plan":

    EVE consumes a job's materials when the job is INSTALLED, not when
    it is delivered.

So the moment a job starts, its materials are gone from the hangar and
the holdings figure has already dropped. Counting an in-flight job as a
commitment would subtract the same material twice and invent a shortage.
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

JITA = 60003760
CHAR = 1001
WIDGET, GADGET = 500, 501
TRIT, PYE = 34, 35
WIDGET_BP, GADGET_BP = 2500, 2600

conn = db.get_connection()
cur = conn.cursor()
for type_id, name in [(WIDGET, "Widget II"), (GADGET, "Gadget II"),
                      (TRIT, "Tritanium"), (PYE, "Pyerite"),
                      (WIDGET_BP, "Widget II Blueprint"),
                      (GADGET_BP, "Gadget II Blueprint")]:
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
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
cur.execute("INSERT INTO sde_blueprint_materials "
            "(blueprint_type_id, activity_id, material_type_id, quantity) "
            "VALUES (?, 1, ?, 400)", (WIDGET_BP, PYE))
for item_id, bp in [(9001, WIDGET_BP), (9002, GADGET_BP)]:
    cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
                "location_id, quantity, material_efficiency, time_efficiency, runs) "
                "VALUES (?, ?, ?, ?, -1, 0, 0, -1)", (item_id, CHAR, bp, JITA))
conn.commit()
conn.close()

import build_plan

print("=" * 72)
print("1. Open plan lines pool their material need")
print("=" * 72)

build_plan.add_item(WIDGET, 10)
build_plan.add_item(GADGET, 5)

committed = build_plan.committed_materials()
assert committed[TRIT]["quantity"] == 15_000, (
    "10 Widgets and 5 Gadgets at 1,000 Tritanium a run is 15,000 -- pooled into ONE "
    "number, not one claim per line", committed)
assert committed[PYE]["quantity"] == 4_000, committed
print(f"   10 Widgets + 5 Gadgets -> {committed[TRIT]['quantity']:,} Tritanium, "
      f"{committed[PYE]['quantity']:,} Pyerite")

print("=" * 72)
print("2. A job already running is NOT a commitment")
print("=" * 72)

# Four of the ten Widgets are in a running job. EVE took those materials
# at install, so the hangar figure has already dropped -- counting them
# again would subtract the same 4,000 Tritanium twice.
conn = db.get_connection()
conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
             "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
             "start_date, end_date, facility_id, cost) "
             "VALUES (91001, ?, 1, ?, 9001, ?, 4, 'active', "
             "'2026-10-24T00:00:00Z', '2026-10-28T00:00:00Z', ?, 500.0)",
             (CHAR, WIDGET_BP, WIDGET, JITA))
conn.commit()
conn.close()

committed_after = build_plan.committed_materials()
assert committed_after[TRIT]["quantity"] == 11_000, (
    "4 of the 10 Widgets are in flight, so only 6 remain to start: 6,000 + 5,000 = "
    "11,000. Counting in-flight jobs would double-subtract material EVE already took "
    "out of the hangar at job install", committed_after)
print(f"   4 Widgets now in flight -> {committed_after[TRIT]['quantity']:,} Tritanium "
      f"still committed (was 15,000)")

print("=" * 72)
print("3. Archived and finished lines drop out")
print("=" * 72)

plan = build_plan.get_plan()
gadget_line = next(i for i in plan if i["product_type_id"] == GADGET)
build_plan.update_item(gadget_line["id"], archived=True)
committed_archived = build_plan.committed_materials()
assert committed_archived[TRIT]["quantity"] == 6_000, (
    "archiving a line is exactly how he says he's no longer doing it", committed_archived)
print(f"   Gadget line archived -> {committed_archived[TRIT]['quantity']:,} Tritanium")

# ...and a line whose target is met contributes nothing.
widget_line = next(i for i in plan if i["product_type_id"] == WIDGET)
build_plan.update_item(widget_line["id"], quantity_offset=10)
assert not build_plan.committed_materials(), (
    "every line either archived or complete means nothing is committed",
    build_plan.committed_materials())
build_plan.update_item(widget_line["id"], quantity_offset=0)
print("   a completed line contributes nothing")

print("=" * 72)
print("4. The list excludes the plan line for what it is pricing")
print("=" * 72)

excluded = build_plan.committed_materials(exclude_product_type_ids={WIDGET})
assert TRIT not in excluded or excluded[TRIT]["quantity"] == 0, (
    "a shopping list for Widgets must not be told that its own Widget plan line has "
    "already claimed the minerals it is about to tell him to buy", excluded)
print("   pricing Widgets ignores the Widget plan line")

print("=" * 72)
print("5. The column is read-only: no quantity or cost moves")
print("=" * 72)

import industry_calculator as _ic

PRICES = {TRIT: 5.0, PYE: 11.0}
HELD = {TRIT: 4_000}


def fake_price_materials(requirements, hub_name, hub_caches=None, character_id=None,
                         location_id=None, owned_breakdown=None, include_corp=None,
                         build_location_stock_only=None, reserved_by_type=None):
    line_items, total = [], 0.0
    reserved_by_type = reserved_by_type or {}
    for r in requirements:
        type_id, quantity = r["type_id"], r["quantity"]
        # Mirrors the real function: reserved stock is treated as if it
        # weren't in the hangar at all.
        available = max(0, HELD.get(type_id, 0) - reserved_by_type.get(type_id, 0))
        from_stock = min(available, quantity)
        from_market = quantity - from_stock
        unit = PRICES.get(type_id, 1.0)
        line_cost = from_market * unit + from_stock * 2.0
        total += line_cost
        line_items.append({
            "type_id": type_id, "name": r.get("name") or str(type_id),
            "quantity": quantity, "qty_from_cost_basis": from_stock,
            "cost_basis_unit_cost": 2.0 if from_stock else None,
            "qty_from_untracked_assets": 0, "untracked_unit_cost": None,
            "untracked_price_unavailable": False,
            "qty_from_market": from_market, "market_unit_cost": unit,
            "market_price_tiers": [], "market_depth_short": 0,
            "line_cost": line_cost, "market_unavailable": False,
        })
    return line_items, total


# Keep the real one: cases 1-9 use the fake so the arithmetic is
# readable, but a fake that reimplements reservations can't prove the
# REAL price_materials honours them -- case 10 calls this directly.
_REAL_PRICE_MATERIALS = _ic.price_materials
_ic.price_materials = fake_price_materials
_ic.price_materials_cheapest_hub = lambda *a, **kw: None
_ic.price_materials_at_hubs = lambda *a, **kw: None
_ic.estimate_install_cost = lambda *a, **kw: {"total": 0.0, "eiv": 0.0,
                                              "system_id": 30000142,
                                              "activity_name": "manufacturing",
                                              "cost_index": 0.0,
                                              "facility_tax_rate": 0.0,
                                              "scc_surcharge_rate": 0.0}

# Price 2 Gadgets. The Gadget line is archived, but the Widget line is
# open and wants Tritanium -- the same Tritanium this list is about to
# credit as "already owned".
build_plan.update_item(gadget_line["id"], archived=False)
build_plan.update_item(gadget_line["id"], target_quantity=5)

sl = _ic.get_shopping_list([9002], "Jita", runs_by_item_id={9002: 2}, character_id=CHAR)
trit_line = next(li for li in sl["line_items"] if li["type_id"] == TRIT)

assert trit_line["quantity"] == 2_000, trit_line
assert trit_line["qty_from_cost_basis"] == 2_000, (
    "the list still credits the stock exactly as it did before -- this step changes "
    "NOTHING about what it says to buy", trit_line)
assert trit_line["qty_from_market"] == 0, trit_line
expected_cost = 2_000 * 2.0
assert abs(trit_line["line_cost"] - expected_cost) < 1e-6, (
    "the cost must be untouched too", trit_line["line_cost"], expected_cost)
print(f"   quantities and cost unchanged: {trit_line['quantity']:,} needed, "
      f"{trit_line['qty_from_cost_basis']:,} from stock, {trit_line['line_cost']:,.2f}")

assert trit_line["committed_elsewhere"] == 6_000, (
    "the open Widget line still wants 6,000 Tritanium", trit_line)
assert trit_line["contested_quantity"] == 2_000, (
    "all 2,000 this list counts as owned is stock the Widget plan is also counting "
    "on -- that overlap is the shortage he keeps hitting", trit_line)
assert trit_line["free_after_commitments"] == 0, trit_line
assert sl["committed_known"] is True, sl["committed_known"]
print(f"   ...and it reports {trit_line['committed_elsewhere']:,} committed, "
      f"{trit_line['contested_quantity']:,} of it contested")

print("=" * 72)
print("6. Contested never exceeds what this list actually counted as owned")
print("=" * 72)

# A huge commitment must not report more contested than the list credited
# -- contested is an overlap, not the plan's whole appetite.
build_plan.update_item(widget_line["id"], target_quantity=1000)
sl_big = _ic.get_shopping_list([9002], "Jita", runs_by_item_id={9002: 2},
                               character_id=CHAR)
trit_big = next(li for li in sl_big["line_items"] if li["type_id"] == TRIT)
assert trit_big["committed_elsewhere"] > 100_000, trit_big
assert trit_big["contested_quantity"] == trit_big["qty_from_cost_basis"] == 2_000, (
    "contested is the overlap with THIS list's owned figure, capped by it",
    trit_big)
print(f"   {trit_big['committed_elsewhere']:,} committed but only "
      f"{trit_big['contested_quantity']:,} contested")

print("=" * 72)
print("7. Step 2: the toggle is off by default and changes nothing")
print("=" * 72)

# Case 6 pushed the Widget line to 1,000 to test the contested cap; put
# it back, so the numbers below are about the toggle and not about a
# leftover fixture.
build_plan.update_item(widget_line["id"], target_quantity=10)
# 6 Widgets left to start + 5 Gadgets, 1,000 Tritanium each.
assert build_plan.committed_materials()[TRIT]["quantity"] == 11_000, (
    "fixture reset", build_plan.committed_materials())

assert db.is_subtract_committed_enabled() is False, (
    "step 1's whole point was to watch the figure before it moves your shopping -- "
    "this has to start off")

# Same list as case 5, with the toggle explicitly off: identical answer.
sl_off = _ic.get_shopping_list([9002], "Jita", runs_by_item_id={9002: 2},
                               character_id=CHAR, subtract_committed=False)
trit_off = next(li for li in sl_off["line_items"] if li["type_id"] == TRIT)
assert trit_off["qty_from_cost_basis"] == 2_000 and trit_off["qty_from_market"] == 0, (
    "with the toggle off nothing about the shopping changes", trit_off)
assert trit_off["contested_quantity"] == 2_000, (
    "...but the warning is still there, which is the point of leaving it off",
    trit_off)
print(f"   off: credits {trit_off['qty_from_cost_basis']:,} from stock, "
      f"buys {trit_off['qty_from_market']:,}, still flags "
      f"{trit_off['contested_quantity']:,} contested")

print("=" * 72)
print("8. Step 2: on, the claimed stock stops being credited")
print("=" * 72)

sl_on = _ic.get_shopping_list([9002], "Jita", runs_by_item_id={9002: 2},
                              character_id=CHAR, subtract_committed=True)
trit_on = next(li for li in sl_on["line_items"] if li["type_id"] == TRIT)
assert trit_on["quantity"] == 2_000, (
    "the BUILD still needs the same amount -- only where it comes from changes",
    trit_on)
assert trit_on["qty_from_cost_basis"] == 0, (
    "all 4,000 held is claimed by the open Widget line, so none of it is free for "
    "this build", trit_on)
assert trit_on["qty_from_market"] == 2_000, (
    "which means it has to be bought -- that purchase is the shortage he was "
    "discovering at the bench instead", trit_on)
assert sl_on["subtract_committed"] is True, sl_on["subtract_committed"]
print(f"   on: credits {trit_on['qty_from_cost_basis']:,} from stock, "
      f"buys {trit_on['qty_from_market']:,}")

# Only the CLAIMED part is withheld. Stock beyond what the plans want is
# still his to use, or the toggle would just stop crediting stock at all.
HELD[TRIT] = 15_000          # 11,000 claimed, so 4,000 genuinely free
sl_partial = _ic.get_shopping_list([9002], "Jita", runs_by_item_id={9002: 2},
                                   character_id=CHAR, subtract_committed=True)
trit_partial = next(li for li in sl_partial["line_items"] if li["type_id"] == TRIT)
assert trit_partial["qty_from_cost_basis"] == 2_000, (
    "15,000 held minus 11,000 claimed leaves 4,000 free, which covers this 2,000 "
    "line in full -- withholding more than is claimed would make him re-buy stock "
    "nothing is waiting on", trit_partial)
assert trit_partial["qty_from_market"] == 0, trit_partial
print(f"   15,000 held, 11,000 claimed -> {trit_partial['qty_from_cost_basis']:,} "
      f"still credited")
assert (trit_partial["contested_quantity"], trit_partial["free_after_commitments"]) == (0, 2_000), (
    "those 2,000 are what is left AFTER the plans had theirs. Calling them promised to "
    "another build takes the plans' share off twice (2026-12-22)", trit_partial)
assert trit_partial["committed_elsewhere"] == 6_000, (
    "a list for Gadgets leaves the Gadget line's own 5,000 out", trit_partial)
print("   ...and not flagged as promised to anyone")
HELD[TRIT] = 4_000

print("=" * 72)
print("9. Step 3: a build can be recorded on the plan, once")
print("=" * 72)

# Start from a product with no OPEN line: case 5 revived the Gadget
# line, so retire it first -- "no line yet" has to actually be true for
# this case to mean anything.
for _item in build_plan.get_plan():
    if _item["product_type_id"] == GADGET and _item["archived_at"] is None:
        build_plan.update_item(_item["id"], archived=True)

fresh = build_plan.add_from_build(
    [{"product_type_id": GADGET, "quantity": 12, "name": "Gadget II"}])
assert len(fresh["added"]) == 1 and not fresh["already_planned"], fresh
assert fresh["added"][0]["quantity"] == 12, fresh
print(f"   unplanned product -> added, {fresh['added'][0]['quantity']} units")

# ...and it now counts as committed, which is the entire purpose.
after = build_plan.committed_materials()
assert after[TRIT]["quantity"] >= 12_000, (
    "a build recorded this way has to start showing up as committed material, or "
    "the button does nothing useful", after)
print(f"   it now commits {after[TRIT]['quantity']:,} Tritanium")

# Doing it again must NOT stack a second line.
again = build_plan.add_from_build(
    [{"product_type_id": GADGET, "quantity": 12, "name": "Gadget II"}])
assert not again["added"] and len(again["already_planned"]) == 1, (
    "re-pricing a batch you already planned is the common case; a second line would "
    "reserve the same material twice and report a shortage that isn't real", again)
assert again["already_planned"][0]["remaining"] == 12, again
committed_after_twice = build_plan.committed_materials()
assert committed_after_twice[TRIT]["quantity"] == after[TRIT]["quantity"], (
    "and the committed figure must not have moved", committed_after_twice, after)
print("   same product again -> reported, not duplicated; commitment unchanged")

# An archived line doesn't block a genuinely new one.
plan_now = build_plan.get_plan()
gadget_now = next(i for i in plan_now if i["product_type_id"] == GADGET)
build_plan.update_item(gadget_now["id"], archived=True)
revived = build_plan.add_from_build(
    [{"product_type_id": GADGET, "quantity": 3, "name": "Gadget II"}])
assert len(revived["added"]) == 1, (
    "an archived line is one he has finished with -- it must not block planning the "
    "product again", revived)
print("   archived line doesn't block a new one")

print("=" * 72)
print("10. The REAL price_materials honours a reservation")
print("=" * 72)

# Cases 7-8 proved the plumbing through a fake that applies the
# reservation itself, which cannot catch price_materials ignoring the
# argument or over-applying it. This one gives the real function real
# holdings and checks what it does with them.
conn = db.get_connection()
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
             "unit_price, is_buy, location_id) "
             "VALUES (70001, '2026-10-01T00:00:00Z', ?, 10000, 4.0, 1, ?)",
             (TRIT, JITA))
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) "
             "VALUES (?, 70001, 10000, 4.0, '2026-10-01T00:00:00Z')", (TRIT,))
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, "
             "location_flag, location_type, quantity) "
             "VALUES (70501, ?, ?, ?, 'Hangar', 'station', 10000)", (CHAR, TRIT, JITA))
conn.commit()
conn.close()

requirements = [{"type_id": TRIT, "name": "Tritanium", "quantity": 8_000,
                 "base_quantity": 8_000}]

no_reservation, _ = _REAL_PRICE_MATERIALS(
    requirements, "Jita", character_id=CHAR, location_id=JITA)
assert no_reservation[0]["qty_from_cost_basis"] == 8_000, (
    "sanity: with nothing reserved, 10,000 on hand covers an 8,000 line",
    no_reservation[0])
print(f"   no reservation -> {no_reservation[0]['qty_from_cost_basis']:,} from stock")

# 6,000 reserved out of 10,000 leaves 4,000 free.
partly, _ = _REAL_PRICE_MATERIALS(
    requirements, "Jita", character_id=CHAR, location_id=JITA,
    reserved_by_type={TRIT: 6_000})
assert partly[0]["qty_from_cost_basis"] == 4_000, (
    "the real function has to withhold exactly what is reserved -- ignoring the "
    "argument credits all 8,000, and withholding everything credits 0; both are "
    "wrong in ways a fake that applies it itself can never show",
    partly[0])
assert partly[0]["qty_from_market"] == 4_000, partly[0]
print(f"   6,000 of 10,000 reserved -> {partly[0]['qty_from_cost_basis']:,} from "
      f"stock, {partly[0]['qty_from_market']:,} to buy")

# Reserving more than is held withholds all of it and no more.
everything, _ = _REAL_PRICE_MATERIALS(
    requirements, "Jita", character_id=CHAR, location_id=JITA,
    reserved_by_type={TRIT: 999_999})
assert everything[0]["qty_from_cost_basis"] == 0, everything[0]
assert everything[0]["qty_from_market"] == 8_000, everything[0]
print("   over-reserved -> nothing credited, whole line to buy")

# An empty reservation must behave exactly like none at all.
empty, _ = _REAL_PRICE_MATERIALS(
    requirements, "Jita", character_id=CHAR, location_id=JITA, reserved_by_type={})
assert empty[0]["qty_from_cost_basis"] == 8_000, empty[0]
print("   empty reservation -> identical to passing none")

print()
print("ALL CASES PASSED")
