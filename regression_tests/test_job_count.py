"""
Twelve 1-run copies is twelve jobs. One 12-run copy is one.

The maintainer, 2026-10-25: "One copy could have 200 runs on it and you could do
200 jobs from it. Some copies are only 1 run and can only do 1 job."

A job cannot span two copies, so the number of INSTALLS a batch costs
depends on how its runs are spread across the copies he holds -- and the
app had never looked at that spread, only at the total. See
JOB_COUNT_PLAN.md for the scoping, including why this counts the MINIMUM
and not what his free slots would let him run.

The arithmetic is a pure function over a list of integers, so it is
tested exhaustively here rather than through the database: every case
the maintainer named, plus the ones that decide whether the answer is honest --
an unknown ceiling, an original, and not enough blueprints to finish.

Case 7 drives the real tables underneath it, because a pure function
that nobody can feed is worth nothing.
"""
import tempfile
import time

import test_support
test_support.install_stubs()

from industry_calculator import job_count

print("=" * 72)
print("1. The case the maintainer named, both ways round")
print("=" * 72)

twelve_singles = job_count.minimum_jobs(12, [1] * 12, max_runs_per_job=300)
assert twelve_singles["jobs"] == 12, twelve_singles
assert twelve_singles["copies_used"] == 12, twelve_singles
assert twelve_singles["biggest_job"] == 1, twelve_singles

one_twelve = job_count.minimum_jobs(12, [12], max_runs_per_job=300)
assert one_twelve["jobs"] == 1, one_twelve
assert one_twelve["biggest_job"] == 12, one_twelve

assert sum([1] * 12) == sum([12]), "the two pools hold the SAME number of runs"
print("   12 runs across 12 copies -> 12 jobs")
print("   12 runs on one copy       ->  1 job   (same runs, same materials)")

print("=" * 72)
print("2. Biggest copies first, and that can't be beaten")
print("=" * 72)

mixed = job_count.minimum_jobs(12, [10, 5, 1, 1, 1], max_runs_per_job=300)
assert mixed["jobs"] == 2, (
    "10 + 5 covers 12, so two installs -- taking the small ones first would "
    "say five", mixed)
assert mixed["biggest_job"] == 10, mixed
print(f"   need 12 from [10, 5, 1, 1, 1] -> {mixed['jobs']} jobs")

# Greedy is optimal here, so no ordering of the same pool can do better.
# Checked by brute force rather than asserted, because "obviously
# optimal" is how an off-by-one survives review.
import itertools
POOL = [7, 5, 3, 2, 1]
for need in range(1, sum(POOL) + 1):
    best = None
    for size in range(1, len(POOL) + 1):
        if any(sum(combo) >= need for combo in itertools.combinations(POOL, size)):
            best = size
            break
    got = job_count.minimum_jobs(need, POOL)["jobs"]
    assert got == best, (need, got, best)
print(f"   brute-forced every target 1..{sum(POOL)} against {POOL}: always optimal")

print("=" * 72)
print("3. An original is unlimited, but a job still isn't")
print("=" * 72)

bpo = job_count.minimum_jobs(1000, [], has_unlimited=True, max_runs_per_job=300)
assert bpo["jobs"] == 4, (
    "1000 runs at 300 a job is four installs, not one -- the whole reason the "
    "cap had to be imported", bpo)
assert bpo["copies_used"] == 0 and bpo["short_by"] == 0, bpo
print(f"   1000 runs on a BPO capped at 300 -> {bpo['jobs']} jobs")

# An original beats any copy, because copies are capped at the same
# number -- so holding both can never need more jobs than the original
# alone.
both = job_count.minimum_jobs(1000, [1] * 50, has_unlimited=True, max_runs_per_job=300)
assert both["jobs"] == bpo["jobs"], (
    "fifty 1-run copies must not drag the answer up when an original is in "
    "hand", both)
print("   ...and 50 single-run copies alongside it change nothing")

print("=" * 72)
print("4. An unknown ceiling is reported, never guessed")
print("=" * 72)

unknown = job_count.minimum_jobs(1000, [], has_unlimited=True, max_runs_per_job=None)
assert unknown["jobs"] == 1, unknown
assert unknown["cap_known"] is False, unknown
assert "at least" in job_count.describe(unknown, 1000), (
    "with no cap imported the only honest phrasing is a floor. Printing a bare "
    "'1 job' for 1000 runs on an original is the exact under-report the cap "
    "exists to prevent", job_count.describe(unknown, 1000))
assert "at least" not in job_count.describe(bpo, 1000), (
    "and once the cap IS known, hedging a number that is now exact would be "
    "its own kind of lie", job_count.describe(bpo, 1000))
print(f"   cap unknown -> \"{job_count.describe(unknown, 1000)}\"")
print(f"   cap known   -> \"{job_count.describe(bpo, 1000)}\"")

print("=" * 72)
print("5. Not enough blueprints says so, instead of counting runs it can't do")
print("=" * 72)

short = job_count.minimum_jobs(100, [10, 10, 5])
assert short["jobs"] == 3, short
assert short["coverable"] == 25, short
assert short["short_by"] == 75, (
    "the gap is the point -- three jobs is what he can START, and quoting it "
    "without the 75 he has no blueprint for would read as a complete plan",
    short)
assert "75 short of blueprints" in job_count.describe(short, 100), (
    job_count.describe(short, 100))
print(f"   \"{job_count.describe(short, 100)}\"")

blocked = job_count.minimum_jobs(10, [])
assert blocked["jobs"] == 0 and blocked["blocked"], blocked
assert blocked["short_by"] == 10, blocked
print(f"   no free copy at all -> \"{job_count.describe(blocked, 10)}\"")

print("=" * 72)
print("6. A copy cannot exceed the cap, however many runs it claims")
print("=" * 72)

# The maintainer, 2026-10-26: he knows of no way for a copy to hold more runs than
# the cap. The clamp stays anyway -- it costs one comparison, and it is
# all that stands between a corner of the game neither of us is certain
# about and a silently wrong number.
oversized = job_count.minimum_jobs(400, [400], max_runs_per_job=300)
assert oversized["jobs"] == 1 and oversized["biggest_job"] == 300, (
    "a single copy is still a single job, but it cannot carry 400 runs through "
    "a 300-run ceiling -- so the runs it covers are capped too", oversized)
assert oversized["short_by"] == 100, oversized
print(f"   a 400-run copy under a 300 cap covers {oversized['coverable']}, "
      f"{oversized['short_by']} short")

print("=" * 72)
print("7. ...and it reads real blueprints, in-use copies excluded")
print("=" * 72)

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

STATION, CHAR, BP = 60003760, 1001, 2200
conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (STATION,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
conn.execute("INSERT INTO items (type_id, name) VALUES (?, 'Widget II Blueprint')", (BP,))
conn.execute("INSERT INTO sde_blueprints (blueprint_type_id, max_production_limit) "
             "VALUES (?, 300)", (BP,))
# Four copies at the same ME: 6, 4, 2 runs free, and a 10-run one that
# is sitting in a job right now.
for item_id, runs in ((5001, 6), (5002, 4), (5003, 2), (5004, 10)):
    conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
                 "location_id, quantity, material_efficiency, time_efficiency, runs) "
                 "VALUES (?, ?, ?, ?, -2, 10, 20, ?)", (item_id, CHAR, BP, STATION, runs))
# A fifth copy at a DIFFERENT ME -- its runs are priced against
# different materials, so a list quoted at ME 10 must not count them.
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
             "location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (5005, ?, ?, ?, -2, 0, 0, 99)", (CHAR, BP, STATION))
conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
             "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
             "start_date, end_date, facility_id, cost) "
             "VALUES (88001, ?, 1, ?, 5004, ?, 10, 'active', "
             "'2026-10-25T10:00:00Z', '2026-10-27T10:00:00Z', ?, 1.0)",
             (CHAR, BP, BP, STATION))
conn.commit()
conn.close()

from industry_calculator import blueprints as _blueprints

conn = db.get_connection()
cur = conn.cursor()
assert _blueprints.max_runs_per_job(cur, BP) == 300, "the cap comes out of sde_blueprints"

runs, has_unlimited = _blueprints.free_copy_runs(cur, BP, material_efficiency=10)
assert sorted(runs) == [2, 4, 6], (
    "the 10-run copy is installed in a job and cannot start another; the 99-run "
    "copy is at a different ME, whose materials this batch isn't priced for",
    runs)
assert has_unlimited is False, "he owns no original of this blueprint"

plan = _blueprints.job_plan(cur, BP, 10, material_efficiency=10)
conn.close()
assert plan["jobs"] == 2, ("6 + 4 covers 10", plan)
assert plan["free_copies"] == 3 and plan["max_runs_per_job"] == 300, plan
assert plan["short_by"] == 0, plan
print(f"   free copies {sorted(runs)} (busy and wrong-ME ones excluded)")
print(f"   10 runs -> \"{job_count.describe(plan, 10)}\"")

print()
print("ALL CASES PASSED")
