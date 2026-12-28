"""
Buying compressed ORE instead of minerals.

The maintainer, 2026-10-15: "Would there be a way convert minerals needed for
production into the raw ore instead? Raw ore can be compressed and moved
around a lot easier and be refined into the minerals at the production
location. I would like to factor in my skills in refining costs at the
production station."

WHAT HAS TO BE RIGHT, and what each part can get wrong:

  1. THE YIELD. CCP's formula is multiplicative across three skills, an
     implant and the station's own rate, with the station's tax taken off
     the end. Which ore-group skill applies is per-ore and comes from
     dogma attribute 790 in the imported data -- NOT a hardcoded ore ->
     skill table, because CCP replaced the per-ore skills with grouped
     ones and the maintainer's own are Simple Ore Processing and Coherent Ore
     Processing.

  2. THE MIX. Covering the mineral you're shortest on always overshoots
     the others, so the mix that costs least is not the obvious one. The
     first version of this was a greedy pass: measured against brute
     force it came out 21% over the optimum, and against an LP bound at
     realistic build quantities, 17%. That is millions of ISK of ore
     bought for nothing, which is why there is a simplex in refining.py.
     This file checks the solver against brute force rather than taking
     it on trust.

  3. THE COMPARISON. It has to price what's LEFT to buy, not the gross
     recipe -- ore he doesn't need to buy shouldn't be bought as ore
     either -- and it has to price minerals down the same order book, or
     the two sides aren't comparable.

  4. THE SURPLUS. Reported, never subtracted from the ore cost. Ore is
     often worth less than the minerals inside it, so an objective of
     "cost minus everything I get back" is unbounded: it would recommend
     buying ore forever.
"""
import itertools
import random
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

import refining

AUFAY = 60011929
TRIT, PYER, MEX = 34, 35, 36
VELD, SCOR, PLAG = 1230, 1228, 18
SIMPLE_ORE_PROCESSING = 60377
COHERENT_ORE_PROCESSING = 60378
CHAR = 1001

conn = db.get_connection()
cur = conn.cursor()
for type_id, name in [(TRIT, "Tritanium"), (PYER, "Pyerite"), (MEX, "Mexallon"),
                      (VELD, "Compressed Veldspar"), (SCOR, "Compressed Scordite"),
                      (PLAG, "Compressed Plagioclase")]:
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Aufay V - Moon 1', 30000001, 0)", (AUFAY,))
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
            "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))

# The maintainer's real levels, so the arithmetic below is the arithmetic he'd see.
for skill_type_id, level, skill_name in [
        (refining.REPROCESSING_SKILL_ID, 5, "Reprocessing"),
        (refining.REPROCESSING_EFFICIENCY_SKILL_ID, 4, "Reprocessing Efficiency"),
        (SIMPLE_ORE_PROCESSING, 4, "Simple Ore Processing"),
        (COHERENT_ORE_PROCESSING, 2, "Coherent Ore Processing")]:
    # character_skills has an FK onto items, so the skill needs a row too.
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (skill_type_id, skill_name))
    cur.execute("INSERT INTO character_skills (character_id, skill_type_id, trained_skill_level, "
                "skillpoints_in_skill, active_skill_level) VALUES (?, ?, ?, 0, ?)",
                (CHAR, skill_type_id, level, level))

# Real yields per 100-unit batch, and the ore groups they really belong to.
ORES = [
    (VELD, "Compressed Veldspar", 100, 0.15, SIMPLE_ORE_PROCESSING, {TRIT: 400}),
    (SCOR, "Compressed Scordite", 100, 0.19, SIMPLE_ORE_PROCESSING, {TRIT: 346, PYER: 173}),
    (PLAG, "Compressed Plagioclase", 100, 0.15, COHERENT_ORE_PROCESSING, {TRIT: 107, PYER: 213, MEX: 107}),
]
for type_id, name, portion, volume, skill, materials in ORES:
    cur.execute("INSERT INTO sde_ores (type_id, name, portion_size, volume, is_compressed, "
                "reprocessing_skill_type_id) VALUES (?, ?, ?, ?, 1, ?)",
                (type_id, name, portion, volume, skill))
    for material_type_id, quantity in materials.items():
        cur.execute("INSERT INTO sde_type_materials (type_id, material_type_id, quantity) "
                    "VALUES (?, ?, ?)", (type_id, material_type_id, quantity))
conn.commit()
conn.close()

print("=" * 72)
print("1. Yield follows CCP's formula, per ore, from his own skills")
print("=" * 72)

db.set_refining_station(AUFAY, 0.50, tax_rate=0.0, implant_bonus=0.0)
profile = refining.get_refining_profile(AUFAY, character_id=CHAR)
assert profile["reprocessing"] == 5 and profile["reprocessing_efficiency"] == 4, profile

simple = refining.effective_yield(profile, SIMPLE_ORE_PROCESSING)
coherent = refining.effective_yield(profile, COHERENT_ORE_PROCESSING)
expected_simple = 0.50 * 1.15 * 1.08 * 1.08
expected_coherent = 0.50 * 1.15 * 1.08 * 1.04
assert abs(simple - expected_simple) < 1e-9, (simple, expected_simple)
assert abs(coherent - expected_coherent) < 1e-9, (coherent, expected_coherent)
assert coherent < simple, (
    "Plagioclase uses Coherent Ore Processing, which he has at II, while Veldspar uses Simple at IV. "
    "If these come out equal the ore-group skill isn't being read per-ore -- which is the whole "
    "reason it's imported from dogma attribute 790 instead of hardcoded."
)
print(f"   Simple Ore Processing IV ore: {simple * 100:.2f}%")
print(f"   Coherent Ore Processing II ore: {coherent * 100:.2f}%")

# Tax comes off the end, and an implant multiplies before it.
db.set_refining_station(AUFAY, 0.50, tax_rate=0.05, implant_bonus=0.02)
taxed = refining.get_refining_profile(AUFAY, character_id=CHAR)
assert abs(refining.effective_yield(taxed, SIMPLE_ORE_PROCESSING)
           - expected_simple * 1.02 * 0.95) < 1e-9
print("   a 5% tax and a 2% implant land where the formula says they should")

assert db.get_refining_station(999)["is_default"], "an unconfigured station must fall back, flagged"
print("   an unconfigured station falls back to 50% and says so")

print("=" * 72)
print("2. The mix covers everything, in whole batches")
print("=" * 72)

db.set_refining_station(AUFAY, 0.50)
profile = refining.get_refining_profile(AUFAY, character_id=CHAR)
conn = db.get_connection()
cur = conn.cursor()
ores = refining.load_ores(cur, mineral_type_ids={TRIT, PYER, MEX})
conn.close()
assert len(ores) == 3, ores
prices = {VELD: 1_000.0, SCOR: 2_000.0, PLAG: 6_000.0}

need = {TRIT: 500_000, PYER: 120_000, MEX: 40_000}
solution = refining.solve_ore_mix(need, ores, prices, profile)
assert solution and solution["portions"], solution
for mineral, quantity in need.items():
    assert solution["produced"].get(mineral, 0) >= quantity, (
        f"the mix is short on {mineral}: {solution['produced'].get(mineral, 0)} of {quantity}. "
        f"A mix that doesn't cover the build is worse than no suggestion at all."
    )
assert all(isinstance(n, int) and n > 0 for n in solution["portions"].values()), solution["portions"]
assert PLAG in solution["portions"], (
    "Plagioclase is the only ore here yielding Mexallon, so it has to be in any covering mix"
)
print(f"   {len(solution['portions'])} ores, {sum(solution['portions'].values()):,} batches, "
      f"{solution['cost']:,.0f} ISK")
print(f"   surplus: " + ", ".join(f"{q:,} of {m}" for m, q in sorted(solution["surplus"].items())))

# Surplus is real, and must not have been netted off the cost.
assert solution["surplus"], "covering three minerals from these three ores always overshoots something"
assert solution["cost"] > 0

print("=" * 72)
print("3. A mineral no ore yields is reported, not silently dropped")
print("=" * 72)

MORPHITE = 11399
with_morphite = dict(need)
with_morphite[MORPHITE] = 500
solution = refining.solve_ore_mix(with_morphite, ores, prices, profile)
assert solution["uncovered"] == {MORPHITE: 500}, solution["uncovered"]
print("   Morphite comes back under 'uncovered' -- no ore here produces it")

print("=" * 72)
print("4. The solver is checked against brute force, not trusted")
print("=" * 72)


def brute_force(requirement, ore_list, portion_prices, cap=12):
    best = None
    ids = [o["type_id"] for o in ore_list]
    materials = {o["type_id"]: o["materials"] for o in ore_list}
    for combination in itertools.product(range(cap + 1), repeat=len(ids)):
        produced = {}
        for ore_id, count in zip(ids, combination):
            if not count:
                continue
            for mineral, quantity in materials[ore_id].items():
                produced[mineral] = produced.get(mineral, 0) + quantity * count
        if all(produced.get(m, 0) >= q for m, q in requirement.items()):
            cost = sum(portion_prices[o] * c for o, c in zip(ids, combination))
            if best is None or cost < best:
                best = cost
    return best


# A profile with no skills and a 100% station, so the solver's own
# arithmetic is what's under test rather than the yield formula.
flat = {"location_id": None, "base_rate": 1.0, "tax_rate": 0.0, "implant_bonus": 0.0,
        "station_is_default": True, "reprocessing": 0, "reprocessing_efficiency": 0,
        "skill_levels": {}, "skills_known": True}
random.seed(4)
worst, compared = 0.0, 0
for _trial in range(40):
    minerals = [TRIT, PYER, MEX][:random.randint(2, 3)]
    trial_ores, trial_prices = [], {}
    for index in range(random.randint(2, 4)):
        content = {m: random.randint(0, 60) for m in minerals}
        if not any(content.values()):
            content[minerals[0]] = 10
        trial_ores.append({"type_id": 9000 + index, "name": f"Ore {index}", "portion_size": 100,
                           "volume": 1.0, "is_compressed": True, "skill_type_id": None,
                           "materials": content})
        trial_prices[9000 + index] = round(random.uniform(10, 400), 2)
    requirement = {m: random.randint(1, 300) for m in minerals}
    optimum = brute_force(requirement, trial_ores, trial_prices)
    if optimum is None or optimum <= 0:
        continue
    got = refining.solve_ore_mix(requirement, trial_ores, trial_prices, flat)
    assert got is not None and not got["uncovered"], (requirement, trial_prices)
    for mineral, quantity in requirement.items():
        assert got["produced"].get(mineral, 0) >= quantity, (got, requirement)
    compared += 1
    worst = max(worst, (got["cost"] - optimum) / optimum)

assert compared >= 25, f"only {compared} cases were actually comparable"
# Small random requirements are the hard case for an integer problem --
# a single rounded-up batch IS the error when the whole order is four of
# them. The guard is against a REGRESSION in solution quality: the greedy
# this replaced sat at 21% here.
assert worst < 0.08, (
    f"the solver came out {worst:.1%} over the brute-force optimum on a small case. It was 21% when "
    f"this was a greedy pass and under 7% once the simplex went in -- a jump back up means the LP "
    f"isn't being used, or the integer polish stopped running."
)
print(f"   {compared} random cases vs brute force; worst {worst:.2%} over optimum")

print("=" * 72)
print("5. Large, realistic quantities stay close to the relaxed optimum")
print("=" * 72)

# A wider ore list than the three real ones above, with awkward ratios
# and prices -- this is where picking the mix greedily goes wrong, and
# the three-ore case is too easy to notice it. Built in memory rather
# than in the fixture because it isn't real ore; it is the shape of the
# problem a full ore import produces.
wide = list(ores)
wide_prices = dict(prices)
synthetic = [
    (9101, {TRIT: 1250, PYER: 90}, 3_600.0),
    (9102, {TRIT: 180, PYER: 640, MEX: 55}, 3_100.0),
    (9103, {PYER: 820, MEX: 240}, 5_400.0),
    (9104, {TRIT: 2100}, 5_000.0),
    (9105, {MEX: 430, PYER: 60}, 4_900.0),
    (9106, {TRIT: 700, MEX: 160}, 3_300.0),
]
for type_id, content, price in synthetic:
    wide.append({"type_id": type_id, "name": f"Synthetic {type_id}", "portion_size": 100,
                 "volume": 0.15, "is_compressed": True,
                 "skill_type_id": SIMPLE_ORE_PROCESSING, "materials": content})
    wide_prices[type_id] = price

big = {TRIT: 12_000_000, PYER: 3_000_000, MEX: 900_000}
solution = refining.solve_ore_mix(big, wide, wide_prices, profile)
assert solution and not solution["uncovered"]
for mineral, quantity in big.items():
    assert solution["produced"].get(mineral, 0) >= quantity, (mineral, solution["produced"])
# The relaxed solve is a true lower bound on any whole-batch answer.
order = sorted(big)
columns = [[refining._portion_yield(o, profile).get(m, 0.0) for m in order] for o in wide]
relaxed = refining._solve_covering_lp([big[m] for m in order], columns,
                                      [wide_prices[o["type_id"]] for o in wide])
bound = sum(wide_prices[o["type_id"]] * x for o, x in zip(wide, relaxed))
gap = (solution["cost"] - bound) / bound
assert gap < 0.01, (
    f"{gap:.2%} over the relaxed optimum on a build-sized order across {len(wide)} ores. Rounding "
    f"whole batches should cost a fraction of a percent at this scale; anything more means the mix "
    f"itself is wrong -- the greedy pass this replaced sat at 17% here."
)
print(f"   {len(wide)} ores: {solution['cost']:,.0f} ISK vs a {bound:,.0f} lower bound -- {gap:.3%} over")

print("=" * 72)
print("6. The two sides of the comparison cover the SAME materials")
print("=" * 72)

# A real recipe is not all minerals. Ore supplies Tritanium and Pyerite
# here; the T2 component has to be bought whichever route he takes.
# Charging it to the mineral side made ore look cheaper than it is, and
# on a module recipe the non-mineral half can be most of the bill.
COMPONENT = 11399
conn = db.get_connection()
cur = conn.cursor()
cur.execute("INSERT INTO items (type_id, name) VALUES (?, 'Morphite')", (COMPONENT,))
conn.commit()
conn.close()

import station_trading as st
import industry_calculator as ic

# Orders have to sit at the hub's own named station or
# _sell_orders_at_hub_station filters them all out.
JITA_STATION = st.HUB_STATIONS["Jita"]
ORE_PRICE, MINERAL_PRICE, COMPONENT_PRICE = 900.0, 12.0, 4_000_000.0


def book(type_id, price):
    return {"sell": [{"price": price, "volume_remain": 10 ** 9,
                      "location_id": JITA_STATION}],
            "buy": [], "liquid": True}


st.peek_full_hub_caches = lambda: {"Jita": {
    VELD: book(VELD, ORE_PRICE / 100), SCOR: book(SCOR, ORE_PRICE / 100),
    PLAG: book(PLAG, ORE_PRICE / 100),
    TRIT: book(TRIT, MINERAL_PRICE), PYER: book(PYER, MINERAL_PRICE),
    MEX: book(MEX, MINERAL_PRICE), COMPONENT: book(COMPONENT, COMPONENT_PRICE),
}}

requirements = [
    {"type_id": TRIT, "quantity": 200_000},
    {"type_id": PYER, "quantity": 50_000},
    {"type_id": MEX, "quantity": 20_000},
    # One expensive thing no ore produces.
    {"type_id": COMPONENT, "quantity": 20},
]
option = ic.price_ore_option(requirements, "Jita", location_id=AUFAY, character_id=CHAR)
assert option is not None, "the ore option didn't price at all"

component_bill = 20 * COMPONENT_PRICE
assert option["uncovered"] == {COMPONENT: 20}, option["uncovered"]
assert abs(option["uncovered_cost"] - component_bill) < 1.0, (
    f"the uncovered material's cost should be reported separately; got "
    f"{option['uncovered_cost']:,.0f} against {component_bill:,.0f}"
)
assert option["mineral_cost"] < component_bill, (
    f"mineral_cost is {option['mineral_cost']:,.0f}, which is at least the "
    f"{component_bill:,.0f} Morphite bill -- so the comparison is charging the mineral side for a "
    f"material no ore supplies, while the ore side covers only the minerals. Ore is being made to "
    f"look cheaper than it is."
)
expected_minerals = (200_000 + 50_000 + 20_000) * MINERAL_PRICE
assert abs(option["mineral_cost"] - expected_minerals) < 1.0, (
    f"mineral_cost {option['mineral_cost']:,.0f} should be exactly the three minerals ore covers "
    f"({expected_minerals:,.0f})"
)
assert option["covered_count"] == 3, option["covered_count"]
print(f"   ore {option['ore_cost']:,.0f} vs {option['mineral_cost']:,.0f} for the same 3 minerals; "
      f"the {component_bill:,.0f} Morphite sits outside both sides")

# What is left over is worth the going price, however few are for sale
# (2026-12-24: a cost counts the missing ones at the dearest order, and
# that is no measure of what something is worth).
spare = {s["type_id"]: s for s in option["surplus"]}
some = max(spare, key=lambda t: spare[t]["quantity"])
hub = st.peek_full_hub_caches()["Jita"]
hub[some] = {"sell": [{"price": 1.0, "volume_remain": 3, "location_id": JITA_STATION},
                      {"price": 5.0, "volume_remain": 1, "location_id": JITA_STATION}], "buy": [], "liquid": True}
st.peek_full_hub_caches = lambda: {"Jita": hub}
thin = {s["type_id"]: s for s in ic.price_ore_option(requirements, "Jita", location_id=AUFAY, character_id=CHAR)["surplus"]}
assert abs(thin[some]["value"] - thin[some]["quantity"] * 2.0) < 0.01, ("(3 at 1 and 1 at 5) / 4 is 2 each", thin[some])
print("   what is left over is valued at the average price, not the dearest")

print()
print("ALL CASES PASSED")
