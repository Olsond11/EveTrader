# Multi-character support -- implementation plan

the maintainer, 2026-08-29: 5 additional characters across 2 EVE accounts, to feed
industry research and production. This doc breaks that into phases,
grounded in exactly what in the current codebase assumes "one character"
and would need to change.

**Status (2026-08-29): Phase 1 and Phase 2 are complete, shipped, and
debugged.** Characters admin page, per-character token storage + legacy
migration, schema/stale-prune fixes, full `industry_calculator.py`
character-scoping, `app.py` refresh-loop rewiring, and Production page
template updates are all live. A real production bug this surfaced --
`sync_manufactured_lots()` crashing with a `FOREIGN KEY` violation on a
newly-added character's first delivered job (product item not yet synced
locally), which leaked a connection and locked the DB for
`matching.run_matching()` right after -- has also been diagnosed and
fixed (items-existence guard + per-job/outer try-finally so the
connection can never leak again). Phase 3 and Phase 4 below are NOT
started. See "Before starting Phase 3/4" near the end of this doc for
what's needed to actually kick either of them off.

## Why this can't be a small patch

`auth.py` stores one `token.json`. Every character-scoped table in
`Schema.sql` (`character_skills`, `character_blueprints`,
`character_industry_jobs`, `character_assets`, `character_orders`, and
`transactions`/`journal_entries`/`lots`/`flips`/`unmatched_sales`) has no
`character_id` column -- there's no concept of "whose data is this,"
anywhere. This was flagged as an open question in `INDUSTRY_PLAN.md`
("does multi-character/corp production matter enough to design around
now?") and in `PACKAGING_PLAN.md` ("a bigger change... if it ever needed
to mean one install juggling multiple characters") -- neither doc
resolved it, because it wasn't needed yet. It's needed now.

**A real correctness bug, not just a missing feature:** every `store_*`
sync function that touches a character-scoped table
(`esi_client.store_character_skills`, `store_character_blueprints`,
`store_character_industry_jobs`, `undercut_check.store_character_orders`)
does a stale-prune: "delete any row not present in THIS fetch." Right
now that's correct, because one fetch = the whole table's truth. The
moment a second character's sync runs against these SAME unscoped
tables, each character's sync would **delete every other character's
rows**, because they're not in "this fetch." `esi_client.
store_character_assets` is worse -- it's a full `DELETE FROM
character_assets` before every insert, not even a diff. Simply adding
more logins without fixing this would look like it works for a moment
and then silently wipe data on the second sync. This has to be fixed as
part of the schema change, not after.

## Recommended sequencing

Two things the maintainer actually asked for -- industry/production data across 6
characters, and staying logged in without re-authing -- can be delivered
without touching the trading/profit-tracking side of the app at all.
That split is deliberate: Phases 1-2 below are scoped tightly to what
was asked for; Phases 3-4 (orders, trading P&L) are bigger, riskier, and
optional -- do them only if multi-character trading turns out to matter
too.

**2026-08-29 follow-up, the maintainer:** trading (buying/selling) stays on the
one existing character for now -- it'll eventually need to span
multiple, but not yet. The workflow: that one character buys materials
on the market, then hands them off (contract/courier/haul) to whichever
production character needs them for a job. This decides Phase 4's open
question below in advance: cost basis (`lots`/`transactions`) should
stay **pooled/shared across characters, not partitioned per-character**,
specifically because a production character who never bought anything
still needs `price_materials` to see what the trading character actually
paid, not fall back to market price for materials that were handed to
them. See Phase 4 for the detail -- this also means Phase 2 needs zero
changes to `lots`/`transactions`/`matching.py`/`manufactured_lots.py`,
which is good news for how much Phase 2 actually has to touch.

---

### Phase 1 -- Multi-character auth (foundation for everything else)

**Goal:** log in as up to 6 characters (across either EVE account), all
staying authenticated indefinitely via their own refresh tokens, with a
way to see who's currently logged in and add/remove a character.

- New `characters` table: `character_id INTEGER PRIMARY KEY, name TEXT,
  is_active INTEGER DEFAULT 1`. `character_id` comes straight from
  `esi_client.get_character_id(token)` (already decodes it from the
  JWT) -- no new ID scheme needed.
- Replace the single `token.json` with one token file per character
  (e.g. `tokens/{character_id}.json`), or a `tokens` table if keeping
  everything in SQLite is preferred over flat files -- either works,
  flat files are the smaller diff from what `auth.py` already does.
- `auth.py` changes:
  - `save_token`/`load_token` take a `character_id`.
  - `get_token(character_id, allow_interactive=True)` -- same
    refresh-or-reauth logic as today, just keyed.
  - `login_via_browser()` unchanged in mechanics (still one OAuth
    round-trip per character) but needs to register the new character
    (name, via `esi_client.get_character_id` + a `/characters/{id}/`
    public ESI call for the display name) into the `characters` table
    on first login.
- A small "Characters" admin page/route: list logged-in characters,
  "add a character" button (kicks off `login_via_browser()` for a new
  one), maybe a "remove/deactivate" action. Doesn't need to be fancy --
  this is the one part of the app that's genuinely new UI, not an
  extension of an existing page.
- Background watcher (`app.py`'s character-data timer thread) loops
  over every row in `characters` instead of assuming one.

**This phase alone answers your "will they all stay logged in"
question** -- once it's done, yes, exactly as described previously.

### Phase 2 -- Industry/production data becomes multi-character

**Goal:** Production page (opportunities, potential inventions, job
slots, skill gating) reflects all 6 characters' blueprints/skills/jobs,
clearly labeled by character.

- Schema: add `character_id INTEGER NOT NULL` to `character_skills`,
  `character_blueprints`, `character_industry_jobs`, `character_assets`.
  `character_skills`' primary key becomes `(character_id,
  skill_type_id)` instead of bare `skill_type_id` (today's PK would
  otherwise let one character's skill row silently overwrite another's
  for the same skill).
- Fix the stale-prune bug in the four `store_*` functions above: the
  "delete what's not in this fetch" `DELETE` needs `AND character_id =
  ?`, scoped to only the character just synced. `store_character_assets`
  needs to become `DELETE FROM character_assets WHERE character_id = ?`
  instead of a bare full-table `DELETE`.
- `app._refresh_character_data(char_id, token)` already takes
  `char_id`/`token` as parameters (it just isn't called in a loop
  today) -- extend the caller to iterate every row in `characters`.
  `manufactured_lots.sync_manufactured_lots` also needs a
  `character_id` parameter, since a delivered job belongs to one
  character.
- Query layer -- every function currently reading these tables globally
  needs either a `character_id` filter or to become "join across all
  characters, but carry `character_id`/`character_name` in every
  returned row so the UI can show whose blueprint/skill/slot it's
  looking at":
  - `industry_calculator.list_owned_blueprints_for_activity`,
    `list_owned_bpos_with_invention_potential`,
    `scan_manufacturing_opportunities`, `scan_potential_inventions` --
    add `character_id`/`character_name` to each returned row. The
    Opportunities/Potential-Inventions tables need a new "Character"
    column so the maintainer knows which character to actually log into and run
    the job.
  - `industry_calculator.get_job_slot_status()` -- manufacturing/
    science job slots are a genuinely PER-CHARACTER resource (each
    character trains their own Mass Production/Lab Operation skills
    and has their own slot pool) -- this becomes "one panel per
    character," not one combined number. Needs a `character_id` param.
  - `industry_calculator.check_activity_skills(blueprint_type_id,
    activity_id)` -- needs a `character_id` param; skill-gating a
    blueprint only makes sense against the specific character who owns
    it (`character_blueprints.character_id`).
  - `industry_calculator.get_active_jobs_by_product_type` (the Orders
    page's "Building" cross-link) -- same treatment, or just union
    across characters if per-character attribution isn't needed there.
- Production page template: add the character column/filter described
  above; "job slots free" panel becomes a per-character list instead of
  one number.

**This is the phase that actually delivers "feed my industry research
and production" across 6 characters.** Trading data (wallet
transactions, orders, cost-basis) is untouched by this phase -- and per
the 2026-08-29 follow-up above, it should genuinely stay untouched, not
just "untouched for now": `industry_calculator.price_materials`,
`report._get_reconciled_holdings_by_type`, and `manufactured_lots.
sync_manufactured_lots` all read/write `lots`/`transactions` with no
character filter today, which is EXACTLY the pooled-cost-basis behavior
the hand-off workflow needs (a production character's build cost should
see the trading character's real purchase price). None of those three
need to change in Phase 2. The one place `character_assets` gaining
`character_id` (above) could have mattered -- `_get_reconciled_
holdings_by_type`'s reconciliation of `lots.quantity_remaining` against
actual owned quantity -- already sums `character_assets` with no
character filter (`SELECT type_id, SUM(quantity) FROM character_assets
GROUP BY type_id`), so it already means "owned by anyone," and needs no
change either: material handed from the trading character to a
production character just moves which row of `character_assets` it's
counted in, not whether it's still counted.

### Phase 3 -- Orders / undercut detection (optional, only if wanted)

Bring `character_orders` into the same pattern: add `character_id`,
scope `undercut_check.store_character_orders`'s stale-prune the same
way, and decide whether My Orders shows all 6 characters' orders
together (with a character column) or per-character. Undercut alerting
(`find_undercuts`) would need to know which of the "other" orders in a
region are actually YOUR other characters (not real competition) --
today it can't tell, since nothing distinguishes "my order" from
"someone else's order" beyond presence in `character_orders`.

### Phase 4 -- Trading data / cost-basis across characters (optional, bigger)

**2026-08-29 follow-up, the maintainer:** the eventual trading model is one
character stationed at each major hub, each buying/selling at that
hub's own best prices. That resolves the design question below that was
originally left open -- not just "keep it simple," but because a
partitioned-per-character ledger would actively misrepresent this
model's core mechanic.

`transactions`, `journal_entries`, `lots`, `flips`, `unmatched_sales`
are all currently global, and `matching.run_matching()` does one FIFO
pass across the whole `transactions` table regardless of who bought/
sold what. The question was whether to keep that pooled or partition it
so each character has their own separate FIFO queue (real per-character
P&L, but each character's queue only ever sees that character's own
buys and sells).

**Recommendation: keep `lots`/`transactions`/`matching.run_matching()`
pooled/global -- never partition FIFO matching by character.** Both of
the maintainer's stated trading workflows involve inventory crossing character
boundaries as a normal, expected step, not an edge case:
- The production hand-off (Phase 2's follow-up above): a trading
  character buys, a production character receives and builds with it.
- The hub-stationed model: buying cheap at one hub and selling at a
  markup somewhere else is the entire point of arbitrage -- if that
  "somewhere else" is a different character's own hub rather than the
  same character flying the stock over, a FIFO queue partitioned by
  character would have literally nothing to match that sale against
  (the buy happened in a different character's queue). It would land in
  `unmatched_sales` with zero cost basis every time stock changes hands
  between characters -- silently understating real profit on exactly
  the trades this app exists to track. A pooled queue has no such gap:
  whichever lot is oldest gets consumed, regardless of which character
  originally bought it.

`transactions`/`journal_entries` should still gain `character_id` --
useful for knowing which character actually placed a given trade, and
needed for Phase 3's order-book work -- but purely as a **provenance
tag, not a partition key**. `matching.run_matching()`'s query keeps
selecting across every character's transactions together, unfiltered,
exactly as it does today.

If "which character/hub is actually making money" visibility is wanted
later, that doesn't require touching the ledger at all: `flips` already
references `sell_transaction_id`, so a new report can `GROUP BY`
whichever character's transaction closed each sell (join `flips` ->
`transactions.character_id`) to break profit down per trading character
-- an additive query on top of the existing pooled data, not a
restructuring of it.

`report.py`'s holdings/profit functions
(`_get_reconciled_holdings_by_type`, `get_profit_by_item`,
`get_holdings_with_cost_basis`, etc.) need no character-partitioning
changes under this model -- they keep reading the pooled `lots`/`flips`
tables exactly as today. The only Report-page addition, if wanted, is
the additive per-character breakdown described above.

---

## Open questions (need your call before/during implementation)

1. **Token storage: flat files vs. a `tokens` table?** Recommend flat
   files (`tokens/{character_id}.json`) -- smallest diff from today's
   `auth.py`, and token data isn't something the rest of the app ever
   needs to query.
2. ~~Phase 3/4 -- do you want them at all, and if Phase 4, per-character
   or combined P&L?~~ **Resolved by the 2026-08-29 follow-ups above:**
   Phase 4 stays deferred (trading is one character for now), and when
   it happens, keep the ledger pooled/global rather than partitioned --
   both the production hand-off model and the hub-stationed trading
   model need stock to move between characters without looking like a
   loss. Whether Phase 3 (orders) is wanted at all is still open, but
   doesn't need deciding until Phase 1-2 are done.
3. **Two accounts, practically:** nothing in the code cares which EVE
   account a character belongs to (ESI OAuth is per-character, not
   per-account -- see chat). The only manual step is that logging in
   character 4 (on account 2) after characters 1-3 (on account 1) may
   require logging out of the EVE website in your browser first, since
   it only holds one account's session at a time. One-time annoyance
   during the 6 initial logins, not something Phase 1 needs to solve in
   code.

## Rough sizing

- Phase 1 (auth): a solid weekend -- new table, reworked `auth.py`,
  one new small admin page.
- Phase 2 (industry/production): the bulk of the effort -- probably
  1-2 weekends, since it touches the most query functions and the
  Production page template most heavily. This is the phase that
  matters for your stated goal.
- Phase 3 (orders): a few hours to a day, if wanted.
- Phase 4 (trading/cost-basis): smaller than it first looked, now that
  the ledger stays pooled instead of partitioning FIFO per character --
  mostly `character_id` provenance columns on `transactions`/
  `journal_entries` plus a small login/hub-assignment concept for
  whichever characters end up trading. Worth scoping for real whenever
  you're actually ready to add a second trading character, since the
  hub-stationed shape (who trades where) will be more concrete then.

Recommend starting Phase 1 + 2 as one connected effort (Phase 2 is
useless without Phase 1, and Phase 1 alone doesn't deliver anything you
asked for), and treating Phase 3/4 as separate asks to pick up later if
they turn out to matter.

---

## Before starting Phase 3/4 -- what's needed from the maintainer

Neither phase can be scoped further from the code alone -- both hinge on
how you're actually going to use multi-character trading, not on
anything left ambiguous in the codebase. Captured here 2026-08-29 so
it's not lost between sessions.

**For Phase 3 (orders/undercut detection):**
- Is it even needed yet? The 5 characters added in Phase 1/2 are for
  industry/production (skills, blueprints, jobs) -- if none of them are
  placing buy/sell market orders, Phase 3 has nothing to do yet.
- If it is needed: should My Orders show every character's orders
  together in one table with a Character column (matching how
  Production now works), or kept separate per character?
- Will any two of your characters ever place orders in the same region
  on the same item? That's specifically what would make undercut
  detection start falsely flagging your own characters as competition
  against each other (see Phase 3 section above) -- if that overlap
  won't happen in practice, that piece can be skipped even if the rest
  of Phase 3 is built.

**For Phase 4 (trading/cost-basis across characters):**
- Which character(s) will actually be doing the trading, and which hub
  is each one meant to work (Jita, Amarr, Dodixie, Rens, Hek, ...)? This
  can't be scoped precisely until it's concrete.
- Today the app hard-codes "trading stays on exactly one primary
  character forever" -- Phase 4 means deciding when to actually relax
  that, not just designing around it in the abstract.
- Do you want the per-character/per-hub profit breakdown report (join
  `flips` -> `transactions.character_id`) as part of the first cut, or
  is just getting a second character trading correctly (with the ledger
  staying pooled, per the resolved design above) enough for now? That
  reporting piece is additive and doesn't block anything else.

Bottom line: for Phase 3, the trigger is "another character besides the
primary is about to place market orders." For Phase 4, the trigger is
"a second character is about to actually start trading, and I know
which hub it's stationed at." Until either is concrete, there isn't
much to build yet -- both are genuinely "come back to this when it's
real" items, per this doc's own recommendation above.
