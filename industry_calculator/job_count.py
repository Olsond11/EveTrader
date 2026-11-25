"""
job_count.py -- "how many separate jobs is that, really?"

the maintainer, 2026-10-25: "One copy could have 200 runs on it and you could do
200 jobs from it. Some copies are only 1 run and can only do 1 job."

A job cannot span two blueprint copies. So twelve 1-run copies is twelve
installs, twelve deliveries and twelve slot-days, while one 12-run copy
is one job -- and until now the app added runs up and treated those two
situations as identical. It would tell him to make 120 units without
mentioning that doing so meant forty trips to the industry window.

See JOB_COUNT_PLAN.md for the scoping this came from, including the two
decisions it rests on:

  * This counts the MINIMUM number of jobs, not the number he would run
    given his free slots. The floor is the number that is never wrong,
    and it is what he asked about.
  * It was written as a label only, on the stated assumption that
    material quantities are "identical however the runs are split".
    THAT ASSUMPTION WAS WRONG, and job_run_split below exists because
    of it. CCP's ME formula -- max(runs, ceil(round(runs * base *
    modifier, 2))) -- is applied PER JOB, so each job rounds up
    separately. Ten 1-run jobs of a 3-per-run material at ME 10 need 30
    units; one 10-run job needs 27. The shopping list priced the single
    big job and came up short every time the work was actually split
    (the maintainer, 2026-11-23: "constantly coming up short a few items when
    I am doing multiple runs"). Install cost and restock lead time are
    still untouched by this.

WHAT THE CEILING IS, AND WHY IT CAN BE UNKNOWN

`max_runs_per_job` is the blueprint's own max_production_limit: the most
runs a single job can take, and also the most runs a single copy can be
made with. It lives in sde_blueprints, which sde_import.py only started
populating on 2026-10-26, so on a database that hasn't been re-imported
since it is simply absent. Absent is reported as absent -- cap_known is
False and the answer says "at least" -- rather than being guessed at,
because the natural guess (no limit) turns a 40-job batch on an original
into "1 job".
"""


def minimum_jobs(runs_needed, copy_runs, has_unlimited=False, max_runs_per_job=None):
    """
    The fewest jobs `runs_needed` runs can be done in.

    copy_runs      runs remaining on each FREE copy (one entry per copy;
                   copies installed in a job belong to the caller to
                   filter out).
    has_unlimited  he owns an original, or a copy with unlimited runs --
                   a source that can be run again and again.
    max_runs_per_job  the blueprint's cap, or None when it isn't known.

    Returns {"jobs", "copies_used", "biggest_job", "coverable",
             "short_by", "cap_known", "blocked"}.

    THE ARITHMETIC. Largest copies first, counting one job per copy used,
    until the runs are covered. Each copy used costs exactly one job
    whether you consume all of it or part of it, so taking the biggest
    first can never be beaten -- there is no cleverer packing to find
    later, which is worth saying because it means this function is
    finished rather than provisional.

    An original short-circuits all of that: its per-job capacity is the
    cap, and every copy is capped at the same number, so an original is
    always at least as good as any copy. With one in hand the answer is
    simply ceil(runs / cap) and the copies don't enter into it.

    `short_by` is the honest half of the answer. When the free copies
    can't cover the work, `jobs` is what he can start NOW and `short_by`
    is what would still be left -- rather than a job count for runs he
    has no blueprint for.
    """
    cap = max_runs_per_job if (max_runs_per_job or 0) > 0 else None
    runs_needed = max(0, int(runs_needed or 0))
    if runs_needed == 0:
        return {"jobs": 0, "copies_used": 0, "biggest_job": 0, "coverable": 0,
                "short_by": 0, "cap_known": cap is not None, "blocked": None}

    if has_unlimited:
        # No ceiling known means no way to say it takes more than one.
        # Flagged rather than asserted -- see the module docstring.
        jobs = 1 if cap is None else -(-runs_needed // cap)
        return {
            "jobs": jobs,
            "copies_used": 0,
            "biggest_job": runs_needed if cap is None else min(runs_needed, cap),
            "coverable": runs_needed,
            "short_by": 0,
            "cap_known": cap is not None,
            "blocked": None,
        }

    capacities = sorted((min(r, cap) if cap else r)
                        for r in copy_runs if (r or 0) > 0)
    capacities.reverse()
    if not capacities:
        return {"jobs": 0, "copies_used": 0, "biggest_job": 0, "coverable": 0,
                "short_by": runs_needed, "cap_known": cap is not None,
                "blocked": "no free copy to run this on"}

    covered = 0
    used = 0
    for capacity in capacities:
        if covered >= runs_needed:
            break
        covered += capacity
        used += 1

    coverable = min(covered, runs_needed) if covered >= runs_needed else covered
    # When every copy being used is the same size -- which is the normal
    # shape of a pile of invented copies -- "25 jobs, 1 run each" says it
    # better than "25 jobs across 25 copies, biggest 1 run", where the
    # "biggest" is noise because they are all the same.
    used_capacities = capacities[:used]
    uniform = (used_capacities[0]
               if used_capacities and len(set(used_capacities)) == 1 else None)
    return {
        "jobs": used,
        "copies_used": used,
        "biggest_job": capacities[0],
        "uniform_runs": uniform,
        "coverable": coverable,
        "short_by": max(0, runs_needed - covered),
        "cap_known": cap is not None,
        "blocked": None,
    }


def job_run_split(runs_needed, copy_runs, has_unlimited=False,
                  max_runs_per_job=None):
    """
    The per-job run counts, e.g. [10, 10, 3] for 23 runs against a cap
    of 10 -- not just how many jobs, but how big each one is.

    minimum_jobs answers "how many trips to the industry window". This
    answers "what will those jobs actually consume", which is a
    different question because CCP applies the ME formula per job: the
    rounding happens once per entry in this list, so [10, 10, 3] and a
    single [23] do not cost the same materials. See the module
    docstring for the shortfall that taught us this.

    Same greedy packing as minimum_jobs -- biggest copies first, one job
    per copy used -- so the two agree on the count. They are kept
    honest by a test that compares them across a range of inputs rather
    than by sharing a code path, since minimum_jobs reports on
    capacities (biggest_job, uniform_runs) while this reports on what is
    actually allocated.

    Runs beyond what the free copies can cover are still included,
    chunked by the cap: the shopping list deliberately prices the whole
    requested quantity rather than silently truncating to what is
    runnable today (see get_shopping_list's note on
    runs_exceed_available). Pricing fewer runs than the user asked for
    would be a quieter version of the very bug this fixes.
    """
    cap = max_runs_per_job if (max_runs_per_job or 0) > 0 else None
    runs_needed = max(0, int(runs_needed or 0))
    if runs_needed == 0:
        return []

    def chunk(total):
        if not cap:
            return [total]
        full, rest = divmod(total, cap)
        return [cap] * full + ([rest] if rest else [])

    if has_unlimited:
        return chunk(runs_needed)

    capacities = sorted((min(r, cap) if cap else r)
                        for r in copy_runs if (r or 0) > 0)
    capacities.reverse()

    split, remaining = [], runs_needed
    for capacity in capacities:
        if remaining <= 0:
            break
        take = min(capacity, remaining)
        split.append(take)
        remaining -= take

    if remaining > 0:
        # No free copy left for these, but they were asked for, so they
        # are priced. Chunked by the cap because that is the most
        # favourable shape they could possibly be run in -- anything
        # else would need MORE material, never less, so this stays a
        # floor rather than an overstatement.
        split.extend(chunk(remaining))
    return split


def describe(result, runs_needed):
    """
    One phrase for a UI that has already said how many runs it wants.

    Deliberately says "at least" whenever the cap is unknown: the number
    is a floor in that case, and a floor presented as a count is how an
    estimate gets quoted back as a fact.
    """
    if not result or result.get("jobs") is None:
        return ""
    if result.get("blocked"):
        return result["blocked"]
    jobs = result["jobs"]
    short_by = result.get("short_by") or 0

    if jobs == 0:
        return "nothing to start"
    lead = "at least " if not result.get("cap_known") else ""
    phrase = f"{lead}{jobs} job" + ("" if jobs == 1 else "s")
    uniform = result.get("uniform_runs")
    if result.get("copies_used"):
        copies = result["copies_used"]
        if jobs > 1 and uniform:
            # Every copy the same size: one number says it all, and the
            # job count already equals the copy count here.
            phrase += f", {uniform} run" + ("" if uniform == 1 else "s") + " each"
        else:
            phrase += f" across {copies} cop" + ("y" if copies == 1 else "ies")
            if jobs > 1 and result.get("biggest_job"):
                biggest = result["biggest_job"]
                phrase += f", biggest {biggest} run" + ("" if biggest == 1 else "s")
    if short_by:
        phrase += (f" -- covers {result['coverable']} of {runs_needed} runs, "
                   f"{short_by} short of blueprints")
    return phrase
