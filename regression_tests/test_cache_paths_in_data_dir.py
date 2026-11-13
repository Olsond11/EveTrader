"""
the maintainer, 2026-09-16 ("what is left to ship this as a full Windows app?") --
an audit against PACKAGING_PLAN.md turned up four on-disk JSON caches that
item 5 of that plan missed when it moved the database and token files to
%APPDATA%\\EveTrader\\. They resolved off their own module's __file__, i.e.
into the project checkout:

    category_cache.json          market_universe.CATEGORY_CACHE_PATH
    etag_cache.json              market_universe.ETAG_CACHE_PATH
    market_group_tree_cache.json market_browser.GROUP_TREE_CACHE_PATH
    market_prices_cache.json     industry_calculator.constants.MARKET_PRICES_CACHE_PATH

They were missed because that pass was hunting for USER DATA and these read
as disposable caches. They aren't disposable enough for a packaged build:
PyInstaller's onefile mode runs out of a per-launch temp extraction dir that
is deleted on exit, so all four would be silently discarded EVERY run (ESI
ETags, the market group tree and the category scope all refetched from
scratch -- minutes of extra requests per launch, not seconds), and a
Program Files install isn't writable by a normal non-admin account at all,
so the save would just fail. Same bug as item 5, same fix: resolve them
under db.DATA_DIR, plus a one-time db.migrate_legacy_cache_files() that
moves any existing file forward (on the maintainer's own machine etag_cache.json
alone is ~236MB of already-fetched responses, and leaving it behind would
both refetch all of it and strand a 236MB orphan in a OneDrive-synced
folder).

Three things guarded here:

1. Each of the four constants actually resolves under DATA_DIR. A plain
   "does it contain DATA_DIR" check isn't enough on its own, so this also
   asserts the path is NOT inside the project directory -- the specific
   regression being prevented is a path silently going back to living
   next to the code.

2. Every cache constant's filename appears in db._MIGRATED_CACHE_FILENAMES.
   That list is deliberately plain strings (so db.py doesn't have to import
   half the app just to know what to move), which means it CAN drift out of
   sync with the real constants -- a fifth cache added later, or one of
   these renamed, would silently never be migrated, and nothing else in the
   app would notice. This check is what makes that list safe to keep as
   strings.

3. migrate_legacy_cache_files() actually moves files (contents intact),
   no-ops on a second run, leaves an existing file at the new location
   alone rather than overwriting it, and survives a legacy file it can't
   move without taking app startup down with it.
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import db
import market_universe
import market_browser
from industry_calculator import constants as ic_constants

PROJECT_ROOT = Path(test_support.PROJECT_ROOT).resolve()

CACHE_CONSTANTS = [
    ("market_universe.CATEGORY_CACHE_PATH", market_universe.CATEGORY_CACHE_PATH),
    ("market_universe.ETAG_CACHE_PATH", market_universe.ETAG_CACHE_PATH),
    ("market_browser.GROUP_TREE_CACHE_PATH", market_browser.GROUP_TREE_CACHE_PATH),
    ("industry_calculator.constants.MARKET_PRICES_CACHE_PATH", ic_constants.MARKET_PRICES_CACHE_PATH),
]

print("=" * 70)
print("Every JSON cache resolves under DATA_DIR, not next to the code")
print("=" * 70)

data_dir = Path(db.DATA_DIR).resolve()
for name, value in CACHE_CONSTANTS:
    resolved = Path(value).resolve()
    assert resolved.parent == data_dir, (
        f"{name} resolves to {resolved}, expected it directly under DATA_DIR ({data_dir}) -- "
        "a cache written next to the code is discarded every run under a PyInstaller onefile "
        "build and unwritable entirely under a Program Files install"
    )
    assert PROJECT_ROOT not in resolved.parents and resolved.parent != PROJECT_ROOT, (
        f"{name} resolves back inside the project directory ({resolved}) -- this is exactly the "
        "packaging bug PACKAGING_PLAN.md item 5 fixed for the database and tokens"
    )
    print(f"OK: {name} -> {resolved}")

print("=" * 70)
print("db._MIGRATED_CACHE_FILENAMES covers every real cache constant")
print("=" * 70)

migrated = set(db._MIGRATED_CACHE_FILENAMES)
for name, value in CACHE_CONSTANTS:
    filename = os.path.basename(value)
    assert filename in migrated, (
        f"{name}'s filename ({filename!r}) is missing from db._MIGRATED_CACHE_FILENAMES {sorted(migrated)} -- "
        "anyone upgrading would silently leave that cache stranded at its old location instead of "
        "having it moved forward"
    )
assert len(migrated) == len(CACHE_CONSTANTS), (
    f"db._MIGRATED_CACHE_FILENAMES has {len(migrated)} entries but only {len(CACHE_CONSTANTS)} cache constants are "
    "checked here -- if a new cache was added, add it to CACHE_CONSTANTS above too so it gets the same guarantees"
)
print(f"OK: all {len(migrated)} cache filenames are covered by the migration list")

print("=" * 70)
print("migrate_legacy_cache_files() moves files forward, once")
print("=" * 70)

legacy_dir = Path(tempfile.mkdtemp())
new_dir = Path(tempfile.mkdtemp())
db._LEGACY_CACHE_DIR = legacy_dir
db.DATA_DIR = new_dir

# Every cache present at the old location except market_prices_cache.json,
# which stands in for "this install never had that one" -- the migration is
# per-file, so a missing legacy file must not stop the others moving.
seeded = {}
for filename in db._MIGRATED_CACHE_FILENAMES:
    if filename == "market_prices_cache.json":
        continue
    content = f'{{"seeded_for": "{filename}"}}'
    (legacy_dir / filename).write_text(content)
    seeded[filename] = content

db.migrate_legacy_cache_files()

for filename, content in seeded.items():
    moved = new_dir / filename
    assert moved.exists(), f"{filename} should have been moved into DATA_DIR"
    assert moved.read_text() == content, f"{filename} moved but its contents changed"
    assert not (legacy_dir / filename).exists(), (
        f"{filename} was copied rather than moved -- the old copy is still sitting in the project folder "
        "(on a real install that's up to ~236MB of stranded etag cache inside OneDrive)"
    )
assert not (new_dir / "market_prices_cache.json").exists(), (
    "market_prices_cache.json had no legacy file to move, so nothing should have been created for it"
)
print(f"OK: moved {len(seeded)} cache(s) into DATA_DIR, contents intact, old copies gone")

# Second run: nothing left to move, must not raise or disturb what's there.
db.migrate_legacy_cache_files()
for filename, content in seeded.items():
    assert (new_dir / filename).read_text() == content, f"a second migration run altered {filename}"
print("OK: a second run is a clean no-op (idempotent-by-absence, same as the db/token migrations)")

print("=" * 70)
print("An existing cache at the new location is never overwritten")
print("=" * 70)

# A real, current cache already in DATA_DIR plus a stale leftover still in
# the project folder: the live one must win. Overwriting it would throw
# away a warm cache in favour of whatever stale copy happened to survive in
# an old checkout.
current = '{"this": "is the live cache"}'
stale = '{"this": "is a stale leftover"}'
(new_dir / "etag_cache.json").write_text(current)
(legacy_dir / "etag_cache.json").write_text(stale)

db.migrate_legacy_cache_files()

assert (new_dir / "etag_cache.json").read_text() == current, "the live cache in DATA_DIR was overwritten by a stale legacy copy"
assert (legacy_dir / "etag_cache.json").read_text() == stale, "the legacy copy should be left untouched, not moved over a live cache"
print("OK: live cache preserved, stale legacy copy left where it was")

print("=" * 70)
print("An unmovable legacy cache is skipped, not raised -- app startup must survive it")
print("=" * 70)

# migrate_legacy_cache_files() runs at app startup, so a cache that can't
# be moved (locked by another process, disk full, permissions) has to
# degrade to "rebuild it later", never to a crash before the app serves
# its first page.
legacy_dir2 = Path(tempfile.mkdtemp())
new_dir2 = Path(tempfile.mkdtemp())
db._LEGACY_CACHE_DIR = legacy_dir2
db.DATA_DIR = new_dir2
(legacy_dir2 / "etag_cache.json").write_text("{}")
(legacy_dir2 / "category_cache.json").write_text('{"still": "movable"}')

real_move = shutil.move
def exploding_move(src, dst):
    if "etag_cache.json" in str(src):
        raise OSError(32, "The process cannot access the file because it is being used by another process")
    return real_move(src, dst)
shutil.move = exploding_move
try:
    db.migrate_legacy_cache_files()  # must not raise
finally:
    shutil.move = real_move

assert not (new_dir2 / "etag_cache.json").exists(), "the failed move shouldn't have produced a file at the new location"
assert (new_dir2 / "category_cache.json").read_text() == '{"still": "movable"}', (
    "one cache failing to move must not stop the others -- they're independent caches, "
    "and the remaining ones should still get out of the project folder"
)
print("OK: failed move is logged and skipped, the other caches still migrate, startup survives")

print()
print("ALL CASES PASSED")
