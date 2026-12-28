"""
"Build the components instead of buying them" -- the shopping list
toggle (the maintainer, 2026-10-21: "if it uses material I can build, and it is
cheaper to build, have the list show the build materials for those items
instead of buying them outright. Make this a toggle option").

The three rules this has to hold to, each of which is a way to get it
wrong:

  1. Only substitute what you'd actually BUY. Stock you already hold
     costs nothing more to use, so there is no saving to chase -- and
     substituting it would tell you to go buy minerals to rebuild
     something sitting in your hangar.
  2. Only substitute a blueprint you own AT the build location, because
     a plan that needs a BPO hauled in first isn't a plan.
  3. Only substitute when the saving clears the threshold, because every
     swap costs a job slot and an install fee.

And the one that is easy to miss: after swapping, the WHOLE list has to
be priced in one pass, or the same stock on hand gets credited to two
different lines and the list says you're covered twice. That is the
2026-10-13 "told I own material I can't use" bug wearing a new hat.
"""
import math
import sys
import tempfile
import types

import test_support
test_support.install_stubs()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA = 60003760
ELSEWHERE = 60008494
CHAR = 1001

# The product being built needs three materials:
#   CHEAP_COMPONENT  -- buildable here, and much cheaper to build
#   DEAR_COMPONENT   -- buildable here, but cheaper to just buy
#   FARAWAY          -- cheaper to build, but the blueprint is elsewhere
CHEAP, DEAR, FARAWAY = 1000, 1001, 1002
MINERAL_A, MINERAL_B = 34, 35
CHEAP_BP, DEAR_BP, FARAWAY_BP = 2000, 2001, 2002

conn = db.get_connection()
cur = conn.cursor()
for type_id, name in [
        (CHEAP, "Cheap Component"), (DEAR, "Dear Component"),
        (FARAWAY, "Faraway Component"), (MINERAL_A, "Tritanium"),
        (MINERAL_B, "Pyerite"), (CHEAP_BP, "Cheap Component Blueprint"),
        (DEAR_BP, "Dear Component Blueprint"),
        (FARAWAY_BP, "Faraway Component Blueprint")]:
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Amarr VIII', 30002187, 0)", (ELSEWHERE,))
cur.execute("INSERT INTO systems (system_id, name) VALUES (30000142, 'Jita')")
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
            "VALUES (?, 'Pilot Alpha', 1, 1, 0)", (CHAR,))

# Recipes. Each component is 100 units per run from minerals.
for bp, product in [(CHEAP_BP, CHEAP), (DEAR_BP, DEAR), (FARAWAY_BP, FARAWAY)]:
    cur.execute("INSERT INTO sde_blueprint_products "
                "(blueprint_type_id, activity_id, product_type_id, quantity) "
                "VALUES (?, 1, ?, 100)", (bp, product))
    cur.execute("INSERT INTO sde_blueprint_materials "
                "(blueprint_type_id, activity_id, material_type_id, quantity) "
                "VALUES (?, 1, ?, 1000)", (bp, MINERAL_A))
    cur.execute("INSERT INTO sde_blueprint_materials "
                "(blueprint_type_id, activity_id, material_type_id, quantity) "
                "VALUES (?, 1, ?, 500)", (bp, MINERAL_B))

# Blueprints owned: the first two here, the third in Amarr.
for item_id, bp_type, location in [
        (9001, CHEAP_BP, JITA), (9002, DEAR_BP, JITA), (9003, FARAWAY_BP, ELSEWHERE)]:
    cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
                "location_id, quantity, material_efficiency, time_efficiency, runs) "
                "VALUES (?, ?, ?, ?, -1, 10, 20, -1)", (item_id, CHAR, bp_type, location))
conn.commit()
conn.close()

import industry_calculator as _ic
from industry_calculator import substitution

# Market prices, as price_materials would walk them. CHEAP is wildly
# overpriced on the market (so building wins); DEAR is cheap to buy
# (so it does not).
PRICES = {
    CHEAP: 500.0,
    DEAR: 12.0,
    FARAWAY: 500.0,
    MINERAL_A: 5.0,
    MINERAL_B: 8.0,
}


def fake_price_materials(requirements, hub_name, hub_caches=None, character_id=None,
                         location_id=None, owned_breakdown=None, include_corp=None,
                         build_location_stock_only=None,
                         reserved_by_type=None, ignore_holdings=False):
    """
    A deterministic stand-in: everything comes from the market at PRICES,
    except stock recorded in HELD, which comes from cost basis. Mirrors
    the real function's line-item shape closely enough for the code under
    test, without needing a live order book.
    """
    line_items, total = [], 0.0
    for r in requirements:
        type_id = r["type_id"]
        quantity = r["quantity"]
        from_stock = min(HELD.get(type_id, 0), quantity)
        from_market = quantity - from_stock
        unit = PRICES.get(type_id)
        unavailable = unit is None
        line_cost = (from_market * (unit or 0.0)) + (from_stock * 1.0)
        total += line_cost
        line_items.append({
            "type_id": type_id, "name": r.get("name") or str(type_id),
            "quantity": quantity,
            "qty_from_cost_basis": from_stock,
            "cost_basis_unit_cost": 1.0 if from_stock else None,
            "qty_from_untracked_assets": 0, "untracked_unit_cost": None,
            "untracked_price_unavailable": False,
            "qty_from_market": from_market, "market_unit_cost": unit,
            "market_price_tiers": [], "market_depth_short": 0,
            "line_cost": line_cost, "market_unavailable": unavailable,
        })
    return line_items, total


HELD = {}
_ic.price_materials = fake_price_materials
_ic.estimate_install_cost = lambda bp_type_id, runs, system_id, **kw: {
    "eiv": 0.0, "system_id": system_id, "activity_name": "manufacturing",
    "cost_index": 0.0, "facility_tax_rate": 0.0, "scc_surcharge_rate": 0.0,
    "total": 1000.0 * runs,
}

print("=" * 72)
print("1. Cheaper to build gets swapped; cheaper to buy does not")
print("=" * 72)

requirements = [
    {"type_id": CHEAP, "name": "Cheap Component", "quantity": 200, "base_quantity": 200},
    {"type_id": DEAR, "name": "Dear Component", "quantity": 200, "base_quantity": 200},
]
line_items, _total = fake_price_materials(requirements, "Jita")
new_requirements, subs, notes = substitution.apply_substitutions(
    requirements, line_items, "Jita", JITA, character_id=CHAR, min_saving=0.05)

swapped = {s["type_id"] for s in subs}
assert CHEAP in swapped, (
    "500 ISK a unit on the market against minerals worth a fraction of that -- "
    "this one has to be swapped", subs)
assert DEAR not in swapped, (
    "buying at 12 ISK beats building it; swapping would cost him money AND a job slot")
remaining = {r["type_id"] for r in new_requirements}
assert CHEAP not in remaining, "the substituted component should be gone from the list"
assert DEAR in remaining, "the one still being bought has to stay on the list"
assert MINERAL_A in remaining and MINERAL_B in remaining, (
    "its materials have to take its place", remaining)
sub = next(s for s in subs if s["type_id"] == CHEAP)
print(f"   {sub['name']}: buy {sub['buy_cost']:,.2f} vs build {sub['build_cost']:,.2f} "
      f"-> saves {sub['saving']:,.2f} ({sub['saving_fraction']:.1%})")
print(f"   Dear Component left alone, as buying it wins")

print("=" * 72)
print("2. The blueprint has to be HERE")
print("=" * 72)

requirements = [
    {"type_id": FARAWAY, "name": "Faraway Component", "quantity": 200, "base_quantity": 200},
]
line_items, _ = fake_price_materials(requirements, "Jita")
_new, subs_far, _notes = substitution.apply_substitutions(
    requirements, line_items, "Jita", JITA, character_id=CHAR, min_saving=0.05)
assert not subs_far, (
    "the blueprint for this one is in Amarr -- a shopping list that assumes it is "
    "here produces a job he cannot start", subs_far)
print("   blueprint in Amarr -> not substituted, even though building is cheaper")

# ...and with no build location resolved at all, nothing is substituted
# and the page is told why.
_new, subs_none, notes_none = substitution.apply_substitutions(
    requirements, line_items, "Jita", None, character_id=CHAR, min_saving=0.05)
assert not subs_none and notes_none, (notes_none, subs_none)
assert "one place" in notes_none[0] or "location" in notes_none[0], notes_none
print(f"   mixed/unknown location -> no swaps, and it says so")

print("=" * 72)
print("3. The saving has to clear the threshold")
print("=" * 72)

requirements = [
    {"type_id": CHEAP, "name": "Cheap Component", "quantity": 200, "base_quantity": 200},
]
line_items, _ = fake_price_materials(requirements, "Jita")
_new, subs_low, _ = substitution.apply_substitutions(
    requirements, line_items, "Jita", JITA, character_id=CHAR, min_saving=0.05)
assert subs_low, "sanity: this one clears a 5% bar"
actual_fraction = subs_low[0]["saving_fraction"]

_new, subs_high, _ = substitution.apply_substitutions(
    requirements, line_items, "Jita", JITA, character_id=CHAR,
    min_saving=min(0.99, actual_fraction + 0.01))
assert not subs_high, (
    "a threshold above the actual saving has to block the swap -- otherwise the "
    "setting does nothing", subs_high)
print(f"   saves {actual_fraction:.1%}: swapped at a 5% bar, blocked at "
      f"{min(0.99, actual_fraction + 0.01):.1%}")

print("=" * 72)
print("4. Stock you already hold is never substituted")
print("=" * 72)

HELD[CHEAP] = 200  # everything needed is already in the hangar
requirements = [
    {"type_id": CHEAP, "name": "Cheap Component", "quantity": 200, "base_quantity": 200},
]
line_items, _ = fake_price_materials(requirements, "Jita")
assert line_items[0]["qty_from_market"] == 0, line_items[0]
_new, subs_held, _ = substitution.apply_substitutions(
    requirements, line_items, "Jita", JITA, character_id=CHAR, min_saving=0.05)
assert not subs_held, (
    "he already owns all 200 -- telling him to buy minerals and run a job to "
    "rebuild what is sitting in his hangar is the opposite of helpful", subs_held)
print("   200 held, 0 to buy -> nothing substituted")

# Partially held: only the shortfall is a candidate, and the job is
# sized to the shortfall, not the full requirement.
HELD[CHEAP] = 150
line_items, _ = fake_price_materials(requirements, "Jita")
assert line_items[0]["qty_from_market"] == 50, line_items[0]
_new, subs_part, _ = substitution.apply_substitutions(
    requirements, line_items, "Jita", JITA, character_id=CHAR, min_saving=0.05)
assert subs_part and subs_part[0]["qty_needed"] == 50, (
    "the job has to cover the 50 he's short, not all 200", subs_part)
assert subs_part[0]["runs"] == 1, subs_part[0]
print(f"   150 held, 50 short -> one run for the 50, "
      f"{subs_part[0]['surplus']:,} spare")
HELD.clear()

print("=" * 72)
print("5. Whole runs, and the surplus is reported")
print("=" * 72)

requirements = [
    {"type_id": CHEAP, "name": "Cheap Component", "quantity": 250, "base_quantity": 250},
]
line_items, _ = fake_price_materials(requirements, "Jita")
_new, subs_round, _ = substitution.apply_substitutions(
    requirements, line_items, "Jita", JITA, character_id=CHAR, min_saving=0.05)
sub = subs_round[0]
assert sub["runs"] == math.ceil(250 / 100) == 3, sub
assert sub["produced"] == 300 and sub["surplus"] == 50, sub
assert sub["install_cost"] == 1000.0 * 3, (
    "install cost has to scale with runs -- a 3-run job is not priced as one", sub)
print(f"   250 needed, 100 a run -> {sub['runs']} runs, {sub['surplus']} spare, "
      f"install {sub['install_cost']:,.2f}")

print("=" * 72)
print("6. An un-priceable ingredient blocks the swap rather than guessing")
print("=" * 72)

PRICES.pop(MINERAL_B)
line_items, _ = fake_price_materials(requirements, "Jita")
_new, subs_unpriced, _ = substitution.apply_substitutions(
    requirements, line_items, "Jita", JITA, character_id=CHAR, min_saving=0.05)
assert not subs_unpriced, (
    "one ingredient with no price makes the build total a guess; a swap decided on "
    "a guess is worse than no swap", subs_unpriced)
print("   Pyerite unpriceable -> no swap, no guessed total")
PRICES[MINERAL_B] = 8.0

print("=" * 72)
print("7. An install cost that can't be estimated also blocks it")
print("=" * 72)

_real_install = _ic.estimate_install_cost
_ic.estimate_install_cost = lambda *a, **kw: None
line_items, _ = fake_price_materials(requirements, "Jita")
_new, subs_noinstall, _ = substitution.apply_substitutions(
    requirements, line_items, "Jita", JITA, character_id=CHAR, min_saving=0.05)
assert not subs_noinstall, (
    "treating an unknown install cost as zero biases every comparison toward "
    "building -- it has to block instead", subs_noinstall)
_ic.estimate_install_cost = _real_install
print("   unknown install cost -> no swap (never costed at zero)")

print("=" * 72)
print("8. The toggle is off by default, and the threshold is sane")
print("=" * 72)

assert db.is_substitute_buildable_enabled() is False, (
    "this changes what the list tells him to buy -- it has to be opt-in")
# Raised from 5% to 10% on 2026-10-25 -- see
# db.SUBSTITUTE_MIN_SAVING_SETTING_KEY.
assert db.get_substitute_min_saving() == db.DEFAULT_SUBSTITUTE_MIN_SAVING == 0.10
db.set_substitute_min_saving(-1.0)
assert db.get_substitute_min_saving() == 0.0, (
    "a negative floor would substitute things that cost MORE")
db.set_substitute_min_saving(50)  # someone typing 50 meaning 50%
assert db.get_substitute_min_saving() == 0.95, (
    "an out-of-range floor has to clamp, not silently disable the feature")
db.set_substitute_min_saving(0.10)
db.set_substitute_buildable_enabled(True)
assert db.is_substitute_buildable_enabled() is True
db.set_substitute_buildable_enabled(False)
print("   off by default; threshold clamps to [0, 0.95]")

print("=" * 72)
print("9. Two levels deep, and no further")
print("=" * 72)

# TIER1 is built from TIER2, which is itself built from minerals. Both
# are worth building. The maintainer chose two levels: deep enough to catch a
# component's own components, short of unrolling everything to minerals.
TIER1, TIER2, TIER3 = 1100, 1101, 1102
TIER1_BP, TIER2_BP, TIER3_BP = 2100, 2101, 2102
conn = db.get_connection()
cur = conn.cursor()
for type_id, name in [(TIER1, "Tier1"), (TIER2, "Tier2"), (TIER3, "Tier3"),
                      (TIER1_BP, "Tier1 BP"), (TIER2_BP, "Tier2 BP"),
                      (TIER3_BP, "Tier3 BP")]:
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
for bp, product, ingredient in [(TIER1_BP, TIER1, TIER2), (TIER2_BP, TIER2, TIER3),
                                (TIER3_BP, TIER3, MINERAL_A)]:
    cur.execute("INSERT INTO sde_blueprint_products "
                "(blueprint_type_id, activity_id, product_type_id, quantity) "
                "VALUES (?, 1, ?, 100)", (bp, product))
    cur.execute("INSERT INTO sde_blueprint_materials "
                "(blueprint_type_id, activity_id, material_type_id, quantity) "
                "VALUES (?, 1, ?, 100)", (bp, ingredient))
for item_id, bp_type in [(9101, TIER1_BP), (9102, TIER2_BP), (9103, TIER3_BP)]:
    cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
                "location_id, quantity, material_efficiency, time_efficiency, runs) "
                "VALUES (?, ?, ?, ?, -1, 0, 0, -1)", (item_id, CHAR, bp_type, JITA))
conn.commit()
conn.close()

# Each tier is dear on the market, each tier down is cheaper.
PRICES[TIER1] = 10_000.0
PRICES[TIER2] = 1_000.0
PRICES[TIER3] = 100.0

requirements = [
    {"type_id": TIER1, "name": "Tier1", "quantity": 100, "base_quantity": 100},
]
line_items, _ = fake_price_materials(requirements, "Jita")
new_requirements, subs_deep, _ = substitution.apply_substitutions(
    requirements, line_items, "Jita", JITA, character_id=CHAR, min_saving=0.05)

swapped_deep = [s["type_id"] for s in subs_deep]
assert TIER1 in swapped_deep, swapped_deep
assert TIER2 in swapped_deep, (
    "the second pass has to look at what the FIRST pass put on the list -- "
    "otherwise 'two levels' is really one", swapped_deep)
remaining_deep = {r["type_id"] for r in new_requirements}
assert TIER3 in remaining_deep, (
    "two levels down is where it stops: Tier3 stays a purchase even though its "
    "blueprint is here and building it would be cheaper still", remaining_deep)
assert TIER1 not in remaining_deep and TIER2 not in remaining_deep, remaining_deep
print(f"   swapped {len(swapped_deep)} levels ({swapped_deep}); Tier3 left to buy")

# The depth cap is the reason, not a coincidence of this fixture: with a
# third pass allowed, Tier3 goes too.
_new3, subs_three, _ = substitution.apply_substitutions(
    requirements, line_items, "Jita", JITA, character_id=CHAR, min_saving=0.05,
    max_depth=3)
assert TIER3 in [s["type_id"] for s in subs_three], (
    "sanity: Tier3 is substitutable, it is MAX_DEPTH that stops it", subs_three)
assert substitution.MAX_DEPTH == 2, substitution.MAX_DEPTH
print("   with max_depth=3 Tier3 goes too, so the cap is what stops it")

print("=" * 72)
print("10. The final list is priced in ONE pass")
print("=" * 72)

# The hazard: two different components both made from Tritanium, and
# 1,000 Tritanium in the hangar. Priced per-component, that 1,000 is
# credited twice and the list says he is covered when he is short --
# the 2026-10-13 bug. The guard is that substitution rewrites the
# REQUIREMENTS and the caller prices the merged list once.
merged = {r["type_id"]: r for r in new_requirements}
assert len(merged) == len(new_requirements), (
    "ingredients from different components must be MERGED by type_id, not "
    "appended as duplicate lines -- duplicates are what let the same stock be "
    "counted against two lines", new_requirements)

requirements_two = [
    {"type_id": CHEAP, "name": "Cheap Component", "quantity": 200, "base_quantity": 200},
    {"type_id": FARAWAY, "name": "Faraway Component", "quantity": 200, "base_quantity": 200},
]
# Give FARAWAY a blueprint here too, so both swap and both want Tritanium.
conn = db.get_connection()
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
             "location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (9004, ?, ?, ?, -1, 10, 20, -1)", (CHAR, FARAWAY_BP, JITA))
conn.commit()
conn.close()

line_items, _ = fake_price_materials(requirements_two, "Jita")
new_two, subs_two, _ = substitution.apply_substitutions(
    requirements_two, line_items, "Jita", JITA, character_id=CHAR, min_saving=0.05)
assert len(subs_two) == 2, subs_two
trit_lines = [r for r in new_two if r["type_id"] == MINERAL_A]
assert len(trit_lines) == 1, (
    "both components need Tritanium; the list has to show ONE Tritanium line "
    "with the combined quantity", trit_lines)
# The combined line has to be the EXACT sum of what both jobs need.
# Checking only that it is "no more than" the sum lets the dangerous
# direction through: a merge that drops one job's share reports less
# Tritanium than the build actually consumes, and he discovers it at the
# bench. That is the shortage the maintainer reported on 2026-10-13, reintroduced
# one level down.
expected_trit = 0
for swap in subs_two:
    for ingredient in swap["requirements"]:
        if ingredient["type_id"] == MINERAL_A:
            expected_trit += ingredient["quantity"]
assert expected_trit > 0, subs_two
assert trit_lines[0]["quantity"] == expected_trit, (
    "the merged Tritanium line must equal both jobs' needs added together -- "
    "anything less and the list under-buys",
    trit_lines[0]["quantity"], expected_trit)
# ...and it has to be strictly more than either job alone, or the "merge"
# is really just one of them winning.
single_job_max = max(
    ingredient["quantity"]
    for swap in subs_two for ingredient in swap["requirements"]
    if ingredient["type_id"] == MINERAL_A
)
assert trit_lines[0]["quantity"] > single_job_max, (
    "one job's requirement was dropped rather than added",
    trit_lines[0]["quantity"], single_job_max)
print(f"   two jobs needing Tritanium -> one line of "
      f"{trit_lines[0]['quantity']:,} (not two lines to double-count)")

print("=" * 72)
print("11. What he already holds of it stays on the list (2026-12-22)")
print("=" * 72)

HELD.clear()
HELD[CHEAP] = 150
requirements = [
    {"type_id": CHEAP, "name": "Cheap Component", "quantity": 200, "base_quantity": 200},
]
lines_only = lambda rows: {r["type_id"]: r["quantity"] for r in rows}
new_requirements, lines, total, subs, _notes = substitution.price_with_substitutions(
    requirements, "Jita", JITA, character_id=CHAR, substitute_buildable=True)
assert [s["qty_needed"] for s in subs] == [50], subs
assert lines_only(new_requirements)[CHEAP] == 150, (
    "the 150 in the hangar are used up by this build like anything else; dropping them "
    "made them free, and told the next plan line they were still there", new_requirements)
from_stock = {l["type_id"]: l["qty_from_cost_basis"] for l in lines}
to_buy = {l["type_id"]: l["qty_from_market"] for l in lines}
assert from_stock[CHEAP] == 150 and to_buy[CHEAP] == 0, (from_stock, to_buy)
ingredients = sum(i["quantity"] * PRICES[i["type_id"]] for i in subs[0]["requirements"])
assert abs(total - (150 * 1.0 + ingredients)) < 1e-6, (total, ingredients)
assert requirements[0]["quantity"] == 200, "the caller's own list is not to be altered"
print("   150 held + 50 built: both are in the list and in the total")
HELD.clear()

print("=" * 72)
print("12. A blueprint that is busy can't be the reason not to buy (2026-12-22)")
print("=" * 72)

conn = db.get_connection()
conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, blueprint_type_id, blueprint_id, "
             "product_type_id, runs, status, start_date, end_date) "
             "VALUES (1, 1001, 4, ?, 9001, ?, 1, 'active', '2026-12-20T00:00:00Z', '2027-01-20T00:00:00Z')",
             (CHEAP_BP, CHEAP_BP))
conn.commit()
_new, _lines, _total, subs_busy, _notes = substitution.price_with_substitutions(
    requirements, "Jita", JITA, character_id=CHAR, substitute_buildable=True)
assert not subs_busy, ("it is in research for a month", subs_busy)
conn.execute("UPDATE character_industry_jobs SET status = 'delivered'")
conn.commit()
conn.close()
assert substitution.price_with_substitutions(
    requirements, "Jita", JITA, character_id=CHAR, substitute_buildable=True)[3], "and when it's back, it is used"
print("   in research -> bought; back -> built")

print()
print("ALL CASES PASSED")
