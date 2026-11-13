# Minimum Job Count From Actual Copies -- Scoping

Status: **scoped only, nothing built.** Written 2026-10-26 at the maintainer's
request ("Scope it out first") before any code is touched. Every claim
about the current code below was read out of the files named; the one
claim about EVE Ref's data was checked against the live API.

## The problem, as the maintainer put it

> "One copy could have 200 runs on it and you could do 200 jobs from it.
> Some copies are only 1 run and can only do 1 job."

A job cannot span two blueprint copies. So twelve 1-run copies is twelve
separate jobs -- twelve installs, twelve deliveries, twelve slot-days --
while one 12-run copy is one job. The app treats those two situations as
identical, because it only ever adds runs up.

The practical cost: the Build Plan can tell him to make 120 units
without mentioning that doing so means forty trips to the industry
window, and the Opportunities table can call something profitable when
the profit is spread across a morning of clicking.

## What the app does today

* `build_plan.expand_steps` sizes a manufacturing step as
  `runs_needed = ceil(units / per_run)` and stores it under the key
  `"jobs"` (build_plan.py). **That key is a misnomer** -- it holds runs
  for manufacturing, copies for copying, and attempts for invention.
  Nothing renders it directly; its only consumer is `_step_materials`,
  which correctly treats it as a run count, and the UI shows the prose
  `step["detail"]` instead. So the name is wrong but nothing is
  *computed* wrong because of it.
* `build_plan._owned_blueprint` returns `(originals, total_bpc_runs)` --
  the per-copy distribution is summed away and lost.
* `industry_calculator.opportunities._pooled_bpc_runs` returns
  `(total_runs, copy_count)` and already excludes copies installed in a
  job. It is the closest thing to the data this needs, and it still
  discards the shape: 6 runs across 6 copies and 6 runs across 1 copy
  come back identically except for the count.
* `industry_calculator.blueprints.get_blueprint_item_ids_in_use` already
  answers "which copies are busy right now", so "copies free to start a
  job" is computable today.

In short: the app knows how many runs and how many copies, and has never
needed to know how those runs are *spread* across those copies. That
spread is the whole feature.

## The rule, and the arithmetic

For a required `N` runs, with free copies holding `r1 >= r2 >= ... >= rk`
runs each, and a per-job ceiling `L`:

    minimum jobs = the smallest m where sum of the m largest min(ri, L) >= N

Largest copies first, because each copy used costs exactly one job
whether you use all of it or part of it. It is a greedy choice and it is
provably optimal here -- there is no cleverer packing, which is worth
saying because it means this never needs revisiting.

Three things fall out that the app can say and currently can't:

1. **"You can't start this at all right now."** Every copy is in a job,
   or the copies you hold total fewer runs than the plan wants.
2. **"This is one job"** vs **"this is twelve."**
3. **"The biggest single job you can install is 10 runs"** -- which is
   what he actually needs to know when he sits down at the industry
   window.

## The data gap: `max_production_limit`

`L` above is the blueprint's own per-job run cap. **The app does not
store it.** There is no column for it anywhere in `Schema.sql`, and no
code reads one.

It is available: `sde_import.py` already fetches each blueprint from
`https://ref-data.everef.net/blueprints/{type_id}`, and that response
carries `max_production_limit` as a top-level field -- its own docstring
documents the field, and the importer then ignores it. Verified against
the live API while writing this: blueprint 681 returns
`"max_production_limit": 300`.

So importing it is a small, well-understood change (one column, one
migration, two lines in the importer, one re-run of
`python sde_import.py`). Its first use is the **BPO** case: a BPO has no
run limit of its own, so without `L` the honest answer for a BPO is "one
job" -- which is wrong for any batch bigger than the cap, and wrong in
the direction that under-reports work. (It turns out to have a second
use as well -- see the copying note below.)

**Settled (the maintainer, 2026-10-26):** he knows of no way for a BPC to carry
more runs than the cap, so in practice `L` only ever binds on originals.
`min(ri, L)` stays in the formula anyway -- it costs one comparison and
it is the only thing standing between us and a silently wrong number if
either of us is wrong about a corner of the game.

He added the two things that actually set the shape of the copy pool,
and they are different mechanisms for the two kinds of copy:

* **Invented (T2) copies: decryptors.** A decryptor changes how many
  runs the invented copy carries. The app already holds the table
  (`industry_calculator/constants.py`, `run_modifier` +0 to +9, Process
  at +0 through Augmentation at +9). Base invented runs plus the best
  decryptor is still far under a module blueprint's cap, so this never
  collides with `L`.
* **Plain (T1) copies: the run count is chosen when the copy job is
  installed.** the maintainer, 2026-10-26: *"there is no way to add more runs to
  just a regular copy. but some you can adjust the number from 1 to any
  number up to that copies max."* Nothing can be added afterwards --
  the runs a copy carries were decided by whoever made it.

That second one is worth more than it looks. It means the ceiling `L`
this plan wants imported is used in **two** places, not one: the most
runs a single manufacturing job can take, and the most runs a single
copy can be made with. It also means the uneven pool is partly his own
doing -- ten 1-run copies and one 10-run copy are the same copy job with
a different number typed into it, and only one of them costs ten
installs later.

## Copies he has vs copies he doesn't yet

These are two different kinds of answer and the UI should not pretend
otherwise.

* **Copies he already owns: exact.** ESI reports each copy's real
  remaining `runs` in `character_blueprints` / `corporation_blueprints`,
  whatever decryptor made it or whatever run count was typed into the
  copy job. Nothing can change those runs now, so the job count for work
  he can start today is a fact, not an estimate.
* **Copies that don't exist yet: a projection.** When a Build Plan line
  says "invent 6 copies", the job count of the manufacturing step that
  follows depends on how many runs those copies will carry -- and
  `expand_steps` currently asks `get_invention_probability` with **no
  decryptor**, so it projects the plain, unmodified run count.

That makes the decryptor a genuine lever on job count rather than a
footnote: inventing with Augmentation (+9 runs) instead of bare can turn
ten jobs into four for the same output, at a worse success chance and a
worse ME. The app knows every number needed to say that.

It is still out of scope here -- it is a *recommendation* feature, not a
counting one, and `INDUSTRY_PLAN.md` already records that decryptors
aren't tracked per copy. Worth writing down because once job count
exists, "which decryptor would cost me fewest installs" becomes a
question the app is one short step from answering.

## Three decisions for the maintainer

**1. Minimum jobs, or jobs you'd actually run?**

The arithmetic above gives the *floor*: the fewest jobs the work could
possibly take. That is not always the number he wants. With four free
manufacturing slots and twelve 1-run copies, the useful answer may be
"twelve jobs, three slot-rounds" rather than "twelve jobs". The app
already has a job-slot concept (`get_job_slot_status`), so the richer
answer is reachable -- but it is a bigger feature and a noisier label.

*Recommendation: ship the floor first.* It is the number that is never
wrong, it needs no slot modelling, and it already tells him the thing he
asked about.

**2. Does this change any number, or only labels?**

Phases 1-2 below are purely additive: a new sentence on steps and rows,
with no existing figure altered. Phase 3 would let job count feed
`restock.lead_time_days`, which currently sums the median duration of
*one pass* of the chain. Twelve sequential jobs genuinely take longer
than one, so the current lead time under-states -- but jobs also run in
parallel across slots, so naively multiplying would over-state, and
lead time feeds the restock trigger that was only just made useful.

*Recommendation: treat phase 3 as a separate decision after phases 1-2
have been looked at on real data.* Getting it wrong makes the
running-low panel worse, and that panel took most of a session to get
right.

**3. Rename `"jobs"` to `"runs"` while we're in here?**

The key is a misnomer and this feature adds a genuine job count beside
it, so leaving both named `jobs` is asking for exactly the confusion
that produced my "understated by a factor of twelve" mistake on
2026-10-25. The rename touches 4 producers, 1 consumer and 3 test files,
and nothing in a template.

*Recommendation: yes, as part of phase 1, in its own commit so it can be
reverted separately.*

## Where it would surface

**Build Plan, on each step** (`templates/build_plan.html`, the
`step.detail` line):

> Manufacture — 120 runs x 1 = 120 units · **at least 12 jobs** across 12
> copies, biggest single job 10 runs

**Opportunities / shopping list**, where "6 runs across 6 copies" is
already shown: add the job count and, more usefully, the blocked case --
*"every copy is in a job right now"* -- which today reports as plain `0`.

**Nowhere else.** The committed-materials figure, the shopping list
quantities and the install-cost estimate are all per-run and do not
change with job count. Worth stating so the blast radius is clear.

## What this must not break

* **Material quantities.** Splitting 120 runs across 12 jobs consumes the
  same materials as one 120-run job (ME applies per run, and the app
  already computes it that way). If a phase-1 change moves any shopping
  list total, it is a bug, and the existing tests should catch it.
* **The restock trigger.** See decision 2.
* **The in-flight subtraction.** `_invention_in_flight` and `_in_flight`
  count *runs/attempts* already underway. A job count must sit beside
  those numbers, never replace them -- subtracting jobs from runs is the
  unit confusion the rename is meant to prevent.

## Suggested phase order

| Phase | What | Size | Risk |
|---|---|---|---|
| 0 | Store `max_production_limit`: column, migration, importer, re-run | small | low -- additive column |
| 1 | `job_plan(blueprint, runs_needed)` -> `{min_jobs, copies_used, biggest_job, blocked_reason}`, plus the `jobs`->`runs` rename | medium | low -- pure function, heavily testable |
| 2 | Surface it on Build Plan steps and the Opportunities/shopping-list rows | small | low -- labels only |
| 3 | Feed job count into lead time / restock | medium | **high** -- changes the restock trigger |

Phase 1 is the real work and it is mostly a pure function over a list of
integers, which means it can be tested exhaustively against hand-worked
cases (one 200-run copy; twelve 1-run copies; a BPO with a 300 cap; every
copy busy; a mixed bag) without touching the database at all.

Phases 0-2 together are a session's work. Phase 3 should not be started
in the same session.

**Status 2026-10-26:** phases 0, 1 and the Build Plan half of phase 2
are shipped. The Opportunities half (a job count on those rows and on
the shopping list heading) was offered and **declined** -- the maintainer: "leave
it". The blocked case that made it look worth doing is already covered
there by the in-use work, which greys the row and says "3 copies in a
job, first free <date>"; what was left was one more number on an
already-dense table for a choice he makes from blueprints he knows.
Don't re-propose it without a reason that isn't "it would be
consistent".

## Open questions to settle before implementation

1. Floor, or slot-aware? (decision 1 -- my recommendation: floor)
2. Phase 3 at all? (decision 2 -- my recommendation: decide later)
3. ~~Can a BPC exceed `max_production_limit` runs?~~ Answered
   2026-10-26: not as far as the maintainer knows. The cap stays in the formula as
   insurance; decryptors raise an invented copy's runs but nowhere near
   the cap. See the data-gap section above.
4. Should the **copying** step get the same treatment? A copy job
   produces N copies of R runs each, and R is chosen at install time up
   to the blueprint's max (the maintainer, 2026-10-26). So copying is not just
   another step to count -- it is the step that *decides* how many jobs
   the manufacturing further down the chain will cost. The counting
   feature doesn't need it, but it is the obvious next question once job
   count exists, and a better-founded one than the decryptor version
   above because nothing has to be modelled: the run count is his to
   type in.
