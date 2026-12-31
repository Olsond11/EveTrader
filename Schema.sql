-- items: local cache of type_id -> name/volume, so we don't have to hit ESI
-- for display names or packaged volume on every scan.
-- (volume was added via a manual ALTER TABLE on the live db and is
-- included here too so a fresh init_db() produces a matching schema.)
CREATE TABLE IF NOT EXISTS items (
    type_id     INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    volume      REAL
);

-- transactions: raw pull from /characters/{id}/wallet/transactions --
-- ground truth for what actually happened, PLUS one deliberate synthetic
-- exception: manufactured_lots.py inserts one synthetic is_buy=1 row per
-- delivered manufacturing job, so a self-built item's real cost (materials
-- + install cost, from character_industry_jobs) enters the exact same
-- FIFO lot/cost-basis pipeline (matching.run_matching -> lots) a real
-- market buy would, instead of self-built stock being priced at 0 (and
-- either falling through to market price when used as a material
-- elsewhere, or showing up as a cost-less "unmatched sale" if sold
-- directly). A synthetic row's transaction_id is ALWAYS the negative of
-- its job_id (real ESI wallet transaction_ids are always positive, so
-- this can never collide) -- treat any negative transaction_id anywhere
-- in this app as "manufactured, not bought" rather than a data error.
CREATE TABLE IF NOT EXISTS transactions (
    transaction_id  INTEGER PRIMARY KEY,
    date            TEXT NOT NULL,
    type_id         INTEGER NOT NULL,
    quantity        INTEGER NOT NULL,
    unit_price      REAL NOT NULL,
    is_buy          INTEGER NOT NULL,
    location_id     INTEGER NOT NULL,
    FOREIGN KEY (type_id) REFERENCES items(type_id)
);

-- Matches matching.get_all_transactions()'s `ORDER BY type_id, date` --
-- without this, that sort (over the character's ENTIRE transaction
-- history, on every single matching run) has no index to use and falls
-- back to a full table scan + sort every time.
CREATE INDEX IF NOT EXISTS idx_transactions_type_id_date ON transactions(type_id, date);

-- journal_entries: raw pull from /characters/{id}/wallet/journal
-- filtered on ingest to the ref_types this app actually uses -- fees, tax,
-- and (from 2026-09-26) lp_store; see esi_client.RELEVANT_REF_TYPES
CREATE TABLE IF NOT EXISTS journal_entries (
    journal_id      INTEGER PRIMARY KEY,
    date            TEXT NOT NULL,
    ref_type        TEXT NOT NULL,
    amount          REAL NOT NULL,
    context_id      INTEGER,
    -- ESI's free-text description for the entry. Stored from 2026-09-26,
    -- mainly for ref_type 'lp_store': a loyalty-store purchase carries no
    -- type_id anywhere in the journal, so this is the only field that
    -- hints at what was bought. NULL on every row written before then --
    -- see db.run_schema_migrations' matching add_column_if_missing call.
    description     TEXT
);

-- Matches the `WHERE ref_type = 'transaction_tax'`/`'brokers_fee'` filters
-- used by matching.get_tax_totals_by_date() (GROUP BY date, after filtering
-- on ref_type) and report.py's own fee/tax breakdowns -- without this, each
-- of those queries has to scan every journal row to find the handful that
-- match a given ref_type.
CREATE INDEX IF NOT EXISTS idx_journal_entries_ref_type_date ON journal_entries(ref_type, date);

-- lots: generic inventory queue, FIFO order by date
-- represents "unconsumed" quantity from a buy transaction (this includes
-- the synthetic "buy" transactions manufactured_lots.py creates for
-- delivered manufacturing jobs -- see transactions' own comment above --
-- so a lot here can represent either real ISK spent on the market or a
-- self-built item's materials+install cost; matching.run_matching()
-- builds this table from `transactions` uniformly either way, no
-- special-casing needed).
CREATE TABLE IF NOT EXISTS lots (
    lot_id              INTEGER PRIMARY KEY AUTOINCREMENT,
    type_id             INTEGER NOT NULL,
    transaction_id      INTEGER NOT NULL,
    quantity_remaining  INTEGER NOT NULL,
    unit_price          REAL NOT NULL,
    date                TEXT NOT NULL,
    FOREIGN KEY (type_id) REFERENCES items(type_id),
    FOREIGN KEY (transaction_id) REFERENCES transactions(transaction_id)
);

-- Matches matching.run_matching()'s hot per-sell FIFO lookup --
-- `WHERE type_id = ? AND quantity_remaining > 0 ORDER BY date,
-- transaction_id` -- run once per sell transaction on every matching run.
-- Without an index covering type_id, that's a full table scan of every lot
-- ever created (across ALL items) just to filter down to one item_id's
-- rows every single time.
CREATE INDEX IF NOT EXISTS idx_lots_type_id_date_txn ON lots(type_id, date, transaction_id);

-- flips: sell-side consumption of one or more lots
-- one sell transaction may produce multiple flip rows if it spans lots
CREATE TABLE IF NOT EXISTS flips (
    flip_id             INTEGER PRIMARY KEY AUTOINCREMENT,
    type_id             INTEGER NOT NULL,
    buy_transaction_id  INTEGER NOT NULL,
    sell_transaction_id INTEGER NOT NULL,
    quantity            INTEGER NOT NULL,
    gross_profit        REAL NOT NULL,
    fees_total          REAL NOT NULL,
    net_profit          REAL NOT NULL,
    closed_date         TEXT NOT NULL,
    FOREIGN KEY (type_id) REFERENCES items(type_id),
    FOREIGN KEY (buy_transaction_id) REFERENCES transactions(transaction_id),
    FOREIGN KEY (sell_transaction_id) REFERENCES transactions(transaction_id)
);

-- Matches report.get_profit_by_item()'s `GROUP BY type_id` over the full
-- flips history -- without this, that aggregation (run on every Report
-- page load) has to scan and hash-group every flip row from scratch.
CREATE INDEX IF NOT EXISTS idx_flips_type_id ON flips(type_id);

-- unmatched_sales: the leftover portion of a sell transaction that
-- matching.run_matching()'s FIFO walk couldn't consume from any open lot
-- -- i.e. stock that left inventory via a market sale but never entered
-- it via a market buy (manufactured from a blueprint, mined/reprocessed,
-- looted, salvaged, moved in from a contract or corp hangar, etc.).
-- There's no purchase price to compare against, so this can never turn
-- into a flips row (profit is genuinely unknown, not zero) -- but the
-- ISK still changed hands, so it's recorded here instead of just
-- disappearing the way it silently did before this table existed.
-- report.get_unmatched_sales_by_item() surfaces it separately from
-- Profit by Item rather than folding it in as if it were zero-cost
-- (which would wildly overstate profit) or guessing a cost (which this
-- app deliberately never does anywhere else either).
CREATE TABLE IF NOT EXISTS unmatched_sales (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    type_id         INTEGER NOT NULL,
    transaction_id  INTEGER NOT NULL,
    quantity        INTEGER NOT NULL,
    unit_price      REAL NOT NULL,
    date            TEXT NOT NULL,
    FOREIGN KEY (type_id) REFERENCES items(type_id),
    FOREIGN KEY (transaction_id) REFERENCES transactions(transaction_id)
);

-- Matches report.get_unmatched_sales_by_item()'s `GROUP BY type_id` --
-- same reasoning as idx_flips_type_id above.
CREATE INDEX IF NOT EXISTS idx_unmatched_sales_type_id ON unmatched_sales(type_id);

-- used_up_stock: units that were bought or built and then left without
-- being sold -- fitted, used in a job, lost, given away. See
-- used_up_stock.py. UNLIKE lots, flips and unmatched_sales this is NOT
-- rebuilt from scratch: it is the only record of when a shortfall was
-- noticed, and clearing it re-estimates every past date.
CREATE TABLE IF NOT EXISTS used_up_stock (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    type_id     INTEGER NOT NULL,
    quantity    INTEGER NOT NULL,
    used_by     TEXT NOT NULL,   -- treated as gone from this moment on
    noticed_at  TEXT NOT NULL,   -- when the app saw the shortfall
    FOREIGN KEY (type_id) REFERENCES items(type_id)
);

CREATE INDEX IF NOT EXISTS idx_used_up_stock_type_id ON used_up_stock(type_id);

-- stations: local cache of location_id -> station/structure name, so the
-- scanner and orders page can show "Jita IV - Moon 4 - ..." instead of a
-- bare numeric location_id, without re-resolving it from ESI every time.
-- Player structures (is_structure=1) need an authenticated, docking-
-- access-gated ESI lookup (esi-universe.read_structures.v1, see
-- auth.SCOPES) to resolve a real name -- last_attempted_at tracks when
-- that lookup was last tried so an unresolved one (no access, or scope
-- not yet granted) is retried periodically instead of either hammering
-- ESI every call or being stuck with a placeholder forever once one
-- attempt fails. See market_universe.ensure_station_names_cached.
CREATE TABLE IF NOT EXISTS stations (
    location_id       INTEGER PRIMARY KEY,
    name              TEXT NOT NULL,
    system_id         INTEGER,
    is_structure      INTEGER NOT NULL DEFAULT 0,
    last_attempted_at REAL
);

-- systems: local cache of system_id -> security_status, so scan results and
-- orders can be labeled/filtered by high-sec vs low-sec vs null-sec without
-- re-resolving it from ESI every time. Joined against stations.system_id
-- (see market_universe.get_location_security). A player structure only
-- gets a cached system_id once its name has been resolved (see stations
-- above) -- until then (or if it never resolves, e.g. no docking access)
-- its security shows as "unknown" rather than a row here.
CREATE TABLE IF NOT EXISTS systems (
    system_id       INTEGER PRIMARY KEY,
    name            TEXT,
    security_status REAL
);

-- jump_routes: local cache of (origin_system_id, destination_system_id) ->
-- shortest-route jump count, so the scanner's "profit per jump" column
-- doesn't re-call ESI's /route/ endpoint for the same pair on every scan --
-- jump distance between two systems never changes. NULL jumps means "no
-- route resolvable" (cached so it isn't retried every scan, not "never
-- looked up" -- see market_universe.ensure_jump_counts_cached).
CREATE TABLE IF NOT EXISTS jump_routes (
    origin_system_id      INTEGER NOT NULL,
    destination_system_id INTEGER NOT NULL,
    jumps                  INTEGER,
    PRIMARY KEY (origin_system_id, destination_system_id)
);

-- character_orders: your active market orders, for undercut detection
-- (volume_remain and issued were added via db.run_schema_migrations() on
-- the live db, same reasoning as the "volume" column on items above --
-- included here too so a fresh init_db() produces a matching schema.)
CREATE TABLE IF NOT EXISTS character_orders (
    order_id            INTEGER PRIMARY KEY,
    type_id              INTEGER NOT NULL,
    is_buy_order         INTEGER NOT NULL,
    price                REAL NOT NULL,
    volume_remain        INTEGER,
    issued               TEXT,
    -- duration (2026-10-30): the order's lifetime in DAYS, straight from
    -- ESI. It was in every orders payload and thrown away, which left no
    -- way to know when an order expires -- the one date that matters for
    -- standing orders, where an order sitting unnoticed past its expiry
    -- is capital doing nothing. expires_at is derived (issued + duration)
    -- rather than stored, so it can never disagree with its own inputs.
    duration             INTEGER,
    location_id          INTEGER NOT NULL,
    region_id            INTEGER NOT NULL,
    last_alerted_price   REAL,
    FOREIGN KEY (type_id) REFERENCES items(type_id)
);

-- Matches undercut_check.get_order_statuses()'s `JOIN items i ON
-- co.type_id = i.type_id` -- run every time the undercut watcher/status
-- page resolves display names for the character's open orders.
CREATE INDEX IF NOT EXISTS idx_character_orders_type_id ON character_orders(type_id);

-- order_change_log: every time a sync notices an already-known order's
-- price, remaining volume, or ESI's own "issued" timestamp differs from
-- what was stored last time -- groundwork for figuring out whether
-- "issued" resets when you modify an order (if so, it's a precise,
-- built-in modification timestamp with no extra polling needed; if not,
-- this log is the fallback -- detected_at pins the change down to
-- "sometime between this sync and the last one," not the exact moment).
-- Accumulates permanently and deliberately has NO foreign key on
-- order_id: unlike character_orders (which only holds STILL-OPEN orders
-- and drops a row once an order fills or cancels), this table needs to
-- keep working after the order it's about has already been removed
-- from character_orders.
CREATE TABLE IF NOT EXISTS order_change_log (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id            INTEGER NOT NULL,
    type_id             INTEGER NOT NULL,
    detected_at         TEXT NOT NULL,
    old_price           REAL,
    new_price           REAL,
    old_volume_remain   INTEGER,
    new_volume_remain   INTEGER,
    old_issued          TEXT,
    new_issued          TEXT,
    -- 1 = buy order, 0 = sell order, NULL = unknown (rows logged before
    -- this column existed). An order's side never changes over its life,
    -- but it's captured here (denormalized from character_orders) rather
    -- than joined at read time, for the same reason old_issued/new_issued
    -- are: character_orders drops the row once the order closes, so this
    -- is the only place the side survives past that point. Lets fee
    -- attribution (see report.get_broker_fees_by_type_id) tell "broker
    -- fee from creating a buy order" apart from "broker fee from posting
    -- a sell order" for the same item, instead of just lumping both into
    -- one number.
    is_buy_order        INTEGER,
    -- Where the order was, and when a sync first found it gone. Both are
    -- written on all of its rows at that moment (2026-12-25), and are NULL
    -- while it is up and for an order that went before then.
    region_id           INTEGER,
    gone_at             TEXT,
    FOREIGN KEY (type_id) REFERENCES items(type_id)
);

-- ---------------------------------------------------------------------------
-- Industry / blueprint / skills -- see INDUSTRY_PLAN.md and
-- MULTI_CHARACTER_PLAN.md.
-- ---------------------------------------------------------------------------

-- characters: every EVE character this app has ever logged in as (the maintainer,
-- 2026-08-29 -- multi-character support). character_id is ESI's own
-- character ID (esi_client.get_character_id decodes it from the login
-- JWT), not a locally-assigned one. Every character-scoped table below
-- references this by character_id.
--
-- is_primary marks the ONE character that drives trading (wallet/orders
-- sync, "Refresh Data" for that data, the in-game remote-action buttons)
-- -- per the maintainer's 2026-08-29 direction, trading stays on a single
-- character for now even as industry/production data spans all of them
-- (see MULTI_CHARACTER_PLAN.md's Phase 4 for why that stays pooled
-- rather than per-character when it eventually expands). Exactly one row
-- should have is_primary=1 at a time; enforced in application code
-- (auth.py/app.py), not a DB constraint -- SQLite has no simple "at most
-- one row where X" check.
--
-- is_active lets a character stop being synced without losing its
-- already-pulled historical data (skills/blueprints/jobs stay in the DB,
-- just stop refreshing) -- same soft-disable spirit as this app's
-- app_settings toggles, applied to a whole character instead of one
-- setting.
CREATE TABLE IF NOT EXISTS characters (
    character_id    INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    is_primary      INTEGER NOT NULL DEFAULT 0,
    is_active       INTEGER NOT NULL DEFAULT 1,
    added_at        REAL NOT NULL,
    -- corporation_id (2026-10-02): which corp this character is in, from
    -- the PUBLIC GET /characters/{id}/ endpoint -- no scope needed, so it
    -- syncs for every character regardless of what their token can do.
    -- Two jobs: it's the path parameter the corp asset/blueprint
    -- endpoints need, and it's what scopes corp stock correctly when the
    -- Production page is filtered to one character. Characters in
    -- DIFFERENT corps must not see each other's corp hangars, which a
    -- single global "the corp" would get wrong the moment an alt sits in
    -- its own holding corp. Nullable: it's unknown until that character's
    -- first refresh after this column was added, and every corp lookup
    -- treats NULL as "no corp stock", never as "all of it".
    corporation_id  INTEGER,
    -- contracts_synced_at (2026-11-23): when this character's contracts
    -- list was last fetched AND stored successfully.
    --
    -- Exists because an empty `contracts` table is otherwise ambiguous,
    -- and the two meanings need opposite responses: "the sync ran and
    -- this character genuinely has no contracts in ESI's 30-day window"
    -- is fine and needs nothing done, while "the sync has never run"
    -- means a missing scope or a stale token and is costing contract
    -- history that cannot be backfilled. Without this column the app
    -- could not tell them apart and --contracts guessed, always blaming
    -- configuration -- the same absent-is-not-zero mistake this codebase
    -- keeps having to unlearn.
    --
    -- Stamped only on success, so it answers "when did this last
    -- definitely work", not "when did we last try". NULL means never.
    contracts_synced_at REAL
);

-- character_skills: mirrors GET /characters/{id}/skills/ (needs
-- esi-skills.read_skills.v1). Primary key is (character_id,
-- skill_type_id), not skill_type_id alone -- two characters each have
-- their own trained level for the same skill, and a bare skill_type_id
-- PK would let one character's row silently overwrite another's for the
-- same skill. See db.run_schema_migrations for how a pre-existing
-- single-character database's rows get moved onto this shape.
CREATE TABLE IF NOT EXISTS character_skills (
    character_id         INTEGER NOT NULL,
    skill_type_id        INTEGER NOT NULL,
    trained_skill_level  INTEGER NOT NULL,
    skillpoints_in_skill INTEGER NOT NULL,
    active_skill_level   INTEGER,
    PRIMARY KEY (character_id, skill_type_id),
    FOREIGN KEY (character_id) REFERENCES characters(character_id),
    FOREIGN KEY (skill_type_id) REFERENCES items(type_id)
);

-- character_blueprints: mirrors GET /characters/{id}/blueprints/ (needs
-- esi-characters.read_blueprints.v1). item_id is the unique instance ID
-- ESI assigns each owned blueprint (BPO or BPC) -- globally unique
-- across characters (CCP's own item-ID space, not per-character), so it
-- stays the primary key unchanged; character_id is added as a plain
-- scoping column, not part of the key.
CREATE TABLE IF NOT EXISTS character_blueprints (
    item_id                 INTEGER PRIMARY KEY,
    character_id            INTEGER NOT NULL,
    type_id                 INTEGER NOT NULL,
    location_id              INTEGER NOT NULL,
    quantity                INTEGER NOT NULL,  -- -1 = BPO, -2 = BPC
    material_efficiency     INTEGER NOT NULL,
    time_efficiency          INTEGER NOT NULL,
    runs                    INTEGER,  -- -1 for BPOs (unlimited)
    FOREIGN KEY (character_id) REFERENCES characters(character_id),
    FOREIGN KEY (type_id) REFERENCES items(type_id),
    FOREIGN KEY (location_id) REFERENCES stations(location_id)
);

-- Matches industry_calculator.py's per-character blueprint listings
-- (list_owned_blueprints_for_activity et al.), which filter/group by
-- character_id on every Production page load.
CREATE INDEX IF NOT EXISTS idx_character_blueprints_character_id ON character_blueprints(character_id);

-- contracts / contract_items: mirror GET /characters/{id}/contracts/ and
-- .../contracts/{contract_id}/items/ (needs
-- esi-contracts.read_character_contracts.v1). The maintainer, 2026-11-06: he sells
-- items and hauls by contract, and neither reaches this app any other
-- way -- a contract sale removes stock with NO wallet transaction, so
-- the revenue is invisible and the lot it came from is never consumed.
--
-- ACCUMULATES PERMANENTLY, and that is the point. ESI only returns
-- contracts from the last 30 days (plus anything still in_progress), with
-- no way to ask for older ones, so this table is the only long-term
-- record there will ever be. Rows are therefore UPSERTED and never
-- pruned -- unlike character_industry_jobs or character_orders, which
-- hold "what is true now" and are safe to replace wholesale.
--
-- contract_id is CCP's own globally-unique id, so a contract between two
-- of the maintainer's own characters is one row seen twice, not two rows.
-- seen_by_character_id records whichever of his characters the app read
-- it through, which is not the same as who issued it.
-- What a blueprint COPY cost to obtain, for copies that weren't
-- invented (2026-11-26). The maintainer buys faction BPCs -- Dominix Navy Issue,
-- Vexor Navy Issue -- from NPC loyalty-point stores.
--
-- WHY THIS HAS TO EXIST. get_build_vs_buy amortises an INVENTED BPC's
-- cost over its runs, specifically so an invented copy isn't treated as
-- if it fell out of the sky. A copy obtained any other way had no such
-- treatment: invention_cost was literally `... if is_invented else
-- 0.0`, so an LP-store BPC was costed at nothing. Builds from it showed
-- inflated margins, and -- worse -- looked better than the invented
-- ones they were competing against in the same ranked table.
--
-- Keyed by blueprint TYPE, not by owned instance: the copies get
-- consumed by the jobs that use them, so an instance-keyed record would
-- be deleted exactly when the resulting lot still needed costing. One
-- row describes "a copy of this blueprint, as I buy it".
--
-- lp_cost is kept SEPARATE from isk_cost rather than pre-converted, so
-- changing the ISK-per-LP rate later re-costs everything instead of
-- being baked irreversibly into one number the day it was typed.
--
-- runs_per_copy is also what the LP store comparison needs: ESI's
-- /loyalty/stores/{corp}/offers/ gives type_id, lp_cost and isk_cost
-- but NOT how many runs a blueprint offer grants, so this is the only
-- place that figure can come from.
CREATE TABLE IF NOT EXISTS blueprint_acquisition_costs (
    blueprint_type_id INTEGER PRIMARY KEY,
    lp_cost           REAL NOT NULL DEFAULT 0,
    isk_cost          REAL NOT NULL DEFAULT 0,
    runs_per_copy     INTEGER NOT NULL,
    -- The copy's ME, for costing an LP-store offer you haven't bought
    -- yet. A copy you already own carries its own ME in
    -- character_blueprints, which is always preferred; this is only
    -- consulted for a hypothetical build of an offer, where there is no
    -- owned instance to read. 0 is the safe default: it overstates
    -- material cost slightly rather than understating it.
    material_efficiency INTEGER NOT NULL DEFAULT 0,
    source            TEXT,
    updated_at        REAL NOT NULL
);

-- NPC corporations that run loyalty-point stores (2026-11-26).
--
-- ESI has no endpoint listing which corporations have a store -- only
-- /loyalty/stores/{corporation_id}/offers/, which needs an id you
-- already know. Fuzzwork publishes the list, so it is fetched once and
-- kept here: the feature then works whether or not that site is up, and
-- nothing load-bearing depends on a third party.
--
-- The OFFERS themselves come from ESI, not from Fuzzwork. ESI is
-- authoritative and public, and Fuzzwork's own ISK/LP figures assume a
-- Jita buy and ME 5, which would disagree with this app's costing using
-- the real hub, ME and fee rates.
CREATE TABLE IF NOT EXISTS lp_corporations (
    corporation_id INTEGER PRIMARY KEY,
    name           TEXT NOT NULL,
    fetched_at     REAL NOT NULL,
    -- 'fuzzwork' (replaced wholesale on every refresh) or 'manual' (added
    -- by corporation id and left alone by refreshes). Event stores like
    -- Nexus FreeNet are not in Fuzzwork's list -- see
    -- db.store_lp_corporations.
    source         TEXT NOT NULL DEFAULT 'fuzzwork'
);

-- Runs (and ME) granted by ONE loyalty-store offer.
--
-- Keyed by (corporation_id, offer_id), NOT by blueprint type, because a
-- store sells the same blueprint as several distinct offers at different
-- LP prices which grant DIFFERENT NUMBERS OF RUNS -- the maintainer, 2026-11-26:
-- "They would have different run counts, some require other items to be
-- turn in as well as LP". Federation Navy sells the Comet blueprint at
-- 30,000 and at 50,000 LP. A single row per blueprint type would have
-- described one of those and silently mispriced the other, which is
-- worse than not pricing it, because a wrong ranking looks exactly like
-- a right one.
--
-- Separate from blueprint_acquisition_costs on purpose. That table
-- answers "what did the copy I own cost me", and feeds build costing.
-- This one answers "what would this offer give me", and feeds the LP
-- ranking. The LP and ISK prices are NOT stored here: ESI publishes
-- those and they can change, so they are read live every time. Runs is
-- here only because ESI does not publish it.
CREATE TABLE IF NOT EXISTS lp_offer_runs (
    corporation_id     INTEGER NOT NULL,
    offer_id           INTEGER NOT NULL,
    blueprint_type_id  INTEGER NOT NULL,
    runs_per_copy      INTEGER NOT NULL,
    material_efficiency INTEGER NOT NULL DEFAULT 0,
    updated_at         REAL NOT NULL,
    PRIMARY KEY (corporation_id, offer_id)
);

-- Public contracts, for what a BLUEPRINT COPY actually sells for.
--
-- The maintainer, 2026-11-26: a copy that isn't worth building may still be worth
-- selling, and copies can only be sold by contract -- there is no market
-- order for them. So the only honest source for a copy's resale value
-- is the contract market, and ESI publishes it: the public items
-- endpoint carries is_blueprint_copy, runs and ME, which the
-- character-contracts items endpoint does NOT.
--
-- Separate from `contracts`, which holds contracts this account is a
-- party to. These are everyone's. They are kept apart because the two
-- have different lifetimes and different trust: `contracts` is a
-- permanent record of what happened to the maintainer and is never pruned,
-- whereas these are a market snapshot that churns as contracts expire.
CREATE TABLE IF NOT EXISTS public_contracts (
    contract_id        INTEGER PRIMARY KEY,
    region_id          INTEGER NOT NULL,
    type               TEXT,
    price              REAL,
    volume             REAL,
    date_issued        TEXT,
    date_expired       TEXT,
    start_location_id  INTEGER,
    first_seen_at      REAL NOT NULL,
    -- Updated every time the region listing includes this contract.
    -- THIS IS WHAT MAKES AN OBSERVATION CURRENT. A contract that has
    -- been accepted stops appearing in the listing immediately, without
    -- its date_expired having passed, so expiry alone cannot tell a
    -- live ask from a completed sale. Stored contracts outnumbered the
    -- live listing by about 4,000 on the first real scan, and every one
    -- of those was pricing a copy nobody could still buy.
    last_listed_at     REAL,
    -- NULL until the contents have been read. Contents cannot change
    -- after a contract is created, so this is what keeps the expensive
    -- per-contract items call a ONE-OFF per contract rather than a cost
    -- paid on every scan.
    items_fetched_at   REAL,
    -- Set when the items call returned 404: the contract finished or
    -- expired between the region list and the items read. An ordinary
    -- race, recorded so it is not asked about again on every scan.
    items_unavailable  INTEGER NOT NULL DEFAULT 0
);

-- When each region's contract listing was last read in full.
--
-- An observation only counts if its contract was present in that pass,
-- which is how a contract that has already been ACCEPTED stops pricing
-- a copy: it vanishes from the listing at once, while its date_expired
-- is still in the future.
--
-- This exists as its own row rather than being derived from
-- MAX(last_listed_at) because the derived version was fragile in
-- exactly the way that matters: storing a PARTIAL listing bumped the
-- maximum and silently invalidated every contract from the real pass,
-- turning a full set of observations into none. A recorded pass time
-- with a >= comparison cannot do that -- a later partial write adds
-- contracts without disqualifying the others.
CREATE TABLE IF NOT EXISTS public_contract_passes (
    region_id  INTEGER PRIMARY KEY,
    listed_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS public_contract_items (
    contract_id         INTEGER NOT NULL,
    record_id           INTEGER NOT NULL,
    type_id             INTEGER NOT NULL,
    quantity            INTEGER,
    is_included         INTEGER,
    is_blueprint_copy   INTEGER,
    runs                INTEGER,
    material_efficiency INTEGER,
    time_efficiency     INTEGER,
    PRIMARY KEY (contract_id, record_id)
);

CREATE INDEX IF NOT EXISTS idx_public_contract_items_type
    ON public_contract_items(type_id);
CREATE INDEX IF NOT EXISTS idx_public_contracts_pending
    ON public_contracts(region_id, items_fetched_at);

CREATE TABLE IF NOT EXISTS contracts (
    contract_id          INTEGER PRIMARY KEY,
    seen_by_character_id INTEGER,
    issuer_id            INTEGER,
    issuer_corporation_id INTEGER,
    assignee_id          INTEGER,
    acceptor_id          INTEGER,
    type                 TEXT,
    status               TEXT,
    title                TEXT,
    for_corporation      INTEGER,
    availability         TEXT,
    date_issued          TEXT,
    date_expired         TEXT,
    date_accepted        TEXT,
    date_completed       TEXT,
    price                REAL,
    reward               REAL,
    collateral           REAL,
    buyout               REAL,
    volume               REAL,
    days_to_complete     INTEGER,
    start_location_id    INTEGER,
    end_location_id      INTEGER,
    first_seen_at        REAL,
    last_seen_at         REAL,
    -- NULL until this contract's items have been read. Items cannot
    -- change after a contract is created, so this is what stops the
    -- hourly-cached items endpoint being re-read on every sync.
    items_fetched_at     REAL
);

-- Matches the "what completed in this window" queries every contract
-- report starts from.
CREATE INDEX IF NOT EXISTS idx_contracts_completed ON contracts(date_completed);
CREATE INDEX IF NOT EXISTS idx_contracts_status ON contracts(status);

-- contract_items: what was actually in a contract. Fetched ONCE per
-- contract and never refetched -- a contract's contents cannot change
-- after it is created, and ESI caches this endpoint for an hour, so
-- re-reading it would be pure waste. items_fetched_at on the parent is
-- how "already have these" is decided.
--
-- is_included distinguishes the two sides of an item exchange: items
-- being GIVEN by the issuer (1) from items being ASKED FOR in return
-- (0). Folding those together would value a trade at the sum of both
-- halves.
CREATE TABLE IF NOT EXISTS contract_items (
    record_id       INTEGER PRIMARY KEY,
    contract_id     INTEGER NOT NULL,
    type_id         INTEGER NOT NULL,
    quantity        INTEGER NOT NULL,
    is_included     INTEGER,
    is_singleton    INTEGER,
    raw_quantity    INTEGER,
    FOREIGN KEY (contract_id) REFERENCES contracts(contract_id)
);

CREATE INDEX IF NOT EXISTS idx_contract_items_contract ON contract_items(contract_id);

-- character_industry_jobs: mirrors GET /characters/{id}/industry/jobs/
-- (needs esi-industry.read_character_jobs.v1). Synced with
-- include_completed=True (see esi_client.fetch_character_industry_jobs) so
-- this holds recently-delivered jobs too, not just active ones -- see
-- manufactured_lots.py for what a 'delivered' manufacturing row here is
-- used for.
CREATE TABLE IF NOT EXISTS character_industry_jobs (
    job_id           INTEGER PRIMARY KEY,
    -- job_id is globally unique across characters (CCP's own job-ID
    -- space), so it stays the primary key unchanged; character_id is a
    -- plain scoping column, same reasoning as character_blueprints above.
    character_id     INTEGER NOT NULL,
    activity_id      INTEGER NOT NULL,  -- 1=manufacturing, 3=TE research,
                                         -- 4=ME research, 5=copying,
                                         -- 8=invention, 9=reaction
    blueprint_type_id INTEGER NOT NULL,
    -- The SPECIFIC owned blueprint instance (character_blueprints.item_id)
    -- that ran this job -- ESI's response has always included this, it
    -- just wasn't captured here until manufactured_lots.py needed a way to
    -- look up (best-effort) what ME this particular job actually ran at,
    -- by joining back to character_blueprints IF that exact instance is
    -- still owned. NULL for jobs synced before this column existed.
    blueprint_id     INTEGER,
    product_type_id  INTEGER,
    runs             INTEGER NOT NULL,
    status           TEXT NOT NULL,     -- active/paused/ready/delivered/...
    start_date       TEXT NOT NULL,
    end_date         TEXT NOT NULL,     -- when it finishes, not when it is
                                        -- delivered; that's this one:
    completed_date   TEXT,
    facility_id      INTEGER,
    cost             REAL,
    FOREIGN KEY (character_id) REFERENCES characters(character_id)
);

-- Matches get_job_slot_status()'s per-character slot-usage COUNT(*) and
-- manufactured_lots.sync_manufactured_lots' per-character delivered-job
-- scan, both run on every Production page load / refresh cycle.
CREATE INDEX IF NOT EXISTS idx_character_industry_jobs_character_id ON character_industry_jobs(character_id);

-- sde_blueprint_materials / sde_blueprint_products / sde_activity_skills:
-- blueprint RECIPES (what materials an activity consumes, what it
-- produces, what skills it needs) are NOT available from live ESI at all
-- -- they only exist in CCP's Static Data Export (SDE), refreshed roughly
-- once per game patch, not per-request. These three tables are loaded
-- (and periodically refreshed) by sde_import.py, run standalone -- see
-- that file's module docstring for why it pulls from EVE Ref's
-- reference-data API rather than a raw SDE download.
CREATE TABLE IF NOT EXISTS sde_blueprint_materials (
    blueprint_type_id  INTEGER NOT NULL,
    activity_id        INTEGER NOT NULL,
    material_type_id   INTEGER NOT NULL,
    quantity            INTEGER NOT NULL,
    PRIMARY KEY (blueprint_type_id, activity_id, material_type_id)
);

-- sde_ores / sde_type_materials: what one PORTION of a type reprocesses
-- into, and the ore metadata needed to use that (the maintainer, 2026-10-15:
-- "Would there be a way convert minerals needed for production into the
-- raw ore instead? Raw ore can be compressed and moved around a lot
-- easier and be refined into the minerals at the production location").
--
-- Like the blueprint recipe tables above, none of this is in live ESI --
-- it's SDE data, loaded by sde_import.py from EVE Ref.
--
-- portion_size is the refining batch (100 for ore; refining always
-- happens in whole portions, which is why the ore solver works in
-- portions rather than units). reprocessing_skill_type_id comes from
-- dogma attribute 790 on the ore itself, so the ore-group skill bonus is
-- read from the game's own data rather than a hardcoded ore->skill table
-- -- CCP replaced the per-ore skills with grouped ones (Simple Ore
-- Processing, Coherent Ore Processing, ...) and a hardcoded mapping
-- would have been stale on arrival.
-- build_plan_items: what the maintainer INTENDS to build (2026-10-15: "I would
-- [like] a shopping list of what I am going to build, but I usually have
-- to build it in batches and lose track of what I need to make").
--
-- One row per finished item he wants, with a target quantity. How much is
-- already done is NOT stored here -- it's derived from his real delivered
-- industry jobs (see build_plan.progress_for). Storing it would mean a
-- number that drifts the moment a job is delivered outside the app, which
-- is exactly the losing-track problem this is meant to end.
--
-- quantity_offset is the manual correction for stock that exists but no
-- job in the window explains: a batch built before the plan item was
-- added, or bought rather than made. Added rather than letting him edit
-- the target, so the target still says what he set out to do.
CREATE TABLE IF NOT EXISTS build_plan_items (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    product_type_id     INTEGER NOT NULL,
    target_quantity     INTEGER NOT NULL,
    quantity_offset     INTEGER NOT NULL DEFAULT 0,
    assigned_character_id INTEGER,       -- NULL = use the suggestion
    note                TEXT,
    created_at          REAL NOT NULL,
    archived_at         REAL,            -- set when he retires a line
    -- Where he intends to build this (the maintainer, 2026-10-25). NULL means
    -- "wherever", which is how every line created before this existed
    -- behaves and stays the honest default for a line he hasn't
    -- pinned: material is then counted wherever he owns it.
    build_location_id   INTEGER,
    -- The decryptor to invent it with, a key of industry_calculator's
    -- DECRYPTORS, or NULL for none (2026-12-24).
    decryptor           TEXT,
    -- 1 while the best one has yet to be picked, for want of prices to pick by
    -- (2026-12-29): build_plan.pick_decryptors.
    decryptor_to_pick   INTEGER NOT NULL DEFAULT 0,
    -- The hub it is made for, by name (2026-12-25), when that is another than
    -- the one the Build Plan prices at. NULL is that one.
    sell_hub            TEXT,
    -- 1 when it isn't made to be sold but for his own builds (2026-12-27):
    -- a component, or a Tech 1 item that goes into a Tech 2 one.
    own_use             INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_build_plan_items_product
    ON build_plan_items (product_type_id);

CREATE TABLE IF NOT EXISTS sde_ores (
    type_id                      INTEGER PRIMARY KEY,
    name                         TEXT NOT NULL,
    portion_size                 INTEGER NOT NULL,
    volume                       REAL,
    is_compressed                INTEGER NOT NULL DEFAULT 0,
    reprocessing_skill_type_id   INTEGER
);

CREATE TABLE IF NOT EXISTS sde_type_materials (
    type_id           INTEGER NOT NULL,
    material_type_id  INTEGER NOT NULL,
    quantity          INTEGER NOT NULL,   -- per ONE portion_size of type_id
    PRIMARY KEY (type_id, material_type_id)
);

CREATE INDEX IF NOT EXISTS idx_sde_type_materials_material
    ON sde_type_materials (material_type_id);

-- Per-station refining setup (the maintainer, 2026-10-15: he refines at the
-- production station, and the station half of the yield formula is the
-- half ESI cannot tell us). base_rate is the station's own equipment
-- rate (0.50 for an NPC station or a plain Upwell; higher for an
-- Athanor/Tatara, and higher again with reprocessing rigs). tax_rate is
-- what the owner takes off the top. implant_bonus is the Zainou
-- 'Beancounter' slot-8 implant, 0 / 0.01 / 0.02 / 0.04.
CREATE TABLE IF NOT EXISTS refining_stations (
    location_id    INTEGER PRIMARY KEY,
    base_rate      REAL NOT NULL,
    tax_rate       REAL NOT NULL DEFAULT 0.0,
    implant_bonus  REAL NOT NULL DEFAULT 0.0
);

-- market_venues: the broker fee charged where you actually place orders
-- (the maintainer, 2026-10-21, after a fee audit turned this up).
--
-- EVE charges the broker fee two different ways and the app only knew
-- one of them:
--
--   * NPC STATION -- 3% reduced by Broker Relations (0.3 percentage
--     points per level) and by standings. Derived from synced skills, so
--     nothing needs storing and these get no row here.
--
--   * UPWELL STRUCTURE -- the owner sets the rate, and BROKER RELATIONS
--     HAS NO EFFECT AT ALL. A fixed 0.5% SCC surcharge is added on top.
--     None of that is in ESI, so the owner's rate is the one number the
--     app has to be told.
--
-- broker_fee_rate is the OWNER'S posted rate as a fraction (0.003 for a
-- structure advertising 0.3%); the SCC surcharge is added when the
-- effective rate is computed, not stored, so a change to that constant
-- doesn't need every row rewritten.
CREATE TABLE IF NOT EXISTS market_venues (
    location_id      INTEGER PRIMARY KEY,
    broker_fee_rate  REAL NOT NULL,
    note             TEXT
);

-- charged_broker_rates: the broker rate EVE last really charged at each
-- station, worked out from the wallet and the order log by
-- arbitrage_calculator.note_charged_broker_rates. Kept, not worked out when
-- asked, because only an open order says which station it is at.
--
-- Unlike market_venues this is measured, for NPC stations too, and nobody
-- types it. For a player structure it is the owner's rate, before the SCC
-- surcharge, which EVE charges separately.
CREATE TABLE IF NOT EXISTS charged_broker_rates (
    location_id      INTEGER PRIMARY KEY,
    broker_fee_rate  REAL NOT NULL,
    charged_at       TEXT NOT NULL
);

-- sde_blueprints: the per-blueprint facts that aren't per-activity.
--
-- Just one column so far, and it earns the table twice over
-- (JOB_COUNT_PLAN.md, 2026-10-26): max_production_limit is the most runs
-- a SINGLE industry job can take, and also the most runs a single COPY
-- can be made with. Without it the app cannot say how many separate jobs
-- a batch really costs -- a blueprint original would read as "one job"
-- for any quantity, which under-reports the work by however many times
-- the cap divides into it.
--
-- EVE Ref has served this all along (it is a top-level field on
-- /blueprints/{type_id}); sde_import.py fetched it and threw it away
-- until this table existed. NULL or a missing row means "not imported
-- yet" -- the job-count code treats that as an unknown ceiling and says
-- so, rather than assuming there isn't one.
-- batch_forecasts: what was expected of one manufacturing job, per unit,
-- to hold against what it earned (2026-12-25). See turned_out.py.
--
-- Written once, when the job is first seen, and never again: prices move,
-- and what they said THEN can't be asked for later. from_history is 1 when it
-- was worked out afterwards from the daily prices of the days before. A job
-- without a row is one there are no prices for.
--
-- The job's own dates and cost are here because EVE forgets a job after 90
-- days, and the two job tables with it. start_date and job_cost are NULL for
-- one it had forgotten already.
CREATE TABLE IF NOT EXISTS batch_forecasts (
    job_id        INTEGER PRIMARY KEY,
    noted_at      REAL NOT NULL,
    from_history  INTEGER NOT NULL,
    hub_name      TEXT NOT NULL,
    start_date    TEXT,
    end_date      TEXT NOT NULL,
    job_cost      REAL,            -- of the whole job, as EVE charged it
    price         REAL NOT NULL,   -- what one was expected to sell for
    fee_rate      REAL NOT NULL,
    materials     REAL NOT NULL,
    install       REAL NOT NULL,
    invention     REAL NOT NULL    -- of the copy; 0 when it wasn't invented
);

-- build_economics_cache: "is this still worth building" per product,
-- per hub, with the time it was worked out.
--
-- The Build Plan is a page the maintainer opens constantly, and pricing a batch
-- costs ESI calls whenever the shared 5-hub snapshot is cold (see
-- BUILD_PROFITABILITY_PLAN.md, decision 5). Recomputing on every render
-- would make the page expensive in exactly the way he would notice; not
-- computing at all would leave it blank most of the time. So the answer
-- is stored with its timestamp, the page shows how old it is, and
-- refreshing it is either free (snapshot warm) or something he asks for.
--
-- payload is the whole economics dict as JSON, minus the per-material
-- lines: those are big, they change every time, and nothing renders
-- them yet.
CREATE TABLE IF NOT EXISTS build_economics_cache (
    product_type_id  INTEGER NOT NULL,
    hub_name         TEXT NOT NULL,
    computed_at      REAL NOT NULL,
    priced           INTEGER NOT NULL,
    reason           TEXT,
    payload          TEXT NOT NULL,
    PRIMARY KEY (product_type_id, hub_name)
);

CREATE TABLE IF NOT EXISTS sde_blueprints (
    blueprint_type_id     INTEGER PRIMARY KEY,
    max_production_limit  INTEGER
);

-- sde_activity_times: how long ONE RUN of each activity takes, in seconds,
-- before skills and TE: industry_calculator/job_time.py. EVE Ref has served
-- this all along too, and it was thrown away until 0.6.0. A blueprint with
-- no row at all hasn't been asked about: sde_import.import_times does that.
CREATE TABLE IF NOT EXISTS sde_activity_times (
    blueprint_type_id  INTEGER NOT NULL,
    activity_id        INTEGER NOT NULL,
    seconds            REAL NOT NULL,
    PRIMARY KEY (blueprint_type_id, activity_id)
);

CREATE TABLE IF NOT EXISTS sde_blueprint_products (
    blueprint_type_id  INTEGER NOT NULL,
    activity_id        INTEGER NOT NULL,
    product_type_id    INTEGER NOT NULL,
    quantity            INTEGER NOT NULL,
    probability         REAL,  -- invention only; NULL for deterministic activities
    PRIMARY KEY (blueprint_type_id, activity_id, product_type_id)
);

CREATE TABLE IF NOT EXISTS sde_activity_skills (
    blueprint_type_id  INTEGER NOT NULL,
    activity_id        INTEGER NOT NULL,
    skill_type_id       INTEGER NOT NULL,
    level               INTEGER NOT NULL,
    PRIMARY KEY (blueprint_type_id, activity_id, skill_type_id)
);

-- industry_cost_indices: mirrors GET /industry/systems/ (public, no auth) --
-- per-solar-system, per-activity cost index used to estimate job install
-- cost. Refreshed periodically (these move slowly), not per-request.
CREATE TABLE IF NOT EXISTS industry_cost_indices (
    system_id     INTEGER NOT NULL,
    activity_name TEXT NOT NULL,  -- e.g. "manufacturing", "reaction"
    cost_index    REAL NOT NULL,
    fetched_at    REAL NOT NULL,
    PRIMARY KEY (system_id, activity_name)
);

-- ---------------------------------------------------------------------------
-- Station trading's "Quick Haul" substrategy (a nearby-station instant
-- flip -- buy an existing sell order at one station, immediately haul it a
-- few jumps to fill an existing buy order at another) needs to answer
-- "which systems are within N jumps of this hub?" ESI has no direct
-- radius-search endpoint for that, so these tables build and permanently
-- cache the underlying stargate connectivity graph one BFS hop at a time
-- (see market_universe.get_systems_within_jumps /
-- ensure_system_adjacency_cached). Universe topology never changes, so
-- once a system's neighbors are resolved they never need refetching --
-- same reasoning as jump_routes above.
-- ---------------------------------------------------------------------------

-- system_adjacency: direct stargate-hop edges between systems (both ends
-- of a gate get their own row since each system independently lists its
-- own stargates).
CREATE TABLE IF NOT EXISTS system_adjacency (
    system_id           INTEGER NOT NULL,
    neighbor_system_id  INTEGER NOT NULL,
    PRIMARY KEY (system_id, neighbor_system_id)
);

-- system_adjacency_resolved: marks a system as already having had ALL its
-- stargates resolved (even if that turned out to be zero -- a handful of
-- systems have no stargates at all) -- lets the BFS tell "never checked"
-- apart from "checked, no neighbors" without a sentinel row in the table
-- above.
CREATE TABLE IF NOT EXISTS system_adjacency_resolved (
    system_id INTEGER PRIMARY KEY
);

-- system_constellations / constellations: region_id isn't on ESI's system
-- endpoint directly -- it's system -> constellation -> region, so this is
-- the two-hop lookup chain needed to know which regions a jump-radius
-- search into "any station within N jumps" actually spans (used to decide
-- which extra regions' order books Quick Haul needs to fetch beyond the
-- hub's own home region).
CREATE TABLE IF NOT EXISTS system_constellations (
    system_id         INTEGER PRIMARY KEY,
    constellation_id  INTEGER
);

CREATE TABLE IF NOT EXISTS constellations (
    constellation_id INTEGER PRIMARY KEY,
    region_id         INTEGER
);

-- ---------------------------------------------------------------------------
-- character_assets: the character's real current inventory, mirroring GET
-- /characters/{id}/assets/ (needs esi-assets.read_assets.v1). Unlike
-- transactions/journal_entries, this is NOT append-only history -- it's a
-- full current-state snapshot, wholesale-replaced on every /refresh (see
-- esi_client.store_character_assets), because assets can move, merge,
-- split, or vanish entirely with no trace of "what changed since last
-- time". Used by report.get_holdings_with_cost_basis to cap the
-- transaction-derived "Current Holdings" figure at what's actually still
-- owned -- see that function's docstring for why those two numbers
-- diverge.
--
-- location_id is NOT necessarily a station/structure -- for an asset
-- nested inside a container, ship, or another asset, location_id is that
-- parent asset's own item_id instead (location_type = "item"). That's why
-- this deliberately has no FK to stations(location_id): a huge share of
-- rows would violate it.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS character_assets (
    item_id             INTEGER PRIMARY KEY,
    -- item_id is globally unique across characters, same reasoning as
    -- character_blueprints/character_industry_jobs above -- character_id
    -- is a plain scoping column. store_character_assets' full-table
    -- DELETE (see esi_client.py) is now scoped to `WHERE character_id =
    -- ?` instead of wiping every character's assets on each one's sync.
    character_id        INTEGER NOT NULL,
    type_id             INTEGER NOT NULL,
    location_id         INTEGER NOT NULL,
    location_flag       TEXT NOT NULL,
    location_type       TEXT NOT NULL,
    quantity            INTEGER NOT NULL,
    is_blueprint_copy   INTEGER NOT NULL DEFAULT 0,
    is_singleton        INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (character_id) REFERENCES characters(character_id),
    FOREIGN KEY (type_id) REFERENCES items(type_id)
);

CREATE INDEX IF NOT EXISTS idx_character_assets_character_id ON character_assets(character_id);

-- personal_holdings: type_ids manually flagged "Personal / Not for sale"
-- (a ship you fly, a fitted-out spare, a stash you keep on hand) so
-- report.get_holdings_with_cost_basis can split them out of "Current
-- Holdings" -- both the "capital tied up" total and the breakeven-price
-- framing only make sense for stock you actually intend to sell. Manual
-- rather than auto-detected: ESI's character_assets.location_flag can
-- reliably identify fitted modules/rigs/drones (a slot/bay flag instead
-- of "Hangar"), but a ship or spare module just sitting in the hangar for
-- personal use is indistinguishable from sale stock over the API -- only
-- the player knows intent. Deliberately NOT consulted by
-- report._get_reconciled_holdings_by_type() or anything that reads it
-- directly for cost-basis purposes (e.g.
-- industry_calculator.price_materials) -- tagging an item "not for sale"
-- doesn't erase what you paid for it as real material cost basis.
CREATE TABLE IF NOT EXISTS personal_holdings (
    type_id    INTEGER PRIMARY KEY,
    tagged_at  REAL NOT NULL,
    FOREIGN KEY (type_id) REFERENCES items(type_id)
);

-- market_history_cache: a short rolling-average of ESI's per-region daily
-- trade history (order_count / volume), per (region_id, type_id) -- ESI
-- itself only refreshes this data once a day, so fetched_at (epoch
-- seconds, same convention as industry_cost_indices above) just needs a
-- ~24h TTL, not per-scan freshness. Used by station_trading's margin-trade
-- liquidity filter to require an item actually turns over at a decent
-- rate, not just that its current resting spread happens to look wide.
CREATE TABLE IF NOT EXISTS market_history_cache (
    region_id         INTEGER NOT NULL,
    type_id           INTEGER NOT NULL,
    avg_daily_volume  REAL NOT NULL,
    avg_daily_orders  REAL NOT NULL,
    fetched_at        REAL NOT NULL,
    PRIMARY KEY (region_id, type_id)
);

-- market_history / market_history_sync: the Trends page's own persisted
-- copy of ESI's full daily market history (average/highest/lowest price,
-- order_count, volume) per (region_id, type_id, date) -- covering up to
-- the ~13 months ESI itself keeps. This is a DIFFERENT, independent cache
-- from market_history_cache above: that one hits the exact same ESI
-- endpoint but immediately collapses it down to a 7-day rolling average
-- for station_trading's liquidity filter and keeps no prices or per-day
-- rows at all. Neither mechanism touches the other's table, so the
-- liquidity filter's behavior is unaffected by this feature existing.
-- market_history_sync tracks per-(region,item) when it was last pulled
-- from ESI, since ESI only publishes a new day's entry once per UTC day --
-- a ~24h TTL (see market_history.SYNC_TTL_SECONDS) is as fresh as this
-- data ever gets.
CREATE TABLE IF NOT EXISTS market_history (
    region_id      INTEGER NOT NULL,
    type_id        INTEGER NOT NULL,
    date           TEXT NOT NULL,
    average_price  REAL,
    highest_price  REAL,
    lowest_price   REAL,
    order_count    INTEGER,
    volume         INTEGER,
    PRIMARY KEY (region_id, type_id, date),
    FOREIGN KEY (type_id) REFERENCES items(type_id)
);

CREATE TABLE IF NOT EXISTS market_history_sync (
    region_id   INTEGER NOT NULL,
    type_id     INTEGER NOT NULL,
    fetched_at  REAL NOT NULL,
    PRIMARY KEY (region_id, type_id)
);

-- cargo_profiles: named ship/fit cargo capacities you've saved (e.g.
-- "Badger: 4000", "Freighter: 60000") so the Arbitrage scan form can offer
-- a dropdown that fills in cargo_m3 instead of retyping a raw number every
-- time. Deliberately user-managed data, not a hardcoded table of stock
-- ship stats -- real capacity depends on fittings/rigs/skills too, which
-- this app has no way to know, so the user just tells it directly.
-- cargo_m3 is INTEGER, not REAL -- matches the raw cargo_m3 form field and
-- arbitrage_scan()'s int(request.form.get("cargo_m3")) elsewhere in this
-- app. A REAL column looks harmless but SQLite's REAL type affinity
-- silently coerces whole-number values into floats on storage (e.g. 4000
-- read back as 4000.0), which then serializes into the "Ship" dropdown's
-- data-m3 HTML attribute as "4000.0" -- int("4000.0") raises ValueError,
-- so submitting a scan after picking a profile would 500. Caught by a
-- real headless-browser test of the rendered dropdown, not by Python-only
-- checks (this is the same class of bug as the getDirectRows sorting
-- issue found earlier -- browser-observable behavior that a syntax or
-- render check alone won't catch).
CREATE TABLE IF NOT EXISTS cargo_profiles (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL UNIQUE,
    cargo_m3   INTEGER NOT NULL
);

-- app_settings: small generic key/value store for user-set app
-- preferences that need to persist across restarts, without a dedicated
-- table per setting. First (and so far only) use: "auto_refresh_enabled"
-- (see app.is_auto_refresh_enabled/set_auto_refresh_enabled) -- the maintainer,
-- 2026-08-27: a checkbox to turn off the automatic background ESI
-- refresh, on by default. Values are stored as TEXT ("1"/"0") rather than
-- relying on SQLite's INTEGER affinity so this table can hold non-boolean
-- settings later too without a schema change.
CREATE TABLE IF NOT EXISTS app_settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

-- ---------------------------------------------------------------------------
-- CORPORATION-OWNED INVENTORY (the maintainer, 2026-10-02: "I do want the ability to
-- see corp hangars... I will mostly pull the items all from the corp
-- hangar, but I want the option to turn it off as well.")
--
-- Why these are SEPARATE tables rather than extra rows in
-- character_assets/character_blueprints, which have the same shape:
--
--   1. Different OWNER. A corp-owned item belongs to the corporation, not
--      to any character -- when you move something into a corp hangar,
--      EVE transfers ownership and it disappears from
--      /characters/{id}/assets/ entirely. character_assets.character_id is
--      NOT NULL with an FK to characters, so there is no honest value to
--      put there for a corp row. Faking one (the Director whose token
--      fetched it) would make the per-character scoping that
--      report._get_reconciled_holdings_by_type and get_buildable_now rely
--      on silently wrong -- one character would appear to personally own
--      the entire corp hangar.
--   2. Different SYNC CADENCE and failure mode. These come from
--      /corporations/{id}/assets/ and /corporations/{id}/blueprints/,
--      which ESI gates behind the Director role specifically (not
--      Accountant, not Factory Manager -- there's a long-standing open
--      request to relax that which CCP hasn't acted on). A non-Director
--      token 403s on both. Keeping them in their own tables means that
--      failure can't truncate or half-overwrite the character data, which
--      store_character_assets' full DELETE-then-reinsert otherwise would.
--   3. Different COST BASIS story. This app never syncs the corp wallet,
--      so corp stock has no lots and no purchase price on record -- it is
--      structurally "stock you have that has no cost basis", which is
--      exactly report._get_untracked_asset_qty_by_type's existing
--      concept. Corp stock deliberately does NOT feed personal Holdings
--      or "capital tied up": that figure is about YOUR ISK, and corp ISK
--      isn't yours. See that function's docstring.
--
-- Both tables are keyed on corporation_id rather than character_id, and
-- both are gated at read time on app.CORP_ASSETS_SETTING_KEY -- the
-- toggle. The data staying on disk while the toggle is off is deliberate:
-- flipping it back on shouldn't require a full re-sync to see anything.
-- ---------------------------------------------------------------------------

-- corporations: just enough to put a NAME on corp-owned rows in the UI.
-- Populated from the PUBLIC GET /corporations/{id}/ endpoint (no scope, no
-- role), the same way stations/items are name-cached elsewhere in this
-- app. characters.corporation_id points here.
CREATE TABLE IF NOT EXISTS corporations (
    corporation_id  INTEGER PRIMARY KEY,
    name            TEXT NOT NULL,
    ticker          TEXT,
    fetched_at      REAL NOT NULL,
    jobs_fetched_at REAL,
    -- jobs_fetched_at (2026-10-26): the THIRD corp endpoint's own
    -- freshness. Assets and blueprints need Director; industry jobs needs
    -- Factory Manager, and a character can hold one without the other --
    -- so "corp data is syncing" was never one fact. Without this column a
    -- permanently-403ing jobs call was the one corp failure nothing could
    -- report: the row count simply stops moving, delivered jobs stop
    -- arriving, and the Build Plan's progress quietly freezes while every
    -- other corp figure stays current.
    -- SYNC HEALTH (2026-10-03). fetched_at above is only the NAME lookup,
    -- which is public and basically always works -- it says nothing about
    -- whether the corp's actual contents are current.
    --
    -- The problem these solve: corporation_assets/corporation_blueprints are
    -- replaced wholesale on a SUCCESSFUL sync and otherwise left alone, and
    -- ESI gates both endpoints on the Director role, so a permanent 403 is an
    -- ordinary state. Without these columns a last-good snapshot was credited
    -- as current stock indefinitely -- lose the Director role, or empty the
    -- hangar while every sync 403s, and the shopping list would go on saying
    -- "buy 0 Tritanium" for material that isn't there any more.
    --
    -- sync_failures counts CONSECUTIVE failed attempts since the last
    -- success, and is the signal the read path actually gates on. Deliberately
    -- NOT a clock-age check on the timestamps: this app only syncs while it's
    -- running, so after a night with the app closed every snapshot is hours
    -- old while being perfectly valid, and an age test would drop the corp
    -- hangar on the first page load each morning and then restore it seconds
    -- later. "The last N attempts failed" is true only when something is
    -- actually wrong.
    --
    -- The timestamps are kept for the UI: "last synced 3 days ago" is what
    -- makes an exclusion explicable rather than mysterious.
    assets_fetched_at      REAL,
    blueprints_fetched_at  REAL,
    sync_failures          INTEGER NOT NULL DEFAULT 0
);

-- corporation_assets: mirrors GET /corporations/{corporation_id}/assets/
-- (needs esi-assets.read_corporation_assets.v1 AND the Director role).
-- Same column shape as character_assets, same full-snapshot-replace
-- semantics (see store_corporation_assets) and the same reason for having
-- no FK on location_id -- a nested asset's location_id is its PARENT
-- asset's item_id, not a station.
--
-- location_flag is stored but deliberately NOT filtered on. The maintainer's call,
-- 2026-10-02, asked for "everything corp-owned at the station" rather
-- than just the seven numbered hangar divisions (CorpSAG1..CorpSAG7), so
-- corp deliveries and cargo sitting in corp ships count too. The column
-- is kept because it's the only thing that can tell those apart later if
-- that call ever changes, and because it's genuinely useful when a
-- material total looks wrong and you need to know where ESI thinks it is.
CREATE TABLE IF NOT EXISTS corporation_assets (
    item_id             INTEGER PRIMARY KEY,
    corporation_id      INTEGER NOT NULL,
    type_id             INTEGER NOT NULL,
    location_id         INTEGER NOT NULL,
    location_flag       TEXT NOT NULL,
    location_type       TEXT NOT NULL,
    quantity            INTEGER NOT NULL,
    is_blueprint_copy   INTEGER NOT NULL DEFAULT 0,
    is_singleton        INTEGER NOT NULL DEFAULT 0,
    FOREIGN KEY (corporation_id) REFERENCES corporations(corporation_id),
    FOREIGN KEY (type_id) REFERENCES items(type_id)
);

CREATE INDEX IF NOT EXISTS idx_corporation_assets_corporation_id
    ON corporation_assets(corporation_id);

-- corporation_blueprints: mirrors GET
-- /corporations/{corporation_id}/blueprints/ (needs
-- esi-corporations.read_blueprints.v1 AND, again, Director).
-- Same quantity sentinels as character_blueprints: -1 = BPO, -2 = BPC,
-- and runs == -1 on a BPC means genuinely unlimited runs.
CREATE TABLE IF NOT EXISTS corporation_blueprints (
    item_id                 INTEGER PRIMARY KEY,
    corporation_id          INTEGER NOT NULL,
    type_id                 INTEGER NOT NULL,
    location_id             INTEGER NOT NULL,
    location_flag           TEXT,
    quantity                INTEGER NOT NULL,  -- -1 = BPO, -2 = BPC
    material_efficiency     INTEGER NOT NULL,
    time_efficiency         INTEGER NOT NULL,
    runs                    INTEGER,  -- -1 for BPOs (unlimited)
    FOREIGN KEY (corporation_id) REFERENCES corporations(corporation_id),
    FOREIGN KEY (type_id) REFERENCES items(type_id)
);

CREATE INDEX IF NOT EXISTS idx_corporation_blueprints_corporation_id
    ON corporation_blueprints(corporation_id);


-- corporation_industry_jobs: mirrors GET /corporations/{id}/industry/jobs/
-- (needs esi-industry.read_corporation_jobs.v1 AND the **Factory Manager**
-- role -- a DIFFERENT role from the Director one the corp asset and
-- blueprint endpoints require, so a character can legitimately be able to
-- read one and not the other).
--
-- WHY THIS EXISTS (the maintainer, 2026-10-04). He reported the Overview's 24-hour
-- gross trading profit looking far too low: 7.6M against 82.1M of sell
-- revenue in the same window. The window was right; the problem was that
-- 36.3M of those sales were UNMATCHED -- stock sold with no recorded
-- purchase, which the profit figure deliberately excludes because there is
-- no cost basis to net against.
--
-- The cause was that /characters/{id}/industry/jobs/ returns only PERSONAL
-- jobs. With 408 corp blueprints against 48 personal ones, nearly all of
-- his manufacturing runs from corp blueprints as CORPORATION jobs, which
-- that endpoint never reports. No job record meant no synthetic cost-basis
-- transaction (see manufactured_lots), so every sale of that output had
-- nothing to match against. Measured on his data: 30 runs of Expanded
-- Cargohold II known to the app against 93 units sold.
--
-- job_id stays the primary key and is NOT namespaced per corporation:
-- it's CCP's own globally-unique job-ID space, the same reasoning
-- character_industry_jobs documents above. That also makes the two tables
-- safe to UNION and de-duplicate on job_id, which is how every consumer
-- reads them -- so if ESI ever did report one job through both endpoints,
-- it would be counted once rather than twice.
CREATE TABLE IF NOT EXISTS corporation_industry_jobs (
    job_id            INTEGER PRIMARY KEY,
    corporation_id    INTEGER NOT NULL,
    -- The character who PLACED the job. Kept because it's the only honest
    -- answer to two questions a corp job still raises per character: whose
    -- job slot it occupies (slots are per character even for corp jobs),
    -- and whose stock to price its materials against. NULL only if ESI
    -- somehow omits it.
    installer_id      INTEGER,
    activity_id       INTEGER NOT NULL,
    blueprint_type_id INTEGER NOT NULL,
    blueprint_id      INTEGER,
    product_type_id   INTEGER,
    runs              INTEGER NOT NULL,
    status            TEXT NOT NULL,
    start_date        TEXT NOT NULL,
    end_date          TEXT NOT NULL,
    completed_date    TEXT,
    facility_id       INTEGER,
    cost              REAL,
    FOREIGN KEY (corporation_id) REFERENCES corporations(corporation_id)
);

CREATE INDEX IF NOT EXISTS idx_corporation_industry_jobs_corporation_id
    ON corporation_industry_jobs(corporation_id);
-- Matches get_job_slot_status()'s per-installer slot count.
CREATE INDEX IF NOT EXISTS idx_corporation_industry_jobs_installer_id
    ON corporation_industry_jobs(installer_id);
