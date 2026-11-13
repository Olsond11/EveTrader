# Is This Still Worth Building? -- Scoping

Status: **scoped only, nothing built.** Written 2026-10-26 at the maintainer's
request: "For the build plan. I want it to calculate the current cost to
see if they are profitable before adding them to the plan. If they are a
top selling and are currently unprofitable, show info on the loss. Do
you have any other suggestions to make that work smoother?"

Every claim about the current code below was read out of the files
named.

## The gap

**The Build Plan page never prices anything.** Not the suggestions, not
the lines already on it. The running-low panel says "you're low on this,
build 19" from two inputs -- how fast it sells, and what it EARNED over
the last 90 days -- and neither of those is a statement about today.

So the panel can confidently recommend a batch that loses money on
tonight's material prices, and it will keep recommending it, because the
90-day earnings that qualified it as a top earner are exactly the
history that a recent price move has invalidated. The better the line
used to be, the more insistently it gets suggested.

That is the whole bug, and it is worth saying plainly: the panel's
inputs are historical and its advice is about the future.

## What already exists (and what it can't do)

Almost all the arithmetic is built. `scan_manufacturing_opportunities`
already produces, per row: `material_cost`, `install_cost`,
`invention_cost` (amortized, for T2), `build_cost`, `sell_price`,
`margin`, `margin_pct`, `net_margin`, `net_margin_pct` (after broker fee
and sales tax), plus a skill gate and a liquidity filter.

**It cannot be reused as-is, for one structural reason:** its unit is an
OWNED BLUEPRINT, and the Build Plan's unit is a PRODUCT. That is not a
detail --

* It iterates owned blueprints. The restock case is "I sold out and have
  no copies left", which is precisely when there is no owned blueprint
  to iterate, so the item most in need of a margin check is the one it
  has nothing to say about.
* It SKIPS rather than reports: no order book, illiquid product, an
  unpriceable material, an unpriceable invention step -- all dropped
  silently, which is right for a ranked "what's worth building" table
  and wrong here. On the Build Plan, "I can't price this" has to be
  said, not hidden, or an item vanishing from a profitability check
  reads as a pass.
* It returns None entirely when the shared market snapshot is cold.

So the plan reuses the COSTING pieces -- `price_with_substitutions`,
`estimate_install_cost`, `get_invention_amortization`,
`get_sell_fee_rate` -- around a product-shaped entry point. It must not
grow a second copy of the margin arithmetic: that mistake has already
cost this project twice (the shopping list vs the plan's material list,
the restock funnel vs its own diagnostic), and both times the copies
drifted before anyone noticed.

## The number to show

Per unit, after fees:

    net margin = (sell price - broker fee - sales tax)
                 - (materials + install cost + invention cost)

With **breakeven price** beside it, because that is the actionable half:
"you'd need 1.24M to break even; it's selling at 980k" tells him what to
do, where "-21%" only tells him how he feels.

For an underwater top seller, which is what he asked for specifically,
the loss should be stated three ways, because they answer different
questions: **per unit** (is this close?), **for the suggested batch**
(what does taking this advice cost?), and **as a breakeven price** (what
would have to change?).

## Decisions for the maintainer

**1. Price materials at what you PAID, or what they'd cost to replace?**

The shopping list prices cost-basis-first, then market. That is right
for "what will this batch cost me out of pocket", and wrong for "is this
line still worth running" -- building from stock you bought cheap feels
profitable while the line quietly stops being viable, because every unit
you build has to be replaced at today's price to keep selling.

*Recommendation: headline the REPLACEMENT-cost margin, and show the
cost-basis margin underneath.* Deciding on sunk cost is how you keep
building losers. But both are real numbers and he should see the split
-- there are weeks where "I already own the minerals" is the correct
reason to build something the market says is marginal.

**2. Does an unprofitable item get blocked, or just flagged?**

*Recommendation: flagged, never blocked.* He has reasons the app can't
see -- a loss-leader that pulls other sales, stock he wants to clear,
a price he expects to recover. An app that refuses is an app he works
around.

**3. T2: include the invention cost, or price the manufacture alone?**

Include it. `get_invention_amortization` already computes cost per
expected success, which is the only honest way to charge for a 34%
chance. Pricing a T2 line as though its copies were free would make
every T2 item look good, and T2 is most of what he builds.

**4. Where does this live?**

Three places, in increasing cost:
   a. the running-low suggestion rows (his actual ask);
   b. the plan lines already added (a line can go underwater after you
      plan it, and nothing would say so);
   c. the "add to plan" form, before anything is created.

*Recommendation: (a) and (b) together -- they share one call and one
render -- then (c) if it still feels missing.*

## Other things that would make it smoother

Asked for, so: these are mine, not his.

1. **Rank the running-low panel by what it's worth NOW, not what it
   earned.** Once current margin exists, "top earners" can mean "top
   earners that still work", which fixes the ordering rather than
   annotating around it.
2. **Say where the price came from.** Not how stale it is -- see the
   correction below, it cannot go stale -- but whether it came from the
   shared snapshot or a live fetch, since those differ in what they
   cover. A number whose provenance isn't stated gets trusted equally
   either way.
3. **Name the material that moved.** When a line goes underwater it is
   usually one input, not all of them. "Underwater because Isogen is up
   40% this week" is a decision; "-21%" is a mood. The data is there --
   `price_with_substitutions` already returns per-line costs.
4. **Keep showing items that can't be priced, with the reason.** An item
   that silently drops out of a profitability check reads exactly like
   one that passed it. This is the same lesson as the running-low
   panel's held-back list, which is now the most useful thing on it.
5. **Flag the stale-cost-basis case explicitly.** If his cost basis is
   far below replacement cost, say so -- that is the exact situation
   where a line looks healthy and isn't.
6. **Reuse the job count.** A line that is marginally profitable per
   unit AND costs twenty installs is a different proposition from one
   that is marginally profitable in a single job. The installs are now
   known (JOB_COUNT_PLAN.md); margin per unit alone will flatter the
   fiddly lines.

Number 6 is the one I would most want on the page, because it is the
question neither number answers alone: is this worth my evening?

## Correction: the two caches (the maintainer, 2026-10-26)

I wrote above that a price "can be hours old". **That was wrong**, and
the maintainer caught it: "Currently the app calls the ESI every 5 minutes for a
refresh. Is that not updating the data?" Two separate caches, and I had
merged them:

* **His data** -- orders, wallet, journal, skills, blueprints, industry
  jobs, assets. Refreshed by `character_data_watcher`, which sleeps
  `_CHARACTER_DATA_CACHE_TTL_SECONDS` (300) and calls
  `get_or_refresh_character_data()`. This is the five-minute refresh he
  means, and it is real.
* **The market order books** -- `station_trading._STATION_HUB_CACHE`,
  the 5-hub snapshot. Nothing warms this on a timer. It is built by the
  Station Trading page's own scan or the explicit "warm now" action, and
  `peek_full_hub_caches()` returns **None** past its 300-second TTL
  rather than returning old data.

So a price from that snapshot is never more than five minutes old. The
risk is the opposite of what I wrote: not a stale cache but a **cold**
one -- most of the time there is no snapshot at all, and anything built
on `peek_full_hub_caches` alone would report "prices not loaded" far
more often than it reported a margin.

That is survivable, because `price_materials` already has a live path:
with `hub_caches=None` it fetches each needed item's order book
directly, ten at a time (see the ThreadPoolExecutor in that function).
It is what the Production page's shopping list falls back to today. So
this feature does not depend on the Station Trading page having been
visited -- it depends on being willing to spend ESI calls.

## Risks

* **Call volume on the cold path, not staleness.** Fifteen suggestions
  plus the open lines means a product price each, plus their distinct
  materials -- on the order of 50-75 live fetches with a cold snapshot.
  That is nowhere near the "every page of every item across five hub
  regions" burst that `get_or_build_full_hub_caches` warns can 429, but
  it is far too much to pay on every render of a page he opens
  constantly. **This is really decision 5**, below.
* **The Build Plan page currently touches no market data at all**, so
  whichever way that goes, it needs a no-prices-yet state that doesn't
  block the page.
* **A margin that is wrong is worse than no margin**, because it will be
  trusted. Every skip reason has to surface (point 4), and the fee side
  has to be included from the first version, not added later -- a
  pre-fee margin reads as profit and isn't.

## Suggested phase order

| Phase | What | Size | Risk |
|---|---|---|---|
| 1 | `product_build_economics(product_type_id, hub, ...)` -- one product-shaped entry point over the EXISTING costing functions, returning margin, breakeven, per-line costs and an explicit reason when it can't price | medium | low -- pure read, testable against fixed prices |
| 2 | Show it on the running-low rows and the plan lines, with the stale-price note and the can't-price reason | small | low -- additive |
| 3 | Rank the panel by current margin; name the material that moved | small | medium -- changes what gets suggested |
| 4 | Cost-basis vs replacement split, and the stale-basis flag | small | low |

Phase 1 is the work. Phases 2-4 are display.

## Decision 5: when does the pricing actually run?

Added after the correction above, then rewritten when the maintainer asked the
obvious question I had talked myself past: "couldn't that function the
same going off of the warm snapshot? That would remove the need for
additional calls?"

Yes. **Peek the shared snapshot first** -- everything it covers is free,
and nothing should be fetched that it already holds. The four-way choice
that stood here was the wrong frame: it treated the snapshot and live
fetches as alternatives when they compose.

What the snapshot does NOT solve, and what decides the rest:

* **It doesn't warm itself.** It is built by the Station Trading page's
  scan or the Opportunities "warm now" action, and expires after 300
  seconds. So "just use the snapshot" works while something else keeps
  it warm, and does nothing when nothing does. The real question is who
  pays to build it.
* **Building it is the app's biggest single burst** -- every page of
  every region across all five hubs, deliberately unfiltered. Cheaper
  than it sounds, because `build_all_hub_caches` is ETag-aware and
  unchanged pages come back as 304s, but hub order books churn, so a
  five-minute rebuild is real traffic. Set against roughly 50-75
  targeted single-item fetches for only this plan's products and
  materials.
* **It covers five hubs** (Jita, Amarr, Dodixie, Rens, Hek). A plan line
  pinned to an Upwell structure cannot be priced from it however warm it
  is -- which is open question 2 in another guise.

**THE DESIGN: peek, fill the gaps, cache with a timestamp.**

   1. Read the shared snapshot. Free, and covers most materials most of
      the time.
   2. Fetch only what it did not cover -- a bounded set, usually small.
   3. Store the computed economics with the time they were computed, so
      the page always has a number and never pays twice in an interval.

And because the snapshot is shared infrastructure, warming it benefits
the Build Plan, Opportunities, My Orders and the undercut check at once.
So: **put the existing "warm now" action on the Build Plan too**, and
the expensive path becomes something he chooses deliberately rather than
something a page does to him.

## Open questions

1. Cost basis or replacement as the headline? (decision 1)
2. Which hub should the plan price against -- his default, or the
   station each plan line is pinned to? The lines already carry a
   build location, and materials are already counted there, so pricing
   somewhere else would contradict the copy-to-buy button sitting
   next to it. My instinct: the line's own station, falling back to the
   default hub.
3. Should an underwater line that is ALREADY on the plan nag, or just
   mark? It is half-built by then, and the sunk cost is real.
