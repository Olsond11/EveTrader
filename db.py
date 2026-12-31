import contextlib
import datetime as _dt
import os
import shutil
import sqlite3
import threading
import time
from pathlib import Path


def _resolve_data_dir():
    """
    Real per-user, per-machine data directory for the SQLite database
    (the maintainer, 2026-08-31 -- PACKAGING_PLAN.md item 2: "Local data directory
    has to move"). DB_PATH used to be Path(__file__).parent / "eve_trader.db"
    -- fine for `python app.py` out of a dev checkout, but broken for a
    real installer in two distinct ways: PyInstaller's onefile mode runs
    the app out of a per-launch temp extraction dir that's deleted the
    moment the app closes (writing the DB there would silently lose every
    character's login and every trade ever recorded at the end of each
    run), and a standard install location like Program Files usually
    isn't writable by a normal, non-admin Windows account at all.

    %APPDATA%\\EveTrader\\ is the standard, always-writable, per-user
    location Windows apps use for exactly this. Falls back to a dotfile
    under the user's home directory when APPDATA isn't set -- not
    expected on a real Windows install, but keeps this working during
    development/testing on Linux or Mac, where APPDATA is never set.
    mkdir here is idempotent (exist_ok=True) and safe to run on every
    import.
    """
    appdata = os.getenv("APPDATA")
    base = Path(appdata) / "EveTrader" if appdata else Path.home() / ".eve_trader"
    base.mkdir(parents=True, exist_ok=True)
    return base


DATA_DIR = _resolve_data_dir()
DB_PATH = DATA_DIR / "eve_trader.db"
# Schema.sql is a read-only resource that ships WITH the app's code, not
# user data -- nothing ever writes to it, and (unlike the database) a
# PyInstaller onefile build can read it just fine out of its per-launch
# temp extraction dir for the life of that run. So, unlike DB_PATH, this
# deliberately stays relative to the code rather than moving to
# %APPDATA%.
SCHEMA_PATH = Path(__file__).parent / "Schema.sql"

# Old, pre-2026-08-31 location -- DB_PATH used to point here too. Kept as
# its own constant so migrate_legacy_data_directory() (below) can find
# and move forward any real database created before this change.
_LEGACY_DB_PATH = Path(__file__).parent / "eve_trader.db"

# The app's four on-disk JSON caches, which lived next to the code (same
# directory as this file) until 2026-09-16 -- exactly the same bug item 5
# of PACKAGING_PLAN.md fixed for the database and token files, just missed
# at the time because that pass was looking for USER DATA and these read
# as disposable caches. They aren't disposable enough: under a PyInstaller
# onefile build they'd be written into the per-launch temp extraction dir
# and thrown away on every single exit (so ESI's conditional-request ETags,
# the market group tree and the category scope would all be refetched from
# scratch every run -- minutes of extra requests, not seconds), and under a
# Program Files install the write would simply fail for a non-admin user.
# Now resolved under DATA_DIR by their owning modules:
#   category_cache.json         market_universe.CATEGORY_CACHE_PATH
#   etag_cache.json             market_universe.ETAG_CACHE_PATH
#   market_group_tree_cache.json    market_browser.GROUP_TREE_CACHE_PATH
#   market_prices_cache.json    industry_calculator.constants.MARKET_PRICES_CACHE_PATH
# All four legacy locations collapse to this one directory: market_universe.py
# and market_browser.py both sit beside db.py in the project root, and
# industry_calculator/constants.py resolved its own path via
# dirname(dirname(__file__)), i.e. that same root.
#
# This list is deliberately a plain list of filenames rather than importing
# those four constants (which would make db.py depend on half the app just
# to know what to move). test_cache_paths_in_data_dir.py asserts every real
# cache constant's filename appears here, so adding a fifth cache or
# renaming one can't silently skip migration.
_MIGRATED_CACHE_FILENAMES = (
    "category_cache.json",
    "etag_cache.json",
    "market_group_tree_cache.json",
    "market_prices_cache.json",
)
_LEGACY_CACHE_DIR = Path(__file__).parent


def migrate_legacy_cache_files():
    """
    One-time move of the JSON caches listed in _MIGRATED_CACHE_FILENAMES
    from their pre-2026-09-16 location (next to the code) into DATA_DIR.
    Called at app startup alongside migrate_legacy_data_directory().

    Same idempotent-by-absence pattern as the database and token
    migrations: the old file's absence from the old location IS the
    "already migrated" signal, so there's no flag to keep and this is
    cheap to call unconditionally on every startup.

    Unlike the database migration, this is per-file rather than
    all-or-nothing, and it skips (rather than overwrites) any cache that
    already exists at the new location -- these are four independent
    caches with no relationship to each other, so a half-finished move
    (disk full, file locked mid-copy) should leave the remaining files to
    be picked up on the next launch instead of aborting the rest.

    Worth moving at all rather than just letting them regenerate: on
    the maintainer's own machine etag_cache.json alone is ~236MB of already-fetched
    ESI responses, and leaving it behind would mean both re-fetching all
    of it AND stranding a 236MB orphan inside a OneDrive-synced folder.
    A failed move is logged and skipped, never raised -- a cache that
    can't be moved is a slow next scan, not a reason to fail startup.
    """
    for filename in _MIGRATED_CACHE_FILENAMES:
        legacy_path = _LEGACY_CACHE_DIR / filename
        new_path = Path(DATA_DIR) / filename
        if new_path.exists() or not legacy_path.exists():
            continue
        try:
            shutil.move(str(legacy_path), str(new_path))
        except OSError as e:
            print(f"Could not move cache {legacy_path} to {new_path} ({e}) -- it will be rebuilt as needed.")
            continue
        print(f"Migrated cache {filename} to {new_path}.")


def migrate_legacy_data_directory():
    """
    One-time move of the SQLite database from its pre-2026-08-31 location
    (next to db.py, in the project checkout) to DB_PATH's new home under
    %APPDATA%\\EveTrader\\. Called once at app startup (see app.py),
    before run_schema_migrations() opens the very first connection --
    otherwise run_schema_migrations would happily CREATE TABLE against a
    brand-new, empty database at the new location while a real one with
    every character's trade history still sat untouched at the old path.

    No-ops if DB_PATH already exists (already migrated, or a genuinely
    fresh install with nothing to move) or if there's no legacy file to
    move either. Moves the main .db file plus SQLite's -wal/-shm sidecar
    files if present -- this app doesn't force WAL mode, but a previous
    run or an external tool like DB Browser for SQLite could have left
    one, and leaving it behind would silently lose whatever committed-but
    -not-yet-checkpointed data it holds.

    Same reasoning as auth.ensure_legacy_character_migrated for why this
    is safe and cheap to call unconditionally on every startup rather
    than needing its own "have I done this before" flag: the old file's
    absence from its old location IS the "already migrated" signal.

    Reads the module-level DB_PATH through Path(...) rather than off the
    global directly -- sqlite3.connect() has always happily accepted a
    plain string too, and this project's own test suite routinely
    reassigns db.DB_PATH to a bare tempfile path string (not a Path) to
    point tests at a scratch database. Path(...) normalizes either case
    without changing what DB_PATH itself holds.
    """
    db_path = Path(DB_PATH)
    legacy_db_path = Path(_LEGACY_DB_PATH)
    if db_path.exists() or not legacy_db_path.exists():
        return
    for suffix in ("", "-wal", "-shm"):
        old = legacy_db_path.with_name(legacy_db_path.name + suffix)
        if old.exists():
            shutil.move(str(old), str(db_path.with_name(db_path.name + suffix)))
    print(f"Migrated database from {legacy_db_path} to {db_path}.")


# How long a connection waits for a lock before giving up. SQLite's
# Python default is 5 seconds, which is generous for one process and not
# nearly enough for two: a shopping-list build reads for several seconds
# while a contracts scan writes in a tight loop, and whichever one
# arrives second used to die with "database is locked".
BUSY_TIMEOUT_SECONDS = 30

# WAL is attempted ONCE per process, not per connection. It is a
# persistent property of the database file, so re-asserting it on every
# connect would be a wasted round trip on every query in the app.
#
# None = not yet attempted, True = on, False = attempted and refused.
_WAL_STATE = None


def _enable_wal(conn):
    """
    Switch the database to write-ahead logging, if it will have it.

    WHY. Under SQLite's default rollback journal a WRITER BLOCKS EVERY
    READER for the length of its transaction. That was survivable while
    only the Flask app touched the database. It stopped being survivable
    when the public-contracts scan started doing thousands of small
    write transactions from a SECOND process: a page that reads for a
    few seconds, running at the same time, waits behind every one of
    them and eventually fails with "database is locked" (the maintainer,
    2026-12-01, building a shopping list).

    Under WAL, readers and a writer do not block each other at all, which
    is exactly the shape of this app: one long-lived reader (the pages)
    and bursty writers (the syncs and scans).

    MAY LEGITIMATELY FAIL. WAL needs a filesystem with working shared
    memory, so it is refused on network shares and some synced folders.
    The database lives in %APPDATA% precisely because that is local, but
    a user can move it -- so a refusal is caught and the app carries on
    in the default mode rather than failing to start. It will be slower
    under contention, not broken, and the longer busy timeout above
    still applies.
    """
    global _WAL_STATE
    if _WAL_STATE is None:
        try:
            mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()
            _WAL_STATE = bool(mode) and str(mode[0]).lower() == "wal"
        except sqlite3.Error:
            _WAL_STATE = False
    if _WAL_STATE:
        # EVERY connection, unlike journal_mode above: that one is written
        # into the database file, this one is a setting of the connection
        # and starts again at FULL each time. Until 2026-12-22 it sat
        # behind the same once-per-process check, so only the first
        # connection the app ever opened had it.
        #
        # WAL's standard companion. FULL fsyncs on every commit, which
        # WAL does not need for durability against process crashes --
        # only against OS crashes -- and the write churn of a contracts
        # scan makes that cost real. Not set when WAL was refused, where
        # it WOULD weaken the guarantee that the rollback journal gives.
        try:
            conn.execute("PRAGMA synchronous = NORMAL")
        except sqlite3.Error:
            pass
    return _WAL_STATE


def journal_mode_state():
    """
    Whether WAL is on, for the diagnostics to report. None until the
    first connection has been opened.
    """
    return _WAL_STATE


# Connections finished with and waiting to be used again, for a thread that
# is inside reuse_connections(). Absent for every other thread.
_LOCAL = threading.local()


class _Connection(sqlite3.Connection):
    """
    A connection whose close() can mean "done with it for now".

    Every function in this app opens its own connection and closes it,
    which is a good habit and costs nothing until a page calls thirteen
    hundred of them: that was the Overview on 2026-12-22, and opening
    files was more than half the time it took. See reuse_connections.
    """
    idle = False
    path = None

    def close(self):
        waiting = getattr(_LOCAL, "waiting", None)
        if self.idle:
            return                      # closed twice; it is only one connection
        if waiting is None or self.path != str(DB_PATH):
            super().close()
            return
        # What a real close does with work that was never committed.
        if self.in_transaction:
            self.rollback()
        self.row_factory = None
        self.idle = True
        waiting.append(self)

    def really_close(self):
        super().close()

    def commit(self):
        super().commit()
        answers = getattr(_LOCAL, "answers", None)
        if answers:
            answers.clear()             # see remembered


@contextlib.contextmanager
def reuse_connections():
    """
    For the length of the block, on this thread only, a closed connection
    is kept and handed to the next caller instead of being opened again.
    Two in use at once are still two connections, so nothing about who
    sees whose uncommitted work changes.

    At the end EVERY connection opened inside is closed, including any whose
    owner never got to: an error between a write and its commit used to
    leave the database locked for everyone else, for as long as Python kept
    the error around.
    """
    if getattr(_LOCAL, "waiting", None) is not None:
        yield                           # already inside one
        return
    _LOCAL.waiting = []
    _LOCAL.opened = []
    _LOCAL.answers = {}
    try:
        yield
    finally:
        opened = _LOCAL.opened
        _LOCAL.waiting = _LOCAL.opened = _LOCAL.answers = None
        for conn in opened:
            conn.really_close()


def remembered(key, work_out):
    """
    work_out(), or what it returned last time inside this same
    reuse_connections() block. Forgotten the moment the block writes
    anything. Outside of one, simply work_out().

    For a question a page asks once per row whose answer is about the whole
    page. Pricing one blueprint begins with "what do I have in stock", and
    the Opportunities list prices three hundred: it worked out the same
    stock three hundred times, eight seconds of the nine it took.

    The answer is shared, so it is not the caller's to change.
    """
    answers = getattr(_LOCAL, "answers", None)
    if answers is None:
        return work_out()
    if key not in answers:
        answers[key] = work_out()
    return answers[key]


def get_connection():
    waiting = getattr(_LOCAL, "waiting", None)
    while waiting:
        conn = waiting.pop()
        if conn.path == str(DB_PATH):
            conn.idle = False
            return conn
        conn.really_close()             # the tests move the database about
    # timeout is the BUSY timeout: how long to wait for a lock rather
    # than raise "database is locked" immediately.
    conn = sqlite3.connect(DB_PATH, timeout=BUSY_TIMEOUT_SECONDS, factory=_Connection)
    conn.path = str(DB_PATH)
    if waiting is not None:
        _LOCAL.opened.append(conn)
    conn.execute("PRAGMA foreign_keys = ON")  # SQLite doesn't enforce FKs by default
    _enable_wal(conn)
    return conn


def init_db():
    conn = get_connection()
    with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
        conn.executescript(f.read())
    conn.commit()
    conn.close()
    print(f"Database initialized at {DB_PATH}")


def run_schema_migrations():
    """
    Idempotent ALTER TABLE migrations, for columns added to a table that
    already existed on someone's live database before the column was
    introduced. `CREATE TABLE IF NOT EXISTS` in Schema.sql only helps a
    BRAND NEW database -- an existing table (like this app's live
    character_orders, already full of real data) needs an explicit ALTER
    TABLE to actually gain a new column; the CREATE statement is a no-op
    against a table that's already there. Safe to call on every app
    startup: each addition is guarded so it's a no-op once the column
    already exists.

    New tables (e.g. order_change_log) are handled by re-running the
    whole Schema.sql -- every statement in it is `CREATE TABLE IF NOT
    EXISTS`, so re-executing it against a database that already has some
    of those tables is a safe no-op for the ones that exist and correctly
    creates any new ones added since this db was first set up. Only
    genuinely NEW COLUMNS on an EXISTING table need the explicit ALTER
    TABLE calls below, since CREATE TABLE IF NOT EXISTS can't add a
    column to a table it's declining to touch.

    The ALTER TABLE calls run BEFORE executescript(Schema.sql), not
    after -- Schema.sql now has CREATE INDEX statements on some of these
    same migration-added columns (e.g. character_blueprints.character_id,
    added 2026-08-29), and CREATE INDEX has no "IF the column exists"
    guard the way CREATE TABLE IF NOT EXISTS does. Running the ALTER
    TABLE calls first guarantees the column already exists on a
    pre-existing table by the time executescript reaches that CREATE
    INDEX line; a truly fresh database has no tables yet at that point,
    so every add_column_if_missing call below is a no-op (see its own
    table-existence guard) and executescript alone creates everything,
    column AND index together, in one shot.
    """
    conn = get_connection()
    cur = conn.cursor()

    def add_column_if_missing(table, column, column_type):
        # A brand-new database doesn't have ANY of these tables yet at
        # this point (they're about to be created by executescript
        # below) -- PRAGMA table_info on a nonexistent table silently
        # returns nothing rather than erroring, but ALTER TABLE on one
        # does NOT, so this has to check existence first rather than
        # just falling through to an empty existing_columns set.
        cur.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?", (table,))
        if cur.fetchone() is None:
            return
        cur.execute(f"PRAGMA table_info({table})")
        existing_columns = {row[1] for row in cur.fetchall()}
        if column not in existing_columns:
            cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {column_type}")

    add_column_if_missing("character_orders", "volume_remain", "INTEGER")
    add_column_if_missing("character_orders", "issued", "TEXT")
    # How many days the order runs for, so its expiry is knowable
    # (2026-10-30). See the column's note in Schema.sql.
    add_column_if_missing("character_orders", "duration", "INTEGER")
    add_column_if_missing("order_change_log", "is_buy_order", "INTEGER")
    add_column_if_missing("order_change_log", "region_id", "INTEGER")
    add_column_if_missing("order_change_log", "gone_at", "TEXT")
    # Invention's output is probabilistic (e.g. a T2 BPC from a datacore
    # run only succeeds some % of the time) -- sde_import.py captures that
    # per-product probability when EVE Ref's API provides one, but the
    # table predates that field, hence the migration instead of just
    # adding it to Schema.sql's CREATE TABLE.
    add_column_if_missing("sde_blueprint_products", "probability", "REAL")
    # The maintainer, 2026-09-26 -- loyalty-store purchases. esi_client now keeps
    # ref_type 'lp_store' journal entries (see RELEVANT_REF_TYPES there for
    # the full reasoning), and the entry's free-text description is the only
    # field hinting at WHAT an LP purchase bought: the journal carries no
    # type_id, and ESI has no LP transaction log at all. Rows written before
    # this stay NULL -- the description was never stored, and a re-sync
    # can't fill it in, because store_journal_entries uses INSERT OR IGNORE
    # and so skips journal_ids it already has rather than updating them.
    add_column_if_missing("journal_entries", "description", "TEXT")
    # Added alongside esi-universe.read_structures.v1 (see auth.SCOPES) --
    # tracks when a player structure's name was last attempted, so
    # market_universe.ensure_station_names_cached can retry an unresolved
    # one periodically instead of never (a prior placeholder shouldn't be
    # permanent once the new scope is granted) or on every single call
    # (which would hammer ESI for structures you'll never get docking
    # access to).
    add_column_if_missing("stations", "last_attempted_at", "REAL")
    # blueprint_id (the specific owned blueprint INSTANCE that ran a job,
    # not just its type) -- ESI has always returned this, it just wasn't
    # captured until manufactured_lots.py needed it to look up a
    # delivered job's best-effort actual ME. See Schema.sql's comment on
    # character_industry_jobs.
    add_column_if_missing("character_industry_jobs", "blueprint_id", "INTEGER")
    # When a job was DELIVERED, which can be days after its end_date. See
    # build_plan._delivered_output (2026-12-22).
    add_column_if_missing("character_industry_jobs", "completed_date", "TEXT")
    add_column_if_missing("corporation_industry_jobs", "completed_date", "TEXT")
    # Multi-character support (the maintainer, 2026-08-29) -- see
    # MULTI_CHARACTER_PLAN.md. These three tables' primary keys
    # (item_id/job_id, both globally unique across characters) don't need
    # to change, so a plain ADD COLUMN is enough here; the actual
    # backfill of these NULL-for-now columns on a pre-existing database
    # happens in migrate_legacy_single_character below, once the one
    # existing character's character_id is known. character_skills is
    # NOT handled here -- its primary key needs to become (character_id,
    # skill_type_id), which SQLite can't do via ALTER TABLE, so that one
    # table's migration lives entirely inside
    # migrate_legacy_single_character instead.
    add_column_if_missing("character_blueprints", "character_id", "INTEGER")
    add_column_if_missing("character_industry_jobs", "character_id", "INTEGER")
    add_column_if_missing("character_assets", "character_id", "INTEGER")

    # 2026-10-02: corp-hangar support (the maintainer: "I do want the ability to see
    # corp hangars"). Which corp each character is in -- needed both as the
    # path parameter for /corporations/{id}/assets/ and to keep one
    # character's corp stock from leaking into an alt that sits in a
    # different corp. Left NULL on an existing database until that
    # character's next refresh fills it from the public character endpoint;
    # every reader treats NULL as "no corp stock", so the gap is a quiet
    # no-op rather than a wrong number. See Schema.sql's comment on the
    # column for why it's nullable on purpose.
    #
    # The corporations/corporation_assets/corporation_blueprints tables
    # themselves need no entry here -- they're brand new, so the
    # CREATE TABLE IF NOT EXISTS pass below creates them outright.
    add_column_if_missing("characters", "corporation_id", "INTEGER")

    # Corp sync health (2026-10-03) -- see Schema.sql's comment on these for
    # why a consecutive-failure counter rather than a clock-age check. On an
    # existing database sync_failures starts NULL rather than 0 because
    # ALTER TABLE ADD COLUMN can't retro-apply a DEFAULT to existing rows, so
    # every reader coalesces it; a corp carried over from before this change
    # is treated as healthy until it actually fails, which is correct.
    add_column_if_missing("corporations", "assets_fetched_at", "REAL")
    add_column_if_missing("corporations", "blueprints_fetched_at", "REAL")
    # The corp industry-jobs endpoint's own freshness (2026-10-26). Its
    # role requirement differs from the other two, so it can fail alone
    # -- see the column's note in Schema.sql.
    add_column_if_missing("corporations", "jobs_fetched_at", "REAL")
    # Where a loyalty-store corporation came from (2026-12-17). The list
    # is replaced wholesale from Fuzzwork on every refresh, which until
    # now meant a hand-added store was destroyed by the next one. Nexus
    # FreeNet, the Winter Nexus event store, is not in Fuzzwork's list at
    # all -- see store_lp_corporations.
    add_column_if_missing("lp_corporations", "source", "TEXT")
    add_column_if_missing("corporations", "sync_failures", "INTEGER")
    add_column_if_missing("build_plan_items", "build_location_id", "INTEGER")
    add_column_if_missing("build_plan_items", "decryptor", "TEXT")
    add_column_if_missing("build_plan_items", "decryptor_to_pick", "INTEGER NOT NULL DEFAULT 0")
    add_column_if_missing("build_plan_items", "sell_hub", "TEXT")
    add_column_if_missing("build_plan_items", "own_use", "INTEGER NOT NULL DEFAULT 0")

    # 2026-11-23: lets --contracts distinguish "synced, found nothing"
    # from "never synced". See the column's note in Schema.sql for why
    # an empty contracts table is otherwise unreadable. NULL on an
    # existing database until that character's next successful sync,
    # which is correct: it has genuinely never been recorded.
    add_column_if_missing("characters", "contracts_synced_at", "REAL")

    # 2026-11-29: added after the first real scan showed ~4,000 stored
    # contracts no longer in the live listing. Without it, a contract
    # that had already been accepted still priced a copy, because its
    # date_expired was still in the future. NULL on an existing database
    # until the next listing pass, and blueprint_copy_observations
    # requires a match against the latest pass, so a database mid-upgrade
    # reports no observations rather than stale ones -- the safe
    # direction, since "nothing observed" is already handled honestly
    # everywhere it is consumed.
    add_column_if_missing("public_contracts", "last_listed_at", "REAL")

    # 2026-11-26: the copy's ME, added a day after the table itself, so a
    # database created in between has the table WITHOUT this column --
    # which CREATE TABLE IF NOT EXISTS would never add. See the column's
    # note in Schema.sql for why it is only used for offers.
    add_column_if_missing("blueprint_acquisition_costs", "material_efficiency",
                          "INTEGER NOT NULL DEFAULT 0")

    # 2026-11-06: contract tracking (the maintainer: "Is there a way to track
    # contracts?"). The contracts/contract_items tables need NO entry
    # here -- they're brand new, so the CREATE TABLE IF NOT EXISTS pass
    # below creates them outright, items_fetched_at and all, on a fresh
    # database and on the maintainer's existing one alike. Same as the
    # corporations tables above.
    #
    # An add_column_if_missing("contracts", "items_fetched_at", ...)
    # line was written here first, as cheap insurance against a
    # database that somehow held the table without that column, and
    # then removed: it cannot work. Schema.sql indexes contracts on
    # date_completed, and a partial table hits that CREATE INDEX --
    # which has no "if the column exists" guard -- and raises before
    # any of this matters. So the insurance was imaginary, and a
    # comment promising protection that isn't there is worse than no
    # line at all. If a column is ever ADDED to contracts later, it
    # needs a real entry here, and so does anything Schema.sql indexes
    # it by.

    conn.commit()

    with open(SCHEMA_PATH, "r", encoding="utf-8") as f:
        conn.executescript(f.read())
    conn.commit()
    conn.close()


def migrate_legacy_single_character(character_id, name):
    """
    One-time upgrade for a database that predates multi-character support
    (the maintainer, 2026-08-29) -- every row already in character_skills/
    character_blueprints/character_industry_jobs/character_assets
    implicitly belonged to whichever one character was logged in at the
    time, since there was no other possibility before now. Called once by
    auth.ensure_legacy_character_migrated, after it's resolved that one
    character's character_id/name from the old single token.json.

    Registers `character_id` as the primary (trading) character and
    backfills it onto every pre-existing row in the four tables above --
    including recreating character_skills with its new (character_id,
    skill_type_id) primary key, since SQLite can't ALTER a table's
    primary key in place.

    Everything here runs in ONE transaction (a single connection, no
    intermediate commits, one commit at the very end) -- same reasoning
    as matching.run_matching()'s delete-then-rebuild: if the app is
    killed partway through, an uncommitted transaction simply vanishes on
    the next connection rather than leaving the `characters` table
    registered but the backfill half-applied (which would look
    "migrated" -- see ensure_legacy_character_migrated's already-migrated
    check -- while actually being incomplete forever). A retry after any
    interruption just redoes the whole thing from scratch, safely, since
    every step here is itself idempotent (INSERT OR IGNORE, `WHERE
    character_id IS NULL`, a column-existence guard).
    """
    conn = get_connection()
    cur = conn.cursor()

    cur.execute("""
        INSERT OR IGNORE INTO characters (character_id, name, is_primary, is_active, added_at)
        VALUES (?, ?, 1, 1, ?)
    """, (character_id, name, time.time()))

    for table in ("character_blueprints", "character_industry_jobs", "character_assets"):
        cur.execute(f"UPDATE {table} SET character_id = ? WHERE character_id IS NULL", (character_id,))

    cur.execute("PRAGMA table_info(character_skills)")
    existing_columns = {row[1] for row in cur.fetchall()}
    if "character_id" not in existing_columns:
        cur.execute("""
            CREATE TABLE character_skills_new (
                character_id         INTEGER NOT NULL,
                skill_type_id        INTEGER NOT NULL,
                trained_skill_level  INTEGER NOT NULL,
                skillpoints_in_skill INTEGER NOT NULL,
                active_skill_level   INTEGER,
                PRIMARY KEY (character_id, skill_type_id),
                FOREIGN KEY (character_id) REFERENCES characters(character_id),
                FOREIGN KEY (skill_type_id) REFERENCES items(type_id)
            )
        """)
        cur.execute("""
            INSERT INTO character_skills_new
                (character_id, skill_type_id, trained_skill_level, skillpoints_in_skill, active_skill_level)
            SELECT ?, skill_type_id, trained_skill_level, skillpoints_in_skill, active_skill_level
            FROM character_skills
        """, (character_id,))
        cur.execute("DROP TABLE character_skills")
        cur.execute("ALTER TABLE character_skills_new RENAME TO character_skills")

    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# characters -- the app's own registry of logged-in EVE characters (the maintainer,
# 2026-08-29 -- multi-character support). See auth.py for the per-
# character token files this registry's character_ids line up with.
# ---------------------------------------------------------------------------

def _character_row_to_dict(row):
    # corporation_id (2026-10-02) is NOT coerced to anything -- it stays
    # None when unknown, and callers test it for truthiness rather than
    # comparing it to a sentinel. A character with no known corp must
    # contribute no corp stock at all, which `if not corporation_id`
    # already gets right for both None and a nonsense 0.
    character_id, name, is_primary, is_active, added_at, corporation_id = row
    return {
        "character_id": character_id, "name": name,
        "is_primary": bool(is_primary), "is_active": bool(is_active),
        "added_at": added_at, "corporation_id": corporation_id,
    }


def list_characters(active_only=False):
    """
    All registered characters, primary first then alphabetical by name --
    a stable, predictable order for the Characters admin page and for
    "Character" columns elsewhere (Production page listings) so a given
    character doesn't jump around between renders.
    """
    conn = get_connection()
    cur = conn.cursor()
    query = "SELECT character_id, name, is_primary, is_active, added_at, corporation_id FROM characters"
    if active_only:
        query += " WHERE is_active = 1"
    query += " ORDER BY is_primary DESC, name"
    cur.execute(query)
    rows = cur.fetchall()
    conn.close()
    return [_character_row_to_dict(r) for r in rows]


def get_character(character_id):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        "SELECT character_id, name, is_primary, is_active, added_at, corporation_id FROM characters WHERE character_id = ?",
        (character_id,),
    )
    row = cur.fetchone()
    conn.close()
    return _character_row_to_dict(row) if row else None


def get_primary_character_id():
    """
    The one character that drives trading (wallet/orders sync, the
    in-game remote-action buttons) -- per the maintainer's 2026-08-29 direction,
    trading stays on a single character even as industry/production data
    spans all of them (see MULTI_CHARACTER_PLAN.md). Returns None on a
    brand-new database that hasn't logged in as anyone yet; callers
    should treat that the same as "no token available," not raise.
    """
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT character_id FROM characters WHERE is_primary = 1 LIMIT 1")
    row = cur.fetchone()
    conn.close()
    return row[0] if row else None


def register_character(character_id, name, is_primary=False):
    """
    Adds a newly-logged-in character to the registry (see app.py's
    /characters/add route, called right after auth.login_via_browser()
    succeeds). INSERT OR IGNORE -- logging in again as an already-known
    character (e.g. to refresh/re-grant scopes) is a normal, expected
    action, not an error; it just leaves the existing row (name,
    is_primary, is_active) untouched rather than fighting over which
    login should win.

    is_primary=True is only meaningful the very first time this is
    called (typically via the legacy-token migration, which explicitly
    wants its one character to become primary) -- set_primary_character
    is the real way to change who's primary later, since a second
    register_character call for an already-registered character is a
    no-op via INSERT OR IGNORE and won't touch is_primary either way.
    """
    conn = get_connection()
    conn.execute("""
        INSERT INTO characters (character_id, name, is_primary, is_active, added_at)
        VALUES (?, ?, ?, 1, ?)
        -- Except to put right the stand-in name (auth.fetch_character_name)
        -- from a login while ESI wasn't answering. Nothing else could.
        ON CONFLICT(character_id) DO UPDATE SET name = excluded.name
        WHERE characters.name = 'Character ' || characters.character_id
    """, (character_id, name, 1 if is_primary else 0, time.time()))
    conn.commit()
    conn.close()


def set_character_active(character_id, active):
    """
    Soft-disables a character (stops it being synced, see app.py's
    refresh loop) without deleting its already-pulled historical data.
    Deliberately does not allow deactivating the primary character from
    here -- see app.py's route for that guard; this function just writes
    whatever it's told.
    """
    conn = get_connection()
    conn.execute("UPDATE characters SET is_active = ? WHERE character_id = ?", (1 if active else 0, character_id))
    conn.commit()
    conn.close()


def set_primary_character(character_id):
    """
    Moves the is_primary flag to `character_id`, clearing it from
    whichever character (if any) had it before -- both in one
    transaction, so there's never a moment with zero or two primary
    characters visible to a concurrent reader. Does NOT activate the
    character if it's currently inactive; callers that want that should
    call set_character_active first.
    """
    conn = get_connection()
    conn.execute("UPDATE characters SET is_primary = 0 WHERE is_primary = 1")
    conn.execute("UPDATE characters SET is_primary = 1 WHERE character_id = ?", (character_id,))
    conn.commit()
    conn.close()


def remove_character(character_id):
    """
    Permanently deletes a character's registration and every locally-
    synced row scoped to it (skills, blueprints, industry jobs, assets)
    -- an actual removal, unlike set_character_active(False)'s soft
    deactivation, which keeps that data around for a character that
    might come back. The maintainer, 2026-08-30: "I need a way to remove
    characters instead of just deactivating them."

    Deliberately does NOT touch the pooled trading ledger (transactions/
    journal_entries/lots/flips/unmatched_sales) -- per
    MULTI_CHARACTER_PLAN.md, none of those tables have a character_id
    column at all today, so there's nothing there to remove. That
    includes any synthetic manufactured-lot transactions already created
    from this character's now-deleted industry-jobs history (see
    manufactured_lots.py) -- those stay exactly as they are, on purpose:
    the cost basis they represent doesn't stop being real just because
    the character that built it is no longer logged in, and matching.py
    has already consumed them into real lots/flips.

    Every character-scoped table has a plain FOREIGN KEY (character_id)
    REFERENCES characters(character_id) with no ON DELETE CASCADE (see
    Schema.sql) -- so child rows are deleted first, then the characters
    row itself, all in ONE transaction. Wrapped in try/finally (same
    reasoning as this session's manufactured_lots.py connection-leak fix)
    so an unexpected FK violation -- from some future character-scoped
    table this function doesn't yet know to clean up -- can never leave
    the connection open/uncommitted and locking the database; it
    surfaces as a clear exception instead.

    Refusing to remove the primary character is the CALLER's job (see
    app.py's /characters/<id>/remove route), same split as
    set_character_active's primary guard above -- this function just
    does what it's told.
    """
    conn = get_connection()
    try:
        conn.execute("DELETE FROM character_skills WHERE character_id = ?", (character_id,))
        conn.execute("DELETE FROM character_blueprints WHERE character_id = ?", (character_id,))
        conn.execute("DELETE FROM character_industry_jobs WHERE character_id = ?", (character_id,))
        conn.execute("DELETE FROM character_assets WHERE character_id = ?", (character_id,))
        conn.execute("DELETE FROM characters WHERE character_id = ?", (character_id,))
        conn.commit()
    finally:
        conn.close()


# ISK value of one loyalty point, used ONLY to fold an LP-store
# blueprint's LP price into a build's cost basis. The maintainer, 2026-11-26:
# "Treat 1LP as 1000isk for conversion."
#
# A setting rather than a constant because it is a judgement, not a
# fact: LP isn't fungible with ISK, and what a point is worth depends on
# which corp's store you shop at. Keeping it adjustable, and keeping
# lp_cost stored separately from isk_cost, means changing this re-costs
# every affected build instead of leaving numbers that were right only
# on the day they were entered.
LP_ISK_RATE_SETTING_KEY = "lp_isk_rate"
DEFAULT_LP_ISK_RATE = 1000.0


def get_lp_isk_rate():
    """ISK per loyalty point, for costing LP-bought blueprints."""
    raw = get_setting(LP_ISK_RATE_SETTING_KEY)
    if raw in (None, ""):
        return DEFAULT_LP_ISK_RATE
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_LP_ISK_RATE
    return value if value >= 0 else DEFAULT_LP_ISK_RATE


def set_lp_isk_rate(value):
    set_setting(LP_ISK_RATE_SETTING_KEY, str(float(value)))


def store_public_contracts(rows, region_id, full_listing=True):
    """
    Upsert the region's public contract list.

    full_listing says whether `rows` is the WHOLE region listing. Only a
    full listing records a pass, because the pass is what
    blueprint_copy_observations uses to decide a contract is still on
    offer: "present in the last complete listing". Recording one from a
    partial write would raise the bar past every contract the real pass
    saw and silently reduce a full set of observations to none -- which
    is exactly what happened before this flag existed, so it is a
    demonstrated failure rather than a hypothetical one.

    INSERT OR IGNORE on the identity, then a narrow UPDATE of the
    mutable columns -- deliberately NOT a replace, because
    items_fetched_at and items_unavailable are ours, not ESI's, and a
    wholesale upsert would clear them on every scan and make the
    expensive per-contract items call a recurring cost instead of a
    one-off.
    """
    if not rows:
        return 0
    now = time.time()
    conn = get_connection()
    try:
        cur = conn.cursor()
        for r in rows:
            cid = r.get("contract_id")
            if cid is None:
                continue
            cur.execute("""
                INSERT OR IGNORE INTO public_contracts
                    (contract_id, region_id, type, price, volume, date_issued,
                     date_expired, start_location_id, first_seen_at,
                     last_listed_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)
            """, (int(cid), int(region_id), r.get("type"), r.get("price"),
                  r.get("volume"), r.get("date_issued"), r.get("date_expired"),
                  r.get("start_location_id"), now, now))
            cur.execute("""
                UPDATE public_contracts
                   SET price = ?, date_expired = ?, region_id = ?,
                       last_listed_at = ?
                 WHERE contract_id = ?
            """, (r.get("price"), r.get("date_expired"), int(region_id), now,
                  int(cid)))
        if full_listing:
            cur.execute("""
                INSERT INTO public_contract_passes (region_id, listed_at)
                VALUES (?, ?)
                ON CONFLICT(region_id) DO UPDATE SET listed_at = excluded.listed_at
            """, (int(region_id), now))
        conn.commit()
        return cur.rowcount if cur.rowcount and cur.rowcount > 0 else len(rows)
    finally:
        conn.close()


def public_contracts_needing_items(region_id, volume_ceiling, limit=500):
    """
    Candidate contracts whose contents haven't been read yet.

    Ordered NEWEST FIRST. A scan that runs out of budget should have
    spent it on the contracts most likely to still be open, and an
    oldest-first order would spend the whole first run on contracts
    about to expire.

    volume_ceiling is the filter that makes this affordable at all --
    see public_contracts.sync_region for why volume identifies blueprint
    contracts, and why it is only a candidate filter and never the test
    for whether a contract actually holds a copy.
    """
    conn = get_connection()
    try:
        rows = conn.execute("""
            SELECT contract_id, price, volume, date_issued
            FROM public_contracts
            WHERE region_id = ?
              AND items_fetched_at IS NULL
              AND items_unavailable = 0
              AND type = 'item_exchange'
              AND volume IS NOT NULL
              AND volume > 0
              AND volume <= ?
              -- PRESENT IN THE LATEST LISTING. Without this the
              -- candidate set accumulated every blueprint contract ever
              -- seen, including thousands that had since been accepted
              -- or expired. Asking ESI for a vanished contract's items
              -- is a GUARANTEED 404, and ESI counts 404s against a
              -- budget of 100 errors per 60 seconds -- so a large scan
              -- spent its way to an HTTP 420 block that stopped every
              -- other ESI call the app makes. The fix is not to
              -- tolerate those errors but to stop generating them.
              AND last_listed_at >= (
                    SELECT pcp.listed_at FROM public_contract_passes pcp
                    WHERE pcp.region_id = public_contracts.region_id)
            ORDER BY date_issued DESC
            LIMIT ?
        """, (int(region_id), float(volume_ceiling), int(limit))).fetchall()
    finally:
        conn.close()
    return [{"contract_id": r[0], "price": r[1], "volume": r[2],
             "date_issued": r[3]} for r in rows]


def store_public_contract_items(contract_id, items):
    """
    Record one contract's contents and stamp it as read.

    The stamp is written even when `items` is empty: an item_exchange
    contract with no readable contents is still a contract we have now
    paid to look at, and leaving items_fetched_at NULL would make the
    next scan pay again, forever.
    """
    conn = get_connection()
    try:
        cur = conn.cursor()
        for it in items:
            record_id = it.get("record_id")
            if record_id is None:
                continue
            cur.execute("""
                INSERT OR REPLACE INTO public_contract_items
                    (contract_id, record_id, type_id, quantity, is_included,
                     is_blueprint_copy, runs, material_efficiency, time_efficiency)
                VALUES (?,?,?,?,?,?,?,?,?)
            """, (int(contract_id), int(record_id), int(it.get("type_id") or 0),
                  it.get("quantity"),
                  1 if it.get("is_included") else 0,
                  1 if it.get("is_blueprint_copy") else 0,
                  it.get("runs"), it.get("material_efficiency"),
                  it.get("time_efficiency")))
        cur.execute("UPDATE public_contracts SET items_fetched_at = ? WHERE contract_id = ?",
                    (time.time(), int(contract_id)))
        conn.commit()
    finally:
        conn.close()


def mark_public_contract_items_unavailable(contract_id):
    """The items call 404'd -- finished or expired since the list was read."""
    conn = get_connection()
    try:
        conn.execute(
            "UPDATE public_contracts SET items_unavailable = 1 WHERE contract_id = ?",
            (int(contract_id),))
        conn.commit()
    finally:
        conn.close()


def blueprint_copy_observations(blueprint_type_id, runs=None, region_id=None):
    """
    Observed asking prices for ONE blueprint copy, from public contracts.

    ONLY SINGLE-ITEM CONTRACTS COUNT. A contract holding a copy plus
    anything else has a price that says nothing about the copy on its
    own, and apportioning it would be inventing a number. The HAVING
    clause below enforces that: exactly one included row, quantity 1,
    and that row a blueprint copy of the requested type.

    runs, when given, must match exactly. A 1-run copy and a 10-run copy
    of the same blueprint are different goods at different prices, so
    pooling them would produce an average that describes neither.

    A contract that ASKS for items as well as ISK is excluded too: its
    price is only part of what the seller wants. That is what the
    is_included check does -- an item_exchange contract's requested
    items come back with is_included = 0.
    """
    # STILL ON OFFER, two independent ways.
    #
    # last_listed_at against the recorded pass: a contract that has been
    # accepted vanishes from the region listing at once, while its
    # date_expired is still in the future -- so expiry alone would keep
    # pricing copies that have already sold. Only contracts present in
    # their region's last full listing count.
    #
    # The comparison is >= a RECORDED pass time, not equality with
    # MAX(last_listed_at). The latter looked equivalent and was not:
    # storing a partial listing raised the maximum and disqualified
    # every contract from the genuine pass, so a full set of
    # observations silently became none. A region with no recorded pass
    # yields NULL here and therefore no observations, which is the safe
    # direction -- "nothing observed" is handled honestly by every
    # caller, a stale price is not.
    #
    # date_expired: catches a contract that timed out between that
    # listing pass and this query. NULL is treated as current, because
    # an unknown expiry is not evidence of expiry.
    now_iso = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    sql = """
        SELECT pc.contract_id, pc.price, pci.runs, pci.material_efficiency,
               pc.date_issued, pc.start_location_id
        FROM public_contracts pc
        JOIN public_contract_items pci ON pci.contract_id = pc.contract_id
        WHERE pc.type = 'item_exchange'
          AND pc.price IS NOT NULL AND pc.price > 0
          AND (pc.date_expired IS NULL OR pc.date_expired > ?)
          AND pc.last_listed_at >= (
                SELECT pcp.listed_at FROM public_contract_passes pcp
                WHERE pcp.region_id = pc.region_id)
          AND pci.is_included = 1
          AND pci.is_blueprint_copy = 1
          AND pci.type_id = ?
          AND pci.quantity = 1
    """
    params = [now_iso, int(blueprint_type_id)]
    if runs is not None:
        sql += " AND pci.runs = ?"
        params.append(int(runs))
    if region_id is not None:
        sql += " AND pc.region_id = ?"
        params.append(int(region_id))
    # EXACTLY ONE ITEM ROW IN THE WHOLE CONTRACT, and it is the row
    # joined above. Counting only is_included = 1 rows was not enough:
    # an item_exchange contract that ASKS for items in return records
    # them with is_included = 0, so such a contract passed an
    # included-rows-only count while its price covered the copy plus
    # whatever the seller also wanted. Requiring one row overall
    # excludes both the "copy plus something else" case and the "copy
    # but also hand me these" case, which are the same problem wearing
    # different hats: the price does not describe the copy alone.
    sql += """
          AND (SELECT COUNT(*) FROM public_contract_items x
               WHERE x.contract_id = pc.contract_id) = 1
        ORDER BY pc.price ASC
    """
    conn = get_connection()
    try:
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()
    return [{"contract_id": r[0], "price": r[1], "runs": r[2],
             "material_efficiency": r[3], "date_issued": r[4],
             "start_location_id": r[5]} for r in rows]


def public_contract_scan_status(region_id, volume_ceiling=None):
    """
    How much of a region's candidate set has been read, for the CLI.

    volume_ceiling, when given, adds candidates_remaining -- the number
    of contracts still worth reading. Reporting only "35,285 contracts,
    797 read" was actively misleading: it reads as 34,000 left to go,
    when the overwhelming majority are ships and minerals that this scan
    will never open. The number a user needs in order to decide whether
    to run it again is how many CANDIDATES are left, not how many
    contracts exist.
    """
    conn = get_connection()
    try:
        row = conn.execute("""
            SELECT COUNT(*),
                   SUM(CASE WHEN items_fetched_at IS NOT NULL THEN 1 ELSE 0 END),
                   SUM(CASE WHEN items_unavailable = 1 THEN 1 ELSE 0 END),
                   MAX(items_fetched_at)
            FROM public_contracts WHERE region_id = ?
        """, (int(region_id),)).fetchone()
        remaining = None
        if volume_ceiling is not None:
            remaining = conn.execute("""
                SELECT COUNT(*) FROM public_contracts
                WHERE region_id = ?
                  AND items_fetched_at IS NULL
                  AND items_unavailable = 0
                  AND type = 'item_exchange'
                  AND volume IS NOT NULL AND volume > 0 AND volume <= ?
                  -- Same freshness rule as the candidate query itself,
                  -- or the count would promise work the scan will not do.
                  AND last_listed_at >= (
                        SELECT pcp.listed_at FROM public_contract_passes pcp
                        WHERE pcp.region_id = public_contracts.region_id)
            """, (int(region_id), float(volume_ceiling))).fetchone()[0]
        copies = conn.execute("""
            SELECT COUNT(*) FROM public_contract_items WHERE is_blueprint_copy = 1
        """).fetchone()[0]
    finally:
        conn.close()
    return {"contracts": row[0] or 0, "items_read": row[1] or 0,
            "unavailable": row[2] or 0, "last_read_at": row[3],
            "blueprint_copies_seen": copies,
            "candidates_remaining": remaining}


def get_lp_offer_runs(corporation_id, offer_id):
    """
    What one loyalty-store offer grants, or None if nobody has recorded
    it. None means NOT RECORDED and must be reported as such -- never
    defaulted to a 1-run copy, which would be the difference between a
    good buy and a bad one.
    """
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT runs_per_copy, COALESCE(material_efficiency, 0), "
            "blueprint_type_id, updated_at FROM lp_offer_runs "
            "WHERE corporation_id = ? AND offer_id = ?",
            (int(corporation_id), int(offer_id))).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {"runs_per_copy": row[0], "material_efficiency": row[1],
            "blueprint_type_id": row[2], "updated_at": row[3]}


def set_lp_offer_runs(corporation_id, offer_id, blueprint_type_id,
                      runs_per_copy, material_efficiency=0):
    """
    Record what one offer grants.

    runs_per_copy must be positive: it MULTIPLIES the output and divides
    the copy cost, so zero or negative is not a quantity, it is a bug
    waiting to produce a nonsense ranking.
    """
    runs_per_copy = int(runs_per_copy)
    if runs_per_copy <= 0:
        raise ValueError("runs per copy must be at least 1")
    me = int(material_efficiency or 0)
    if not 0 <= me <= 10:
        raise ValueError("material efficiency must be between 0 and 10")
    conn = get_connection()
    try:
        conn.execute("""
            INSERT INTO lp_offer_runs
                (corporation_id, offer_id, blueprint_type_id, runs_per_copy,
                 material_efficiency, updated_at)
            VALUES (?,?,?,?,?,?)
            ON CONFLICT(corporation_id, offer_id) DO UPDATE SET
                blueprint_type_id = excluded.blueprint_type_id,
                runs_per_copy = excluded.runs_per_copy,
                material_efficiency = excluded.material_efficiency,
                updated_at = excluded.updated_at
        """, (int(corporation_id), int(offer_id), int(blueprint_type_id),
              runs_per_copy, me, time.time()))
        conn.commit()
    finally:
        conn.close()


def list_lp_offer_runs(corporation_id=None):
    """Every recorded offer, newest first, for review and for the UI."""
    conn = get_connection()
    try:
        if corporation_id is None:
            rows = conn.execute("""
                SELECT lor.corporation_id, lor.offer_id, lor.blueprint_type_id,
                       COALESCE(i.name, 'type_id ' || lor.blueprint_type_id),
                       lor.runs_per_copy, COALESCE(lor.material_efficiency, 0),
                       lor.updated_at
                FROM lp_offer_runs lor
                LEFT JOIN items i ON i.type_id = lor.blueprint_type_id
                ORDER BY lor.updated_at DESC
            """).fetchall()
        else:
            rows = conn.execute("""
                SELECT lor.corporation_id, lor.offer_id, lor.blueprint_type_id,
                       COALESCE(i.name, 'type_id ' || lor.blueprint_type_id),
                       lor.runs_per_copy, COALESCE(lor.material_efficiency, 0),
                       lor.updated_at
                FROM lp_offer_runs lor
                LEFT JOIN items i ON i.type_id = lor.blueprint_type_id
                WHERE lor.corporation_id = ?
                ORDER BY lor.updated_at DESC
            """, (int(corporation_id),)).fetchall()
    finally:
        conn.close()
    return [{"corporation_id": r[0], "offer_id": r[1], "blueprint_type_id": r[2],
             "name": r[3], "runs_per_copy": r[4], "material_efficiency": r[5],
             "updated_at": r[6]} for r in rows]


def delete_lp_offer_runs(corporation_id, offer_id):
    conn = get_connection()
    try:
        conn.execute("DELETE FROM lp_offer_runs WHERE corporation_id = ? AND offer_id = ?",
                     (int(corporation_id), int(offer_id)))
        conn.commit()
    finally:
        conn.close()


LP_SOURCE_FUZZWORK = "fuzzwork"
LP_SOURCE_MANUAL = "manual"


def store_lp_corporations(rows):
    """
    Replace the FETCHED list of corporations that run LP stores.

    Wholesale replacement rather than upsert: this IS the list as the
    source publishes it, and a corporation that disappears from it has
    no store any more. Nothing else references these rows, so there is
    no history to protect -- unlike contracts, which can never be
    re-fetched and so are never pruned.

    HAND-ADDED ROWS SURVIVE IT (2026-12-17). Fuzzwork's list does not
    include Nexus FreeNet, the Winter Nexus event store, and almost
    certainly will not include the next event's either -- so a store can
    be added by corporation id (see add_lp_corporation), and the delete
    below is scoped to the rows this fetch owns. Before that scoping,
    adding a store by hand worked right up until someone pressed
    Refresh, which is the worst kind of working: it looks fixed, and the
    thing that breaks it is a button labelled as harmless.
    """
    if not rows:
        return 0
    now = time.time()
    conn = get_connection()
    try:
        cur = conn.cursor()
        # NULL counts as fetched: rows written before the source column
        # existed all came from Fuzzwork, and a refresh is exactly how
        # they should be replaced.
        cur.execute("DELETE FROM lp_corporations WHERE source IS NULL OR source != ?",
                    (LP_SOURCE_MANUAL,))
        cur.executemany(
            "INSERT OR REPLACE INTO lp_corporations "
            "(corporation_id, name, fetched_at, source) VALUES (?,?,?,?)",
            [(int(r["corporation_id"]), str(r["name"]), now, LP_SOURCE_FUZZWORK)
             for r in rows])
        conn.commit()
    finally:
        conn.close()
    return len(rows)


def add_lp_corporation(corporation_id, name):
    """
    Add one loyalty store by corporation id, by hand.

    For a store Fuzzwork does not list. Marked manual so a later refresh
    leaves it alone; INSERT OR REPLACE so re-adding an id that a refresh
    has since picked up converts it rather than failing on the primary
    key.

    The CALLER must have established that the store exists -- see
    production_routes, which refuses to add an id ESI serves no offers
    for. A picker entry that opens an empty table would be worse than no
    entry at all.
    """
    conn = get_connection()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO lp_corporations "
            "(corporation_id, name, fetched_at, source) VALUES (?,?,?,?)",
            (int(corporation_id), str(name), time.time(), LP_SOURCE_MANUAL))
        conn.commit()
    finally:
        conn.close()


def remove_lp_corporation(corporation_id):
    """
    Remove a HAND-ADDED store. Returns True if a row went.

    Scoped to manual rows on purpose: the fetched list is owned by the
    refresh, and letting the UI delete from it would mean a corporation
    silently reappearing on the next refresh with no explanation. An
    event store, though, is worth removing when the event ends -- Winter
    Nexus runs to 7 Jan 2027 -- and that should not need a code change.
    """
    conn = get_connection()
    try:
        cur = conn.execute(
            "DELETE FROM lp_corporations WHERE corporation_id = ? AND source = ?",
            (int(corporation_id), LP_SOURCE_MANUAL))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def list_lp_corporations():
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT corporation_id, name, fetched_at, source FROM lp_corporations "
            "ORDER BY name"
        ).fetchall()
    finally:
        conn.close()
    return [{"corporation_id": r[0], "name": r[1], "fetched_at": r[2],
             # NULL means it predates the column, which means Fuzzwork.
             "source": r[3] or LP_SOURCE_FUZZWORK} for r in rows]


def get_blueprint_acquisition_cost(blueprint_type_id):
    """
    What one copy of this blueprint cost to obtain, or None if nothing
    has been recorded for it.

    None means "not recorded", and every caller must treat it as exactly
    that -- NOT as zero. A copy whose cost is unknown is the situation
    this table exists to stop being invisible, so reporting it as free
    would reintroduce the bug while looking like a fix.
    """
    conn = get_connection()
    try:
        row = conn.execute(
            "SELECT blueprint_type_id, lp_cost, isk_cost, runs_per_copy, source, "
            "updated_at, COALESCE(material_efficiency, 0) "
            "FROM blueprint_acquisition_costs WHERE blueprint_type_id = ?",
            (blueprint_type_id,)).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    return {"blueprint_type_id": row[0], "lp_cost": row[1], "isk_cost": row[2],
            "runs_per_copy": row[3], "source": row[4], "updated_at": row[5],
            "material_efficiency": row[6]}


def list_blueprint_acquisition_costs():
    """Every recorded copy cost, with blueprint names, for the settings page."""
    conn = get_connection()
    try:
        rows = conn.execute("""
            SELECT bac.blueprint_type_id, COALESCE(i.name, 'type_id ' || bac.blueprint_type_id),
                   bac.lp_cost, bac.isk_cost, bac.runs_per_copy, bac.source, bac.updated_at,
                   COALESCE(bac.material_efficiency, 0)
            FROM blueprint_acquisition_costs bac
            LEFT JOIN items i ON i.type_id = bac.blueprint_type_id
            ORDER BY 2
        """).fetchall()
    finally:
        conn.close()
    return [{"blueprint_type_id": r[0], "name": r[1], "lp_cost": r[2], "isk_cost": r[3],
             "runs_per_copy": r[4], "source": r[5], "updated_at": r[6],
             "material_efficiency": r[7]} for r in rows]


def set_blueprint_acquisition_cost(blueprint_type_id, lp_cost, isk_cost,
                                   runs_per_copy, source=None,
                                   material_efficiency=0):
    """
    Record (or replace) what one copy of this blueprint costs.

    runs_per_copy must be positive: it is a DIVISOR when the cost is
    spread across the copy's runs, and a zero would either blow up or
    silently produce an infinite per-run cost depending on where it
    landed. Rejected here rather than guarded at every use.
    """
    runs_per_copy = int(runs_per_copy)
    if runs_per_copy <= 0:
        raise ValueError("runs per copy must be at least 1")
    conn = get_connection()
    try:
        conn.execute("""
            INSERT INTO blueprint_acquisition_costs
                (blueprint_type_id, lp_cost, isk_cost, runs_per_copy, source,
                 updated_at, material_efficiency)
            VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(blueprint_type_id) DO UPDATE SET
                lp_cost = excluded.lp_cost, isk_cost = excluded.isk_cost,
                runs_per_copy = excluded.runs_per_copy, source = excluded.source,
                updated_at = excluded.updated_at,
                material_efficiency = excluded.material_efficiency
        """, (blueprint_type_id, float(lp_cost or 0), float(isk_cost or 0),
              runs_per_copy, source, time.time(), int(material_efficiency or 0)))
        conn.commit()
    finally:
        conn.close()


def delete_blueprint_acquisition_cost(blueprint_type_id):
    conn = get_connection()
    try:
        conn.execute("DELETE FROM blueprint_acquisition_costs WHERE blueprint_type_id = ?",
                     (blueprint_type_id,))
        conn.commit()
    finally:
        conn.close()


def get_setting(key, default=None):
    """
    Reads one value from app_settings (see Schema.sql) -- a small generic
    key/value store for user-set preferences that need to persist across
    restarts (e.g. app.is_auto_refresh_enabled). Returns `default`
    (unmodified) when the key has never been set, so a brand-new database
    or a setting added after this one both fall back to whatever the
    caller decides is the sensible default, not None disguised as "off."
    """
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT value FROM app_settings WHERE key = ?", (key,))
    row = cur.fetchone()
    conn.close()
    return row[0] if row is not None else default


def set_setting(key, value):
    """Writes/overwrites one value in app_settings. `value` is stored as
    given -- callers are responsible for their own string encoding (e.g.
    "1"/"0" for a boolean), same convention as get_setting's default."""
    conn = get_connection()
    conn.execute("""
        INSERT INTO app_settings (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
    """, (key, value))
    conn.commit()
    conn.close()


def delete_setting(key):
    """
    Removes one key from app_settings, so get_setting falls back to its
    `default` again.

    Distinct from set_setting(key, "") on purpose. An empty stored value
    is a real value: it says "this setting IS the empty string", which for
    anything with a non-empty fallback (see auth.set_client_id, where the
    fallback chain is an environment variable, a file and a baked-in
    default) means a cleared text box would pin the override to nothing
    rather than releasing it. Deleting the row is what "I no longer want
    to override this" actually means.

    Silently does nothing when the key was never set -- the end state the
    caller wants is identical either way, so there is nothing for a caller
    to handle differently.
    """
    conn = get_connection()
    conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))
    conn.commit()
    conn.close()



# Corp-hangar inclusion (the maintainer, 2026-10-02: "I do want the ability to see
# corp hangars and I also agree with the toggle option as I will mostly
# pull the items all from the corp hangar, but I want the option to turn
# it off as well.").
#
# WHY THIS KEY LIVES HERE and not in app.py alongside its siblings
# (AUTO_REFRESH_SETTING_KEY, ABYSSAL_EXCLUDE_SETTING_KEY,
# SELECTED_CHARACTER_SETTING_KEY): those are only ever read from
# app_routes/, which already imports app as _app. This one has to be
# readable from report.py and industry_calculator/ too -- the material and
# blueprint queries are where the toggle actually has to take effect -- and
# both of those sit BELOW app.py in the import graph. Reading it from
# app.py there would be a circular import; duplicating the key string in
# three modules would be worse. db.py is the common ancestor they all
# already import, and it's where get_setting/set_setting live anyway, so
# the key and its two accessors have exactly one home here. app.py and
# app_routes/character_data.py re-export these so the existing call sites
# read the same as the other toggles.
#
# Defaults ON ("1"), unlike the Abyssal filter. The maintainer said he mostly pulls
# materials from the corp hangar, so a shopping list that ignored it would
# tell him to go buy things he's already standing on -- the more harmful
# of the two possible defaults. Turning it on by default is safe on an
# existing database because it has no effect until a character re-logs-in
# and grants the two corp scopes (see auth.SCOPES).
#
# It gates BOTH the sync and the reads, deliberately:
#   - Gating the sync keeps a non-Director's log free of a permanent,
#     unfixable 403 on every refresh when they've chosen to switch this off.
#   - Gating the reads is what makes the toggle instant: already-synced
#     corp rows stay on disk when it's off, so flipping it back on shows
#     them again without waiting for a refresh.
# The one consequence worth knowing: turning it ON for the first time has
# nothing to show until the next refresh runs the corp sync.
CORP_ASSETS_SETTING_KEY = "include_corp_assets"

# Which trade hubs My Orders compares each order against, on top of the
# order's own location (the maintainer, 2026-10-05: "It is cheaper to buy out of
# botane, but I do all my selling out of dodixie. I still undercut dodixie
# orders and would like to compare to there vs where I am buying").
#
# His buy orders sit in a player structure where nobody else bids, so
# comparing them only against their own location said "Best" forever and
# the price column never moved. Where he's actually competing is the hub
# he sells into, which is a different place entirely.
#
# Lives here rather than in app.py for the same reason
# CORP_ASSETS_SETTING_KEY does: undercut_check reads it and can't import
# app without a cycle. Stored as a comma-separated list of hub names.
# NEVER SET (None) and SET-TO-NOTHING ([]) are deliberately different: the
# first takes the default-hub fallback a caller applies, the second means
# "I turned them all off", and collapsing the two would quietly turn the
# feature back on every time he unticked the last box.
ORDER_COMPARE_HUBS_SETTING_KEY = "order_compare_hubs"


def get_order_compare_hubs():
    """Hub names as a list, or None when this has never been set."""
    raw = get_setting(ORDER_COMPARE_HUBS_SETTING_KEY)
    if raw is None:
        return None
    return [name for name in raw.split(",") if name]


def set_order_compare_hubs(hub_names):
    set_setting(ORDER_COMPARE_HUBS_SETTING_KEY, ",".join(hub_names))


# How many CONSECUTIVE failed corp syncs before that corporation's stored
# stock stops being counted as material on hand (2026-10-03).
#
# Six, against a 5-minute refresh cadence, is roughly half an hour of
# sustained failure. Picked to sit clearly above transient trouble (one ESI
# hiccup, a brief network drop, a token mid-refresh) and clearly below "this
# is broken and I'm being told I own things I don't". A revoked Director role
# 403s every attempt, so it crosses this inside the half hour and stays
# crossed; a blip never gets near it.
#
# Note what is NOT used here: the age of the data. See Schema.sql's comment
# on corporations.sync_failures -- this app only syncs while running, so an
# age test would drop every corp hangar the first time the app opened each
# day and restore it moments later.
CORP_SYNC_FAILURE_LIMIT = 6


def is_corp_assets_enabled():
    """
    Whether corp-hangar stock counts as material you already have, and
    whether corp-owned blueprints show on the Production page. See
    CORP_ASSETS_SETTING_KEY above for the default and what it gates.
    """
    return get_setting(CORP_ASSETS_SETTING_KEY, "1") == "1"


def set_corp_assets_enabled(enabled):
    set_setting(CORP_ASSETS_SETTING_KEY, "1" if enabled else "0")


# Whether "already owned" means "at the station I'm building at" or
# "anywhere I own it" (the maintainer, 2026-10-13: "I have been short on some items
# when I go to build" -> "Is there a way to add an option where it will
# only look at the build location for material?").
#
# ON (the default) is the honest answer to the question the shopping list
# is actually asking -- what do I need to BUY to run this job -- because
# an industry job can only consume what is loose in that one hangar.
# Material in another station, or in a hauler's cargo hold parked right
# outside, cannot go into the job, and crediting it is what sent the maintainer
# shopping and left him short at the build station. On his own data 111
# material types were being credited somewhere he wasn't building.
#
# OFF restores the older, looser behaviour: count every unit you own
# anywhere, which is the right question if you plan to haul it all in
# first and just want the total bill. Either way the page SAYS what was
# excluded and where it is, so the choice is visible rather than silent.
BUILD_LOCATION_STOCK_ONLY_SETTING_KEY = "build_location_stock_only"


def is_build_location_stock_only():
    """
    Whether material only counts as "already owned" when it's at the
    build station. See BUILD_LOCATION_STOCK_ONLY_SETTING_KEY above.
    """
    return get_setting(BUILD_LOCATION_STOCK_ONLY_SETTING_KEY, "1") == "1"


def set_build_location_stock_only(enabled):
    set_setting(BUILD_LOCATION_STOCK_ONLY_SETTING_KEY, "1" if enabled else "0")


# "Build the components instead of buying them" (the maintainer, 2026-10-21: "if it
# uses material I can build, and it is cheaper to build, have the list
# show the build materials for those items instead of buying them
# outright. Make this a toggle option").
#
# OFF by default: it changes what the shopping list TELLS YOU TO BUY, and
# a list that quietly swapped a component you meant to buy for a pile of
# minerals and an unspoken extra job would be a nasty surprise. You turn
# it on.
#
# The threshold exists because building to save a rounding error is a bad
# trade: each substitution costs a job slot, install fee and your time.
# 10% is the default floor -- below that, buy it. (Raised from 5% on
# 2026-10-25 at the maintainer's request: a 5% saving on a component was not worth
# the extra job in practice.)
SUBSTITUTE_BUILDABLE_SETTING_KEY = "substitute_buildable_materials"
SUBSTITUTE_MIN_SAVING_SETTING_KEY = "substitute_min_saving_pct"
DEFAULT_SUBSTITUTE_MIN_SAVING = 0.10


def is_substitute_buildable_enabled():
    return get_setting(SUBSTITUTE_BUILDABLE_SETTING_KEY, "0") == "1"


def set_substitute_buildable_enabled(enabled):
    set_setting(SUBSTITUTE_BUILDABLE_SETTING_KEY, "1" if enabled else "0")


def get_substitute_min_saving():
    """
    The fraction a build has to beat buying by before the list swaps it
    in, e.g. 0.05 for 5%. Clamped to [0, 0.95]: a negative floor would
    substitute things that cost MORE, and anything near 1 can never be
    met, so a typo can't silently disable the feature or make it reckless.
    """
    raw = get_setting(SUBSTITUTE_MIN_SAVING_SETTING_KEY)
    if raw is None:
        return DEFAULT_SUBSTITUTE_MIN_SAVING
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_SUBSTITUTE_MIN_SAVING
    return max(0.0, min(0.95, value))


def set_substitute_min_saving(fraction):
    set_setting(SUBSTITUTE_MIN_SAVING_SETTING_KEY, str(float(fraction)))


# "Don't credit me with stock another build has already claimed" (the maintainer,
# 2026-10-25, step 2 of the committed-materials plan).
#
# Step 1 showed the overlap without touching the numbers, on purpose:
# a figure that silently moves what you buy is only worth trusting once
# you have watched it agree with your hangar. So this starts OFF. The
# warnings on the list show either way -- turning this on is the step
# from "told about it" to "shopping adjusted for it", and it is
# reversible the moment a commitment figure looks wrong.
SUBTRACT_COMMITTED_SETTING_KEY = "subtract_committed_materials"


def is_subtract_committed_enabled():
    return get_setting(SUBTRACT_COMMITTED_SETTING_KEY, "0") == "1"


def set_subtract_committed_enabled(enabled):
    set_setting(SUBTRACT_COMMITTED_SETTING_KEY, "1" if enabled else "0")


# How many of his best earners the Build Plan's running-low panel
# considers (the maintainer, 2026-10-25: "can you have the running low section
# only show my top isk making items. Maybe start with top 15").
#
# "Start with" is why this is a setting rather than a constant -- 15 is
# a first guess at where his attention runs out, not a fact about his
# trading.
#
# The window is separate from the restock RATE window (two weeks, his
# choice, because sales volume is volatile). Ranking wants the opposite
# property: 90 days so the panel isn't reshuffled by one good week.
# Which hub the Build Plan prices against. The maintainer, 2026-10-26: "Can you
# make the hub price selectable, with it defaulting to the last
# checked?" -- so this is a remembered choice rather than a preference
# he has to set, written whenever he picks one.
BUILD_PLAN_PRICE_HUB_SETTING_KEY = "build_plan_price_hub"


def get_build_plan_price_hub(default="Jita"):
    return get_setting(BUILD_PLAN_PRICE_HUB_SETTING_KEY) or default


def set_build_plan_price_hub(hub_name):
    if hub_name:
        set_setting(BUILD_PLAN_PRICE_HUB_SETTING_KEY, str(hub_name))


def save_build_economics(product_type_id, hub_name, economics):
    """
    Store one product's economics with the moment it was worked out.

    material_lines is dropped before storing: it is the biggest part of
    the payload, it changes on every recompute, and nothing renders it
    yet. When something does (naming the material that moved), it can be
    read live from the same call that produced this.
    """
    import json
    import time as _time

    payload = {k: v for k, v in (economics or {}).items() if k != "material_lines"}
    conn = get_connection()
    conn.execute(
        "INSERT OR REPLACE INTO build_economics_cache "
        "(product_type_id, hub_name, computed_at, priced, reason, payload) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (int(product_type_id), str(hub_name), _time.time(),
         1 if payload.get("priced") else 0, payload.get("reason"),
         json.dumps(payload)))
    conn.commit()
    conn.close()


def get_build_economics(product_type_ids, hub_name):
    """
    {product_type_id: economics} for whatever has been priced at this
    hub, each carrying `computed_at` and `age_seconds` so the page can
    say how old it is.

    Returns only what IS cached. A product with no row is absent rather
    than present-and-empty, so a caller can tell "never priced" from
    "priced and unprofitable" -- which read the same way if a miss comes
    back as zeroes.
    """
    import json
    import time as _time

    ids = [int(t) for t in product_type_ids or []]
    if not ids:
        return {}
    placeholders = ",".join("?" * len(ids))
    conn = get_connection()
    rows = conn.execute(
        f"SELECT product_type_id, computed_at, payload FROM build_economics_cache "
        f"WHERE hub_name = ? AND product_type_id IN ({placeholders})",
        (str(hub_name), *ids)).fetchall()
    conn.close()

    now = _time.time()
    out = {}
    for product_type_id, computed_at, payload in rows:
        try:
            economics = json.loads(payload)
        except (TypeError, ValueError):
            continue
        # Stored by a version that sold everything at the hub it was priced
        # for, and didn't say so. The Build Plan wouldn't open (2026-12-26).
        economics.setdefault("sold_at", str(hub_name))
        # And one that built the T1 item and nothing else had it by itself.
        t1_item = economics.pop("t1_built", None)
        economics.setdefault("built_parts", [{**t1_item, "is_t1": True}] if t1_item else [])
        # And one that said nothing of the price at this hub when it was to be
        # sold at another, or of a part nobody was selling.
        economics.setdefault("home_price", economics.get("sell_price") if economics["sold_at"] == hub_name else None)
        economics.setdefault("none_for_sale", [])
        economics["computed_at"] = computed_at
        economics["age_seconds"] = max(0.0, now - (computed_at or 0))
        out[product_type_id] = economics
    return out


# How far below you a competitor has to go before it is worth hearing
# about. The maintainer, 2026-10-30: "The cost of reposting orders will add up
# pretty quick" -- so an alert that fires on a 0.01 ISK undercut is not
# just noise, it is an invitation to spend a broker fee defending
# nothing. A percentage rather than an ISK amount, because 0.01 ISK off
# a 500-unit stack of trit and 0.01 ISK off a battleship are not the
# same event.
UNDERCUT_TOLERANCE_SETTING_KEY = "undercut_tolerance_pct"
DEFAULT_UNDERCUT_TOLERANCE_PCT = 0.5

# Whether to stay quiet when beating the competitor would put the price
# under your own breakeven. Following someone below your floor is not a
# response, it is a slower loss -- and an alert that says "you have been
# undercut" without saying "and you cannot profitably follow" reads as a
# call to action either way.
ALERT_RESPECT_FLOOR_SETTING_KEY = "undercut_alert_respect_floor"


def get_undercut_tolerance_pct():
    """
    The percentage a competitor must beat you by before it alerts.
    Clamped to 0..50: negative is meaningless and anything approaching
    half your price is a different kind of problem.

    Zero is allowed and means "tell me about every undercut" -- the old
    behaviour, kept reachable on purpose.
    """
    raw = get_setting(UNDERCUT_TOLERANCE_SETTING_KEY)
    if raw is None:
        return DEFAULT_UNDERCUT_TOLERANCE_PCT
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return DEFAULT_UNDERCUT_TOLERANCE_PCT
    return max(0.0, min(50.0, value))


def set_undercut_tolerance_pct(pct):
    set_setting(UNDERCUT_TOLERANCE_SETTING_KEY, str(float(pct)))


def get_alert_respect_floor():
    """Default ON: the quiet behaviour is the one worth having by
    default, and the noisy one is a deliberate choice."""
    raw = get_setting(ALERT_RESPECT_FLOOR_SETTING_KEY)
    return True if raw is None else raw == "1"


def set_alert_respect_floor(enabled):
    set_setting(ALERT_RESPECT_FLOOR_SETTING_KEY, "1" if enabled else "0")


TOP_EARNERS_LIMIT_SETTING_KEY = "restock_top_earners_limit"
TOP_EARNERS_WINDOW_DAYS_SETTING_KEY = "restock_top_earners_window_days"
DEFAULT_TOP_EARNERS_LIMIT = 15
DEFAULT_TOP_EARNERS_WINDOW_DAYS = 90


def get_top_earners_limit():
    """
    How many top earners the running-low panel draws from. Clamped to
    1..500: 0 or a negative would empty the panel with no hint why, and
    an unbounded value just turns the gate off by accident.
    """
    raw = get_setting(TOP_EARNERS_LIMIT_SETTING_KEY)
    if raw is None:
        return DEFAULT_TOP_EARNERS_LIMIT
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_TOP_EARNERS_LIMIT
    return max(1, min(500, value))


def set_top_earners_limit(limit):
    set_setting(TOP_EARNERS_LIMIT_SETTING_KEY, str(int(limit)))


def get_top_earners_window_days():
    raw = get_setting(TOP_EARNERS_WINDOW_DAYS_SETTING_KEY)
    if raw is None:
        return DEFAULT_TOP_EARNERS_WINDOW_DAYS
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_TOP_EARNERS_WINDOW_DAYS
    return max(1, min(3650, value))


def set_top_earners_window_days(days):
    set_setting(TOP_EARNERS_WINDOW_DAYS_SETTING_KEY, str(int(days)))


# Per-station refining setup (the maintainer, 2026-10-15). The skill half of the
# reprocessing formula comes from character_skills; this is the station
# half, which ESI cannot tell us -- the owner's equipment rate, their tax,
# and whether a Zainou 'Beancounter' implant is plugged in.
#
# 0.50 / no tax / no implant is the default because that is a plain NPC
# station or an un-rigged Upwell: the common case, and the conservative
# one (a rigged Tatara in null yields far more, so assuming it would
# overstate how much ore you get back).
DEFAULT_REFINING_BASE_RATE = 0.50


def get_refining_station(location_id):
    """
    {"base_rate", "tax_rate", "implant_bonus", "is_default"} for a
    station. Never None -- an unconfigured station gets the NPC default,
    flagged so the page can say the number is an assumption rather than
    something the user entered.
    """
    conn = get_connection()
    row = conn.execute(
        "SELECT base_rate, tax_rate, implant_bonus FROM refining_stations WHERE location_id = ?",
        (location_id,)).fetchone()
    conn.close()
    if row is None:
        return {"base_rate": DEFAULT_REFINING_BASE_RATE, "tax_rate": 0.0,
                "implant_bonus": 0.0, "is_default": True}
    return {"base_rate": row[0], "tax_rate": row[1], "implant_bonus": row[2], "is_default": False}


def set_refining_station(location_id, base_rate, tax_rate=0.0, implant_bonus=0.0):
    conn = get_connection()
    conn.execute(
        "INSERT OR REPLACE INTO refining_stations (location_id, base_rate, tax_rate, implant_bonus) "
        "VALUES (?, ?, ?, ?)", (location_id, base_rate, tax_rate, implant_bonus))
    conn.commit()
    conn.close()


def delete_refining_station(location_id):
    conn = get_connection()
    conn.execute("DELETE FROM refining_stations WHERE location_id = ?", (location_id,))
    conn.commit()
    conn.close()


def get_market_venue(location_id):
    """{"broker_fee_rate", "note"} for a configured venue, or None."""
    conn = get_connection()
    row = conn.execute(
        "SELECT broker_fee_rate, note FROM market_venues WHERE location_id = ?",
        (location_id,)).fetchone()
    conn.close()
    return None if row is None else {"broker_fee_rate": row[0], "note": row[1]}


def set_market_venue(location_id, broker_fee_rate, note=None):
    conn = get_connection()
    conn.execute(
        "INSERT OR REPLACE INTO market_venues (location_id, broker_fee_rate, note) "
        "VALUES (?, ?, ?)", (location_id, broker_fee_rate, note))
    conn.commit()
    conn.close()


def delete_market_venue(location_id):
    conn = get_connection()
    conn.execute("DELETE FROM market_venues WHERE location_id = ?", (location_id,))
    conn.commit()
    conn.close()


def get_charged_broker_rate(location_id):
    """The broker rate EVE last charged at this station, or None."""
    conn = get_connection()
    row = conn.execute("SELECT broker_fee_rate FROM charged_broker_rates WHERE location_id = ?",
                       (location_id,)).fetchone()
    conn.close()
    return row[0] if row else None


def list_charged_broker_rates():
    """{location_id: rate} for every station one is known for."""
    conn = get_connection()
    rows = conn.execute("SELECT location_id, broker_fee_rate FROM charged_broker_rates").fetchall()
    conn.close()
    return dict(rows)


def set_charged_broker_rates(rates):
    """`rates` is {location_id: (rate, when)}. Stations not in it keep theirs."""
    conn = get_connection()
    conn.executemany("INSERT OR REPLACE INTO charged_broker_rates (location_id, broker_fee_rate, charged_at) "
                     "VALUES (?, ?, ?)", [(place, rate, when) for place, (rate, when) in rates.items()])
    conn.commit()
    conn.close()


def list_market_venues():
    conn = get_connection()
    rows = conn.execute(
        "SELECT location_id, broker_fee_rate, note FROM market_venues").fetchall()
    conn.close()
    return [{"location_id": r[0], "broker_fee_rate": r[1], "note": r[2]} for r in rows]


def list_refining_stations():
    """Configured stations only, newest first by nothing in particular -- the
    page sorts by resolved station name, which this layer can't see."""
    conn = get_connection()
    rows = conn.execute(
        "SELECT location_id, base_rate, tax_rate, implant_bonus FROM refining_stations").fetchall()
    conn.close()
    return [{"location_id": r[0], "base_rate": r[1], "tax_rate": r[2], "implant_bonus": r[3]}
            for r in rows]


if __name__ == "__main__":
    init_db()