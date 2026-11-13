# Industry, Blueprints & Skills -- Groundwork Plan

Status: phases 1-3 of the suggested order below are done. `sde_import.py`
populates `sde_blueprint_materials` / `sde_blueprint_products` /
`sde_activity_skills` (run once already -- 36,500/6,330/22,393 rows live).
The three new ESI scopes are live in `auth.py` and granted; `character_skills`
/ `character_blueprints` / `character_industry_jobs` sync automatically on
the app's normal background refresh. The **Production** nav tab
(`industry_calculator.py` + `app.py`'s `/production` route) now covers four
activities, picked via a tab selector on that page (per the maintainer, 2026-08-21 --
Reactions explicitly excluded, "I can't do that right now"):

- **Manufacturing** (original build-vs-buy calculator): pick one of your
  owned BPOs/BPCs, get materials priced cost-basis-first/market-fallback-
  second, an install cost estimate (EIV x cost index + facility tax + SCC
  surcharge, see that file's docstring for exactly which parts are exact
  vs. approximate), and the resulting build-vs-buy margin.
- **Material/Time Efficiency research**: pick one of your owned BPOs
  (research only works on originals, never BPCs -- confirmed via
  support.eveonline.com), a target level, and get the ISK cost to get
  there from its current level. Each research job advances a blueprint by
  exactly one level (no "runs" the way manufacturing has them), and job
  cost is the same for every level -- based on the blueprint's own
  manufacturing materials' value, not a separate number (confirmed via
  wiki.eveuniversity.org/Research). Job duration isn't estimated (this
  app doesn't import base blueprint time from the SDE).
- **Invention**: pick one of your owned BPCs with an invention recipe
  (the Tech 1 item you're inventing FROM -- BPOs don't work here, per
  wiki.eveuniversity.org/Invention) and an attempt count, and get
  expected-value cost: materials (not ME-reduced, unlike manufacturing),
  an install cost estimate, and success chance adjusted using this
  character's REAL trained skills where resolvable (falls back to the
  SDE base chance otherwise) -- confirmed skill-modifier formula via
  wiki.eveuniversity.org/Invention. Decryptors aren't tracked.

Also live now (per the maintainer, 2026-08-22): skill-gating, job-slot status, a
manufacturing opportunities scanner, a combined shopping list, and the
Orders page cross-link -- see "What's in place so far" and "Concrete
touch points" below for exactly what each one does.

## Why this is a bigger lift than anything built so far

Everything shipped so far (arbitrage scanner, orders, market browser) reads
data ESI hands you directly: market orders, wallet transactions, your own
orders. Industry is different in one important way:

**Blueprint recipes (what materials an activity consumes, what it
produces, and what skills it requires) are not available from live ESI at
all.** They only exist in CCP's Static Data Export (SDE) -- a bulk
YAML/CSV dump refreshed roughly once per game patch, not something you
query per-request. This means the industry feature needs a local
periodically-refreshed copy of the SDE's industry tables, not just more
ESI calls.

Everything else (your owned blueprints, active jobs, trained skills,
system cost indices) *does* come from live ESI, same pattern as the rest
of the app.

## Data sources

| Data | Source | Auth needed | Refresh cadence |
|---|---|---|---|
| Blueprint materials/products/activity skills | SDE (not ESI) | none | per game patch |
| Your owned blueprints (BPOs/BPCs, ME/TE, location) | `GET /characters/{id}/blueprints/` | `esi-characters.read_blueprints.v1` | on demand, like orders |
| Your active/historical industry jobs | `GET /characters/{id}/industry/jobs/` | `esi-industry.read_character_jobs.v1` | on demand |
| Your trained skills | `GET /characters/{id}/skills/` | `esi-skills.read_skills.v1` | on demand |
| System cost indices (install cost estimate) | `GET /industry/systems/` | none (public) | periodic, changes slowly |
| Material/product current prices | already have this (market_browser / market_universe) | none | already live |

**SDE source actually used: EVE Ref's reference-data API**
(`ref-data.everef.net`), not Fuzzwork as originally planned above. CCP
reworked the SDE's own file format in September 2025 in a breaking way
(developers.eveonline.com/blog/reworking-the-sde-a-fresh-start-for-static-data);
Fuzzwork's SDE conversion hasn't had a blog update since 2021, so there
was no way to confirm it had caught up. EVE Ref runs a REST API that
merges SDE + ESI + Hoboleaks into one clean, versioned, OpenAPI-documented
JSON interface and already reflects the new format --
`GET /blueprints` for the full id list (~4,500), `GET /blueprints/{id}`
for one blueprint's `activities` (materials/products/required_skills per
activity, e.g. `manufacturing`/`copying`/`invention`/`reaction`/
`research_material`/`research_time`). `sde_import.py` reads from that API
and translates its string activity names to the numeric `activity_id`
values ESI's own industry-jobs endpoint uses (see the mapping and full
reasoning in that file's module docstring). Fuzzwork remains a fallback
worth revisiting if EVE Ref ever goes away -- only `sde_import.py`'s fetch
functions would need rewriting, not anything downstream.

## ESI scopes

```
esi-skills.read_skills.v1
esi-characters.read_blueprints.v1
esi-industry.read_character_jobs.v1
```

All three are live in `auth.SCOPES` and granted on the current saved
token (also enabled on the app's registration at developers.eveonline.com,
which was the prerequisite for granting them). `esi-skills.read_skills.v1`
additionally powers `arbitrage_calculator.get_skill_based_fee_components`
today, independent of this feature.

## What's in place so far

- `Schema.sql`: seven additive tables -- `character_skills`,
  `character_blueprints`, `character_industry_jobs`,
  `sde_blueprint_materials`, `sde_blueprint_products` (plus a `probability`
  column, added via `db.run_schema_migrations` for existing databases --
  invention's output is a probabilistic %, not a guaranteed 1:1
  material-in-product-out), `sde_activity_skills`, `industry_cost_indices`.
- `esi_client.py`: `fetch_character_skills`, `fetch_character_blueprints`,
  `fetch_character_industry_jobs`, `fetch_industry_cost_indices` -- the
  first three are called from `app._refresh_character_data` and synced
  automatically today (best-effort, alongside the wallet/orders refresh).
  `fetch_industry_cost_indices` is written but still not called from
  anywhere -- system cost indices aren't needed until the build-cost
  calculator (phase 3 below) actually estimates install cost.
- `sde_import.py`: standalone script (`python sde_import.py`), fetches all
  ~4,500 blueprints from EVE Ref and upserts their recipes into the three
  `sde_*` tables above, then backfills item names for anything new. Not
  wired into the app's automatic refresh -- recipes don't change per
  character or even day to day, so there's no reason to spend ~4,500 HTTP
  requests on every 5-minute refresh. Re-run by hand after a game patch
  that might add/change blueprints.

## How this connects to the scanner / orders / market browser

The existing arbitrage scanner already answers "buy here, sell there."
Industry is the same question with an extra step: "buy materials here,
build it, sell the product there (or here)" -- a **build-vs-buy**
comparison instead of a pure haul comparison:

  build_cost = sum(material_cost) + install_cost(system_cost_index, activity, runs)
  build_vs_buy_margin = market_sell_price(product) - build_cost

**Per-material cost, in priority order** (per the maintainer, 2026-08-21): what you
actually paid should win over a live market estimate wherever it's known,
since that's the real number, not a guess --

1. Cost basis already tracked for stock you hold or have bought -- this
   app already computes exactly this for `report.get_holdings_with_cost_basis`
   (FIFO/avg-cost against real buy transactions, broker fee folded in via
   `get_prorated_buy_fees`). Reuse it directly rather than re-deriving it.
2. For any material quantity NOT already covered by #1 (nothing bought/held
   yet, or the build needs more than you have), fall back to the lowest
   live sell price in the area (same order-book fetch `market_browser`
   already does for the Market/Arbitrage pages).

So `material_cost` for a given material+quantity is a blend, not a single
source: covered quantity priced at your real average cost, shortfall
quantity priced at the live market. This needs its own helper (not written
yet) once the build-cost calculator (phase 3 below) actually gets built --
noting the design here now so it isn't lost before then.

That reuses the market browser's order-book fetch for material prices,
the existing `total_m3`/hub-station plumbing from the scanner, and slots
in as a new "activity" alongside outbound/inbound arbitrage rather than a
totally separate concept.

Skill-gating matters because a build you can't actually run (missing
skill level) shouldn't show up as an opportunity -- once
`character_skills` is populated, any blueprint/activity comparison against
`sde_activity_skills` can filter to "actually runnable today" vs
"runnable if you train X."

Concrete touch points (the standalone **Production** page/calculator
itself is done -- see status above):
- **Opportunities tab** (done, 2026-08-22): a 5th tab on the Production
  page (`industry_calculator.scan_manufacturing_opportunities` +
  `app.py`'s `/production?activity=opportunities`) -- ranks every owned
  BPO/BPC by build-vs-buy margin at 1 run each, sortable by margin % or
  absolute ISK margin (per the maintainer: "so I can decide myself which works for
  me"), with a "Show: Top 10/25/50/All" limit. This is what "link a
  portion of the industry section to the market refresh" turned into in
  practice: it reads `station_trading`'s shared 5-hub order-book snapshot
  (`peek_full_hub_caches()`) instead of live per-item ESI calls -- safe
  at 100+ blueprints, but only ever as fresh as the last Station Trading
  scan, since nothing keeps that cache warm proactively on its own timer.
  When it's cold, the page shows a "Warm cache now" button
  (`/production/opportunities/warm_cache`, polls
  `/production/opportunities/warm_status`) that triggers
  `station_trading.get_or_build_full_hub_caches(force_refresh=True)` in
  the background without running a full Station Trading scan. A
  candidate is left off the list entirely (not shown as unprofitable) if
  its product isn't liquid/has no sell orders at the selected hub, or any
  required material can't be priced at all.
- **Skill-gating** (done, 2026-08-22): `industry_calculator.
  check_activity_skills` compares this character's trained skill levels
  (`character_skills`) against `sde_activity_skills`' requirements for a
  given blueprint+activity -- wired into all three single-item result
  panels (manufacturing/research/invention, as a warning box when not
  met) and into every Opportunities row (a "Missing skill" badge,
  hoverable for specifics). Separate from invention's own skill-adjusted
  success-chance bonus, which was already live.
- **Job slots** (done, 2026-08-22): `industry_calculator.
  get_job_slot_status` -- manufacturing jobs draw from one slot pool
  (Mass Production / Advanced Mass Production skills), research/copying/
  invention jobs share a separate "Science" pool (Laboratory Operation /
  Advanced Laboratory Operation) -- confirmed via support.eveonline.com's
  "Activities and Job Types" article, cross-checked against everef.net's
  in-game skill descriptions. Shown as a free/used/total panel at the top
  of the Production page regardless of which tab is selected.
- **Shopping list** (done, 2026-08-22): `industry_calculator.
  get_shopping_list` -- check off rows on the Opportunities table and
  "Build shopping list from checked rows" combines their materials into
  one deduped, summed list (two blueprints both needing Tritanium show up
  as one line), priced live (not from the shared cache -- a deliberate,
  small action right before actually shopping, same tradeoff as the
  single-item Production calculator).
- **Orders page cross-link** (done, 2026-08-22):
  `industry_calculator.get_active_jobs_by_product_type` groups active
  manufacturing jobs by what they're producing; the Orders page's sell-
  orders table has a "Building" column showing how many open jobs are
  already producing that item (hover for run counts/completion dates), or
  a dash if none. Manufacturing jobs only -- a research/invention job's
  product is a blueprint/BPC, not a market-sellable item, so cross-
  linking those wouldn't mean anything.

Not yet built: a "Production" mode on the hub-to-hub Arbitrage scanner
itself (same hub-pair UI, build-here-sell-there instead of buy-here-
sell-there) -- the Opportunities tab above covers the same underlying
need ("what's profitable to build right now") without that UI, so this
hasn't come up as a separate ask.

## Open questions to settle before real implementation (not decided here)

- Single-character assumption holds everywhere else in this app
  (`token.json` is one character) -- does that stay true for industry, or
  does multi-character/corp production matter enough to design around now?
- Scope of activities to support first: plain T1 manufacturing is by far
  the simplest (no invention/reaction chains, no probabilistic outcomes).
  Recommend starting there and treating invention/reactions/T2-T3 as a
  later phase.
- How precise does the cost estimate need to be? Structure rigs, facility
  tax, and corp standings all affect real job cost; a first pass using
  just the public system cost index + a flat tax assumption will be
  directionally right but not exact.

## Suggested phase order (for when this gets picked up)

1. ~~`sde_import.py` -- pull blueprint recipes and populate the three
   `sde_*` tables. Nothing else can work without this.~~ **Done.**
2. ~~Add the three new scopes, sync `character_skills` /
   `character_blueprints` / `character_industry_jobs` the same way
   `undercut_check.py` syncs orders today.~~ **Done** (folded into
   `app._refresh_character_data` rather than a separate sync function,
   since -- unlike orders -- there's no Discord-alert-style side effect
   that needed keeping off the automatic path).
3. ~~Build-cost calculator: pick a blueprint, a hub for material prices,
   get a build-vs-buy comparison -- using the cost-basis-first/
   market-fallback blend described above for material pricing.~~ **Done**
   -- `industry_calculator.py` + the `/production` page. Install cost
   uses real EIV math but documented DEFAULT facility-tax/SCC-surcharge
   rates rather than your actual structure's real tax -- see that file's
   `DEFAULT_FACILITY_TAX_RATE`/`DEFAULT_SCC_SURCHARGE_RATE` comments,
   which directly answers the "how precise" open question above: not
   exact, but real formulas with clearly-labeled, tunable assumptions.
   Originally scoped to plain T1 manufacturing only (per the "scope of
   activities" open question above) -- **since extended** (2026-08-21) to
   also cover ME/TE research and invention, on the same page via an
   activity selector. Reactions remain explicitly out of scope (the maintainer:
   "I can't do that right now").
4. ~~Skill-gating (do you actually meet the required skill LEVEL to run a
   given job) layered onto step 3's output.~~ **Done** (2026-08-22) --
   see "Skill-gating" above.
5. ~~Cross-links into the scanner (production mode) and orders page.~~
   **Done** (2026-08-22), as the Opportunities tab + shopping list +
   Orders page "Building" column above -- see those entries for exactly
   what shipped instead of/beyond what this line originally described.
