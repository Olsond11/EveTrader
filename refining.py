"""
refining.py -- buying ORE instead of minerals.

The maintainer, 2026-10-15: "Would there be a way convert minerals needed for
production into the raw ore instead? Raw ore can be compressed and moved
around a lot easier and be refined into the minerals at the production
location. I would like to factor in my skills in refining costs at the
production station."

Three pieces, in order:

  1. HOW MUCH ORE GIVES BACK (effective_yield). CCP's reprocessing
     formula, with the skill half read from his own synced skills and
     the station half from the refining_stations table -- see
     db.get_refining_station for why that part has to be configured
     rather than fetched.

  2. WHAT A MIX OF ORE PRODUCES (refine_portions).

  3. WHICH ORE TO BUY (solve_ore_mix). Refining never lands exactly on
     what a build needs -- covering the mineral you're shortest on
     always overshoots the others -- so this minimises what the ore
     COSTS, subject to covering every mineral, and reports the leftover
     separately. The maintainer: "I should always eventually be using up any
     surpluses for future production", so the leftover is also valued at
     what he'd otherwise have paid for it, as a second number. It is
     deliberately NOT folded into the objective: ore is frequently worth
     less than the minerals inside it, so "minimise cost minus the value
     of everything I get back" is unbounded -- it would just tell him to
     buy ore forever.

THE FORMULA (wiki.eveuniversity.org/Reprocessing, cross-checked against
CCP's own reprocessing dev blog):

    yield = base_rate
            x (1 + 0.03 x Reprocessing)
            x (1 + 0.02 x Reprocessing Efficiency)
            x (1 + 0.02 x <that ore's processing skill>)
            x (1 + implant)

and the station owner then takes tax_rate off what comes out.

Which skill the third term uses is per-ore, and is NOT hardcoded here:
it comes from dogma attribute 790 on the ore itself, imported into
sde_ores.reprocessing_skill_type_id. CCP replaced the old per-ore skills
(Veldspar Processing, ...) with grouped ones (Simple Ore Processing,
Coherent Ore Processing, ...), so any table written into this file would
have been stale on arrival -- the maintainer's own skills are Simple Ore
Processing IV and Coherent Ore Processing II, which is what gave that
away.

Refining happens in whole PORTIONS (100 units for ore), so everything
here counts portions, not units, and only converts to units for display
and pricing.
"""
import math

import db
from db import get_connection

REPROCESSING_SKILL_ID = 3385
REPROCESSING_EFFICIENCY_SKILL_ID = 3389

REPROCESSING_BONUS_PER_LEVEL = 0.03
REPROCESSING_EFFICIENCY_BONUS_PER_LEVEL = 0.02
ORE_PROCESSING_BONUS_PER_LEVEL = 0.02

# Below this many total portions, the integer polish in solve_ore_mix
# is worth running; above it, rounding the relaxed solution up is
# already within a fraction of a percent and the search would only
# cost time.
SMALL_ORDER_PORTIONS = 200


def _skill_levels(cur, character_id):
    """{skill_type_id: trained_level} for one character, {} for None."""
    if character_id is None:
        return {}
    cur.execute(
        "SELECT skill_type_id, trained_skill_level FROM character_skills WHERE character_id = ?",
        (character_id,))
    return dict(cur.fetchall())


def get_refining_profile(location_id, character_id=None):
    """
    Everything the yield formula needs, resolved once: the station's own
    numbers and the three skill levels, plus a `skills_known` flag so a
    caller can say "estimated at level 0" rather than quietly pretending
    an unsynced character has no skills on purpose.
    """
    station = db.get_refining_station(location_id) if location_id is not None else {
        "base_rate": db.DEFAULT_REFINING_BASE_RATE, "tax_rate": 0.0,
        "implant_bonus": 0.0, "is_default": True}
    conn = get_connection()
    cur = conn.cursor()
    levels = _skill_levels(cur, character_id)
    conn.close()
    return {
        "location_id": location_id,
        "base_rate": station["base_rate"],
        "tax_rate": station["tax_rate"],
        "implant_bonus": station["implant_bonus"],
        "station_is_default": station["is_default"],
        "reprocessing": levels.get(REPROCESSING_SKILL_ID, 0),
        "reprocessing_efficiency": levels.get(REPROCESSING_EFFICIENCY_SKILL_ID, 0),
        "skill_levels": levels,
        "skills_known": bool(levels),
    }


def effective_yield(profile, ore_processing_skill_type_id):
    """
    The fraction of an ore's full mineral content actually received,
    after skills, implant and the station's tax. Can exceed 1.0 in a
    rigged null-sec structure, which is correct -- the "base rate" there
    is above 100% before skills.
    """
    op_level = profile["skill_levels"].get(ore_processing_skill_type_id, 0) \
        if ore_processing_skill_type_id else 0
    gross = (profile["base_rate"]
             * (1 + REPROCESSING_BONUS_PER_LEVEL * profile["reprocessing"])
             * (1 + REPROCESSING_EFFICIENCY_BONUS_PER_LEVEL * profile["reprocessing_efficiency"])
             * (1 + ORE_PROCESSING_BONUS_PER_LEVEL * op_level)
             * (1 + profile["implant_bonus"]))
    return gross * (1 - profile["tax_rate"])


def load_ores(cur, mineral_type_ids=None, compressed_only=False):
    """
    [{type_id, name, portion_size, volume, is_compressed, skill_type_id,
      materials {mineral_type_id: qty_per_portion}}]

    mineral_type_ids, if given, keeps only ores that yield at least one
    of them -- there is no point pricing Mercoxit for a build that needs
    Tritanium.
    """
    cur.execute("""
        SELECT o.type_id, o.name, o.portion_size, o.volume, o.is_compressed,
               o.reprocessing_skill_type_id
        FROM sde_ores o
    """)
    ores = {r[0]: {"type_id": r[0], "name": r[1], "portion_size": r[2], "volume": r[3],
                   "is_compressed": bool(r[4]), "skill_type_id": r[5], "materials": {}}
            for r in cur.fetchall()}
    if not ores:
        return []
    cur.execute("SELECT type_id, material_type_id, quantity FROM sde_type_materials")
    for type_id, material_type_id, quantity in cur.fetchall():
        ore = ores.get(type_id)
        if ore is not None:
            ore["materials"][material_type_id] = quantity

    wanted = set(mineral_type_ids) if mineral_type_ids else None
    out = []
    for ore in ores.values():
        if not ore["materials"]:
            continue
        if compressed_only and not ore["is_compressed"]:
            continue
        if wanted is not None and not (wanted & set(ore["materials"])):
            continue
        out.append(ore)
    return out


def refine_portions(ore, portions, profile):
    """
    {mineral_type_id: units received} from refining `portions` portions
    of `ore`. Floored per mineral, as the game does -- a fractional unit
    of Tritanium is not a thing.
    """
    rate = effective_yield(profile, ore["skill_type_id"])
    return {mineral: int(math.floor(qty * portions * rate))
            for mineral, qty in ore["materials"].items()}


def _portion_yield(ore, profile):
    """Units of each mineral from ONE portion, as a float (no flooring).

    Unfloored on purpose: this is what the solver plans against, and
    flooring per portion would compound the rounding loss across a
    thousand portions. The final answer is re-floored by refine_portions
    against the whole quantity, which is what the game actually does.
    """
    rate = effective_yield(profile, ore["skill_type_id"])
    return {mineral: qty * rate for mineral, qty in ore["materials"].items()}



def _solve_covering_lp(needs, columns, costs, max_iterations=20000):
    """
    Minimise cost subject to covering every mineral, ignoring the fact
    that portions are whole numbers: min c.x where A.x >= b, x >= 0.

    A two-phase simplex, written out here rather than imported, because
    the app ships as a PyInstaller build and adding scipy to it for one
    feature is a real cost. It is small: the constraint count is the
    number of distinct minerals a build needs (eight at the very most),
    so the tableau is tiny no matter how many ores are on offer.

    WHY AN LP AT ALL, rather than the greedy this started as: on
    realistic quantities a greedy pass plus a pair search came out 17%
    over the true optimum, and at the size of a real build that is
    millions of ISK of ore bought for no reason. The LP relaxation is
    what makes the answer trustworthy; rounding each ore up afterwards
    costs well under a percent when the numbers are in the hundreds of
    thousands, which is exactly the case this is for.

    `needs` is [b_0 ... b_m-1], `columns` is one list per variable of its
    yield against each mineral in the same order, `costs` the price of
    one portion of each. Returns a list of x values, or None if no
    combination of the given columns can cover the needs at all.
    """
    rows = len(needs)
    n = len(columns)
    if rows == 0 or n == 0:
        return None

    # Standard form: A.x - s + a = b, with surplus s and artificial a.
    # Columns are ordered [structural | surplus | artificial].
    total = n + rows + rows
    tableau = []
    for i in range(rows):
        row = [0.0] * (total + 1)
        for j in range(n):
            row[j] = float(columns[j][i])
        row[n + i] = -1.0
        row[n + rows + i] = 1.0
        row[total] = float(needs[i])
        tableau.append(row)

    basis = [n + rows + i for i in range(rows)]

    def pivot(pivot_row, pivot_col, objective):
        pv = tableau[pivot_row][pivot_col]
        tableau[pivot_row] = [v / pv for v in tableau[pivot_row]]
        for r in range(rows):
            if r == pivot_row:
                continue
            factor = tableau[r][pivot_col]
            if factor:
                tableau[r] = [a - factor * b for a, b in zip(tableau[r], tableau[pivot_row])]
        factor = objective[pivot_col]
        if factor:
            for c in range(total + 1):
                objective[c] -= factor * tableau[pivot_row][c]
        basis[pivot_row] = pivot_col

    def run(objective, allowed, iterations):
        """Primal simplex. Dantzig's rule, falling back to Bland's once
        it has run long enough to suspect cycling on a degenerate
        vertex -- Bland's rule terminates but picks poorly, so it is the
        safety net rather than the default."""
        for step in range(iterations):
            use_bland = step > 4 * (rows + n)
            entering = -1
            if use_bland:
                for c in allowed:
                    if objective[c] < -1e-9:
                        entering = c
                        break
            else:
                best = -1e-9
                for c in allowed:
                    if objective[c] < best:
                        best, entering = objective[c], c
            if entering < 0:
                return True
            leaving, best_ratio = -1, None
            for r in range(rows):
                if tableau[r][entering] > 1e-9:
                    ratio = tableau[r][total] / tableau[r][entering]
                    if best_ratio is None or ratio < best_ratio - 1e-12 or (
                            abs(ratio - best_ratio) <= 1e-12 and basis[r] < basis[leaving]):
                        leaving, best_ratio = r, ratio
            if leaving < 0:
                return True          # unbounded; cannot happen for a covering LP
            pivot(leaving, entering, objective)
        return False

    # Phase 1: drive the artificial variables to zero.
    phase1 = [0.0] * (total + 1)
    for c in range(n + rows, total):
        phase1[c] = 1.0
    for r in range(rows):
        for c in range(total + 1):
            phase1[c] -= tableau[r][c]
    run(phase1, list(range(n + rows)), max_iterations)
    if -phase1[total] > 1e-6:
        return None                  # infeasible: some mineral no ore provides

    # Drive any artificial still in the basis out of it, so phase 2 never
    # pivots one back in.
    for r in range(rows):
        if basis[r] >= n + rows:
            for c in range(n + rows):
                if abs(tableau[r][c]) > 1e-9:
                    pivot(r, c, phase1)
                    break

    # Phase 2: the real objective.
    phase2 = [0.0] * (total + 1)
    for j in range(n):
        phase2[j] = float(costs[j])
    for r in range(rows):
        if basis[r] < n:
            factor = phase2[basis[r]]
            if factor:
                for c in range(total + 1):
                    phase2[c] -= factor * tableau[r][c]
    run(phase2, list(range(n + rows)), max_iterations)

    x = [0.0] * n
    for r in range(rows):
        if basis[r] < n:
            x[basis[r]] = max(0.0, tableau[r][total])
    return x

def _candidate_ores(target, yields, per_mineral=6):
    """
    Narrow a few hundred ores down to the ones that could plausibly be in
    the answer: the cheapest handful per unit of each mineral actually
    needed. Everything else is dominated for every constraint at once,
    and keeping them only makes the pair search quadratically slower.
    """
    keep = set()
    for mineral in target:
        ranked = sorted(
            (price / per_portion[mineral], ore_type_id)
            for ore_type_id, (_ore, per_portion, price) in yields.items()
            if per_portion.get(mineral, 0) > 0
        )
        keep.update(ore_type_id for _ratio, ore_type_id in ranked[:per_mineral])
    return sorted(keep)


def _portions_needed(target, per_portion):
    """Portions of ONE ore to cover everything, or None if it can't."""
    counts = [0]
    for mineral, qty in target.items():
        per = per_portion.get(mineral, 0)
        if per <= 0:
            return None
        counts.append(math.ceil(qty / per))
    return max(counts)


def _cover_with_second(target, per_a, count_a, per_b):
    """Portions of ore B needed once `count_a` of A is bought, or None."""
    counts = [0]
    for mineral, qty in target.items():
        short = qty - per_a.get(mineral, 0) * count_a
        if short <= 1e-9:
            continue
        per = per_b.get(mineral, 0)
        if per <= 0:
            return None
        counts.append(math.ceil(short / per))
    return max(counts)


def _pair_breakpoints(target, per_a, per_b):
    """
    The only values of count_a worth testing for a two-ore mix.

    Between the points where the BINDING mineral changes, the total cost
    is linear in count_a, so its minimum over that stretch sits at an
    end. The ends are: zero, the count where each mineral stops needing
    any B at all, and the crossings where two minerals swap over for
    which needs the most B. Testing those (and their immediate
    neighbours, for integer rounding) finds the integer optimum without
    walking every count from 0 to tens of thousands.
    """
    marks = {0}
    minerals = [m for m in target if per_a.get(m, 0) > 0 or per_b.get(m, 0) > 0]
    for mineral in minerals:
        ya = per_a.get(mineral, 0)
        if ya > 0:
            marks.add(math.ceil(target[mineral] / ya))
    for i, m_i in enumerate(minerals):
        for m_j in minerals[i + 1:]:
            ya_i, yb_i = per_a.get(m_i, 0), per_b.get(m_i, 0)
            ya_j, yb_j = per_a.get(m_j, 0), per_b.get(m_j, 0)
            denominator = ya_i * yb_j - ya_j * yb_i
            if abs(denominator) < 1e-12:
                continue
            crossing = (target[m_i] * yb_j - target[m_j] * yb_i) / denominator
            if crossing > 0:
                marks.add(int(crossing))
    out = set()
    for mark in marks:
        for delta in (-1, 0, 1):
            value = mark + delta
            if value >= 0:
                out.add(value)
    return sorted(out)


def solve_ore_mix(requirements, ores, portion_prices, profile, max_iterations=4000):
    """
    Which ore to buy, in whole portions, to cover `requirements`
    ({mineral_type_id: units}) for the least ISK.

    `portion_prices` is {ore_type_id: cost of one portion}, already
    walked down the real order book by the caller -- an ore with no
    price (nothing on the market at that hub) is simply not a candidate.

    Returns {"portions": {ore_type_id: n}, "cost", "produced",
             "surplus", "uncovered", "short_after_rounding"} -- or None
    if nothing can be covered at all. `uncovered` is non-empty when no
    available ore yields some required mineral; the caller has to say so
    rather than present a mix that silently doesn't finish the job.

    HOW. This is an integer covering problem, and the app is packaged
    with PyInstaller, so pulling in an LP solver would be a real cost in
    the maintainer's build for one feature. Instead: narrow to the cheapest few
    ores per mineral, solve every one- and two-ore mix over that set
    properly (see _pair_breakpoints -- not by scanning every count), run
    a greedy pass as well so mixes needing three or more ores are still
    found, take whichever is cheapest, then prune. A first draft that
    was greedy alone came out 21% over the optimum on a random case,
    which is why the pair search exists; test_ore_shopping.py checks the
    result against brute force rather than taking any of this on trust.

    Surplus is reported, never subtracted from the objective. Ore is
    frequently worth less than the minerals inside it, so "minimise cost
    minus the value of everything I get back" is unbounded -- it would
    recommend buying ore forever. The maintainer reuses his surplus ("I should
    always eventually be using up any surpluses for future production"),
    so the caller values it separately and shows it as a second number.
    """
    need = {m: q for m, q in requirements.items() if q > 0}
    if not need:
        return None

    yields = {}
    for ore in ores:
        price = portion_prices.get(ore["type_id"])
        if price is None or price <= 0:
            continue
        per_portion = {m: v for m, v in _portion_yield(ore, profile).items() if v > 0}
        if not (set(per_portion) & set(need)):
            continue
        yields[ore["type_id"]] = (ore, per_portion, price)
    if not yields:
        return None

    coverable = set()
    for _ore, per_portion, _price in yields.values():
        coverable |= set(per_portion)
    uncovered = {m: q for m, q in need.items() if m not in coverable}
    target = {m: q for m, q in need.items() if m in coverable}
    if not target:
        return {"portions": {}, "cost": 0.0, "produced": {}, "surplus": {},
                "uncovered": uncovered, "short_after_rounding": {}}

    def cost_of(portion_counts):
        return sum(yields[o][2] * n for o, n in portion_counts.items() if n > 0)

    def planned_output(portion_counts):
        out = {}
        for ore_type_id, count in portion_counts.items():
            if count <= 0:
                continue
            for mineral, per in yields[ore_type_id][1].items():
                out[mineral] = out.get(mineral, 0) + per * count
        return out

    def covers(portion_counts):
        out = planned_output(portion_counts)
        return all(out.get(m, 0) + 1e-9 >= q for m, q in target.items())

    best, best_cost = None, None

    def consider(portion_counts):
        nonlocal best, best_cost
        trimmed = {o: n for o, n in portion_counts.items() if n > 0}
        if not covers(trimmed):
            return
        total = cost_of(trimmed)
        if best_cost is None or total < best_cost - 1e-9:
            best, best_cost = trimmed, total

    candidates = _candidate_ores(target, yields)
    mineral_order = sorted(target)
    needs_vector = [target[m] for m in mineral_order]

    # The main answer: solve the relaxed problem exactly, then round each
    # ore up to a whole portion. On the quantities a real build needs,
    # rounding costs a fraction of a percent, and the relaxation is what
    # makes the mix trustworthy -- see _solve_covering_lp for what the
    # greedy it replaced was costing.
    lp_ore_ids = sorted(yields)
    lp_columns = [[yields[o][1].get(m, 0.0) for m in mineral_order] for o in lp_ore_ids]
    lp_costs = [yields[o][2] for o in lp_ore_ids]
    relaxed = _solve_covering_lp(needs_vector, lp_columns, lp_costs)
    if relaxed is not None:
        consider({lp_ore_ids[j]: math.ceil(x - 1e-9)
                  for j, x in enumerate(relaxed) if x > 1e-9})

    # One ore on its own, and two together, solved over whole portions.
    # The relaxation ignores integrality, which only matters when the
    # quantities are small -- a build needing 300 Tritanium, not 300,000
    # -- and these two searches are exact there.
    for ore_type_id in candidates:
        _ore, per_portion, _price = yields[ore_type_id]
        count = _portions_needed(target, per_portion)
        if count is not None:
            consider({ore_type_id: count})

    for i, a in enumerate(candidates):
        per_a = yields[a][1]
        for b in candidates[i + 1:]:
            per_b = yields[b][1]
            for count_a in _pair_breakpoints(target, per_a, per_b):
                count_b = _cover_with_second(target, per_a, count_a, per_b)
                if count_b is None:
                    continue
                consider({a: count_a, b: count_b})

    # Greedy as a third opinion: cheap, and occasionally beats a rounded
    # LP vertex on a small, lumpy requirement.
    portions, remaining = {}, dict(target)
    for _ in range(max_iterations):
        if not any(v > 0 for v in remaining.values()):
            break
        pick, pick_ratio = None, None
        for ore_type_id, (_ore, per_portion, price) in yields.items():
            # Value a portion only by the shortfall it actually closes --
            # minerals already covered are surplus, and paying for them
            # is the mistake this whole function exists to avoid.
            useful = sum(min(per_portion.get(m, 0), short)
                         for m, short in remaining.items() if short > 0)
            if useful <= 0:
                continue
            ratio = price / useful
            if pick_ratio is None or ratio < pick_ratio:
                pick, pick_ratio = (ore_type_id, per_portion), ratio
        if pick is None:
            break
        ore_type_id, per_portion = pick
        steps = [math.ceil(short / per_portion[m])
                 for m, short in remaining.items()
                 if short > 0 and per_portion.get(m, 0) > 0]
        count = max(1, min(steps)) if steps else 1
        portions[ore_type_id] = portions.get(ore_type_id, 0) + count
        for mineral, per in per_portion.items():
            if mineral in remaining:
                remaining[mineral] -= per * count
    consider(portions)

    if best is None:
        return {"portions": {}, "cost": 0.0, "produced": {}, "surplus": {},
                "uncovered": {m: q for m, q in need.items()}, "short_after_rounding": {}}

    def pruned(portion_counts):
        """Drop every portion the mix turns out not to need. Each route
        above rounds up somewhere, and a later ore often covers what an
        earlier one was bought for."""
        trimmed = {o: n for o, n in portion_counts.items() if n > 0}
        improving = True
        while improving:
            improving = False
            for ore_type_id in sorted(trimmed, key=lambda o: -yields[o][2]):
                while trimmed.get(ore_type_id, 0) > 0:
                    trial = dict(trimmed)
                    trial[ore_type_id] -= 1
                    if not covers(trial):
                        break
                    trimmed = {o: n for o, n in trial.items() if n > 0}
                    improving = True
        return trimmed

    best = pruned(best)
    best_cost = cost_of(best)

    # Integer polish, only when the whole order is a handful of portions.
    #
    # Rounding the relaxed answer up is nearly free at build scale -- a
    # fraction of a percent when a job wants 300,000 Tritanium -- but on
    # a tiny requirement, where the whole mix is four or five portions,
    # one rounded-up portion IS the error, and the best integer answer
    # can use a different set of ores entirely. Measured against brute
    # force on small random cases, this takes the worst case from 12%
    # over the optimum to a fraction of that. It is skipped on large
    # orders, where it would cost time to find nothing.
    if sum(best.values()) <= SMALL_ORDER_PORTIONS:
        shortlist = list(candidates)
        for _round in range(4):
            round_start = best_cost
            for a in shortlist:
                for b in shortlist:
                    if b == a:
                        continue
                    for delta_a in (-2, -1, 1, 2):
                        for delta_b in (-2, -1, 1, 2, 3):
                            trial = dict(best)
                            trial[a] = trial.get(a, 0) + delta_a
                            trial[b] = trial.get(b, 0) + delta_b
                            if trial[a] < 0 or trial[b] < 0:
                                continue
                            trial = pruned(trial)
                            if not covers(trial):
                                continue
                            trial_cost = cost_of(trial)
                            if trial_cost < best_cost - 1e-9:
                                best, best_cost = trial, trial_cost
            if best_cost >= round_start - 1e-9:
                break

    portions = {o: n for o, n in best.items() if n > 0}

    produced = {}
    for ore_type_id, count in portions.items():
        ore = yields[ore_type_id][0]
        for mineral, qty in refine_portions(ore, count, profile).items():
            produced[mineral] = produced.get(mineral, 0) + qty

    surplus = {m: produced.get(m, 0) - need.get(m, 0) for m in set(produced) | set(need)}
    surplus = {m: q for m, q in surplus.items() if q > 0}
    # Re-floored against the real quantity, a mix the planner had exactly
    # covering a mineral can land a hair under. Report it rather than
    # rounding it away -- being 3 Tritanium short still stops a job.
    short_after_rounding = {m: q - produced.get(m, 0) for m, q in target.items()
                            if produced.get(m, 0) < q}

    return {
        "portions": portions,
        "cost": cost_of(portions),
        "produced": produced,
        "surplus": surplus,
        "uncovered": uncovered,
        "short_after_rounding": short_after_rounding,
    }
