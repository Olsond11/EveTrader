# Packaging as a standalone app for others -- notes

Status: **every numbered item is now done or substantially done.** 1, 2, 4,
5, 6, 8, 9 and 10 are shipped; 3 has produced a working `dist/EveTrader.exe`;
7 is down to tidiness (both credential items deleted 2026-09-16). Items 8, 9
and 10 are new as of the 2026-09-16 audit.

Three things are deliberately still open rather than forgotten:
- **`auth.DEFAULT_CLIENT_ID` is still `""`** (item 9), so the built exe
  can't log anyone in on a machine without a `.env` beside it. One-line
  fill-in, and the single most important thing to do before handing the exe
  to anyone.
- **Nothing opens a browser** and `upx=True` is likely costing antivirus
  reputation (item 3). Neither blocks use; both stand between "it runs" and
  "it feels like an app."
- **The Windows `SO_REUSEADDR` question** on the port probe (item 10),
  unverified because it can't be reproduced off Windows.
The genuinely open-ended work isn't numbered at all: an installer, an icon,
and code signing. See item 3's closing bullet.
Captured 2026-08-26 from the maintainer's question ("what would it take to make this a
packed application others could use? Not a webapp like discussed before") so
the reasoning doesn't have to be redone from scratch whenever this actually
gets picked up. See each numbered section below for what shipped and when,
and "If this actually gets picked up, rough order" near the end for what's
still outstanding.

**2026-09-16 update, the maintainer: "what is left to ship this as a full Windows
app?"** Prompted a full audit of the actual code against this document
rather than trusting its own status line. The doc was accurate on items 1-7
-- but the audit surfaced three things it had never captured, all of which
would break or degrade a real install and none of which are visible on
the maintainer's dev machine:
- **Item 8 (below): four JSON caches were still written next to the code**,
  not under `%APPDATA%`. Exactly the item 5 bug, missed because that pass
  was hunting for user data and these read as disposable. **Fixed and
  shipped the same day.**
- **Item 9: the ESI client ID only exists in `.env`**, which no packaged
  build would carry -- so a fresh install would have `CLIENT_ID = None` and
  fail at the first login click. PKCE (item 1) made it *safe* to ship a
  shared client ID publicly; nothing actually ships it yet. Not started.
- **Item 10: the login callback hardcodes `localhost:8080`** and Flask
  hardcodes the default port 5000, neither with a fallback. Not started.
Also worth knowing before item 3: `etag_cache.json` on the maintainer's machine had
grown to **~236MB**, and the growth is unbounded on one of its two code
paths -- see item 8.

**2026-08-29 update, the maintainer: "the absolute end goal is to turn this into an
installable Windows app."** That's now the lens for every future security/
privacy/dev decision on this project, not just a someday-maybe. Two concrete
effects of the multi-character work finished this same session:
- Item 5 below (single-character-only token storage) is now **resolved for
  free** -- `auth.py`/`db.py` already key everything by `character_id`, so a
  packaged install juggling more than one character (which several friends
  running multiple characters would want) already works today.
- Item 1 (PKCE) is **still unresolved and now the clearest next priority**.
  This session's `auth.py` rewrite (multi-character token storage) kept the
  exact same `client_secret`-based Authorization Code flow it had before --
  it just keyed it per character. Every future session that touches
  `auth.py` without doing the PKCE migration first makes that migration
  marginally bigger later. Worth doing PKCE *before* much more auth-adjacent
  work (e.g. Phase 3/4 of `MULTI_CHARACTER_PLAN.md`) piles on top of the
  current pattern.

Two new items this reframing surfaced that weren't in the original list --
see 5 and 6 below (data directory location, debug mode) -- both promoted out
of "not actually a blocker" now that "installable app" means a real
installer, not just the maintainer's own dev checkout.

The framing that matters: this is "package a local Flask app as a standalone
desktop tool," not "stand up a hosted service." Each person would run their
own private copy on their own machine, same as the maintainer does now -- no hosting,
no scaling, no multi-tenant server to design. That keeps this smaller than it
might sound, but there are four real pieces of work plus some smaller polish.

## 1. EVE SSO credentials (the one that actually matters most)

**2026-08-29/30: done and confirmed working live.** `auth.py` does PKCE end
to end -- `_generate_pkce_pair()` (RFC 7636, verified against EVE SSO's own
documented native-app flow at docs.esi.evetech.net/docs/sso/native_sso_flow.html),
a `code_challenge` sent with the authorization request, `code_verifier`
proving ownership of it at the token exchange, and a `state` check on the
callback (the CSRF protection this flow didn't have before). Both the
initial code exchange and every refresh POST directly to EVE's token
endpoint with no `client_secret` in the body at all.

Verified two ways: first against a local mock token endpoint (inspecting the
literal request bytes auth.py sends, matching CCP's documented format
exactly), then for real -- the maintainer logged in two additional characters against
the actual login.eveonline.com with the new code, both succeeded. Confirms
the thing this doc previously flagged as unverified: the **existing**
registered application (same `ESI_CLIENT_ID` already in `.env`, no
re-registration on developers.eveonline.com) works fine with PKCE and no
secret. `ESI_CLIENT_SECRET` in `.env` is now genuinely dead -- nothing reads
it. Safe to delete whenever, or just leave it; either way it's inert.

Full existing regression suite (multi-character wiring, token save/load,
auto-refresh, manufactured-lots, character removal) still passes unchanged
throughout this migration.

Original two options considered, before actually building it:
- Each person registers their own free ESI application (a few minutes on
  CCP's dev portal) and drops their own client ID/secret in on first run.
  Simplest to build, mildly annoying per-user. **Not what got built.**
- Switch the auth flow to **PKCE** -- what ESI actually documents for
  installed/native apps like this one, no secret needed at all, so a shared
  client ID is safe to ship publicly. **This is what got built**, per above.

## 2. SDE import has to become automatic

**2026-08-31: done and shipped.** `app.start_sde_import_if_needed()` checks
`sde_blueprint_materials` (a cheap single-row query -- `import_sde()` writes
all three `sde_*` tables in one atomic transaction, so checking just this
one is enough to know all three are populated) and, if it's empty, runs
`sde_import.import_sde()` in a background thread -- once at startup (gated
by the same `_START_BACKGROUND_WATCHERS` logic the watcher threads use, so
it can't double-start under the old reloader either, and never fires
against a plain module import like the test suite doing) and again,
defensively, on every `/production` request while data's still missing, so
a request beats a race with startup, or a prior failed run, into actually
getting the import going.

`sde_import.import_sde()` gained an optional `on_progress(done, total)`
param (purely additive -- `python sde_import.py`'s own CLI progress
printing is unaffected) that `SDE_IMPORT_STATUS` hooks to track
done/total/percent/message, polled by `GET /sde_import/status`. `GET
/production` itself checks the same "is data present" condition before
doing anything else and, while it's missing, renders a new
`production_importing.html` instead of the real page -- a progress bar
plus message, polling that same status endpoint every 800ms and reloading
into the real page once done. A `POST /sde_import/retry` button appears if
the import errors out (e.g. no internet on first boot), which just calls
`start_sde_import_if_needed()` again.

Every OTHER route in the app works completely normally while this is in
flight -- only `/production` (and the two activity variants it dispatches
to, `_render_production_opportunities`/`_render_production_potential_inventions`,
both routed through the same top-level check) actually depend on the
`sde_*` tables. Covered by a new `test_sde_import_auto.py`: fresh DB shows
the importing page and starts an import; an unpatched fake network fails
safely into an `error` status rather than crashing anything; a patched fake
fetch completes, writes real rows, and both the status endpoint and
`/production` reflect it; and `start_sde_import_if_needed()` is confirmed
to no-op (no new thread) once data is already present.

## 3. Actual packaging

Bundling Python + Flask + the pip dependencies (`requests-oauthlib`,
`aiohttp`, `python-dotenv`, etc.) into something double-clickable, since you
can't assume anyone else has Python installed or wants to clone a repo and
`pip install`. Standard route: **PyInstaller** to build a single .exe,
usually paired with **pywebview** so it opens its own window instead of a
browser tab -- or more simply, just have it open the user's default browser
to `localhost`, which is cruder but avoids an extra dependency. This part is
mechanical/known-quantity work, not a design problem.

**2026-09-16/17: largely done -- there is a working .exe.** `requirements.txt`
pins the runtime set (Flask, requests, requests-oauthlib, python-dotenv,
aiohttp, PyJWT) plus PyInstaller itself; `eve_trader.spec` bundles
`templates/` and `Schema.sql` as datas, declares hidden imports for `dotenv`,
`jwt`, `requests_oauthlib` and all of `aiohttp`'s submodules, excludes
`pytest`/`playwright`, and builds a onefile `dist/EveTrader.exe` (~16.8MB).
`.gitignore` picked up `build/`, `dist/`, `*.env` and the cache files.

What that leaves before it's an app you'd hand to someone:
- **Nothing opens a browser.** The exe starts the server and prints
  `EVE Trader listening at http://127.0.0.1:<port>` to a console window
  (`console=True` in the spec); the user has to read that and type it into a
  browser themselves. The plan's two options (pywebview window vs. auto-open
  the default browser) are both still unbuilt -- this is the crude path,
  minus the one line that would make it usable.
- **`upx=True` is probably working against you.** UPX-compressed binaries
  draw noticeably more antivirus false positives, and AV false positives are
  already called out below as a distribution risk. The compression saves a
  few MB on a 16.8MB download; it isn't obviously worth buying more
  SmartScreen/AV friction for.
- **`auth.DEFAULT_CLIENT_ID` is still `""`** (see item 9), so this exe can't
  log anyone in on a machine that doesn't have a `.env` next to it. Worth
  confirming whether the built exe has actually been through a login on a
  clean machine, since that's the first thing a new user does.
- **`esi_client_id.txt` isn't in the spec's `datas`**, so item 9's
  file-based override wouldn't ship with a build. Fine if the baked-in
  default is the intended mechanism; needs adding if the file is.
- No icon, no installer, no signing -- see the last bullet below.

**2026-09-16 audit notes on what this involves**, kept for the reasoning:
- **There is no dependency manifest at all** -- no `requirements.txt`, no
  `.spec`, no `pyproject.toml`/`setup.py`, nothing pinning versions. First
  step is writing one. The actual third-party runtime imports are: `flask`
  (which brings `werkzeug`/`jinja2`), `requests`, `requests-oauthlib`,
  `python-dotenv`, `aiohttp`, and `PyJWT` (imported as `jwt`). `pytest` and
  `playwright` are test-only and must NOT end up in the bundle.
- **`templates/` and `Schema.sql` have to be declared as PyInstaller data
  files.** Flask locates `templates/` relative to the module passed to
  `Flask(__name__)`, which does not survive bundling on its own; `db.py`'s
  own comment already reasons that `SCHEMA_PATH` can live in the onefile
  extraction dir, but only if it's actually *included* there. `PyJWT` and
  `aiohttp` also commonly need explicit hidden-imports.
- **Nothing opens a browser at startup today.** `webbrowser` is imported
  only in `auth.py`, for the SSO login flow. Whichever route gets picked
  (pywebview window vs. opening the default browser at localhost), it's new
  code, not configuration.
- **Already fine, worth not breaking:** every background thread in the app
  (`app_routes/alerts.py`, `app_routes/character_data.py`,
  `app_routes/scans.py`, `app_routes/sde_import_routes.py`,
  `background_job.py`) is created with `daemon=True`, so closing the window
  won't leave the process alive in Task Manager -- a classic packaged-app
  bug that's already avoided.
- **PyInstaller gives an .exe, not an installer.** A Start Menu entry, an
  uninstaller and an upgrade path need a separate tool (Inno Setup, or
  MSIX). And the distribution friction worth knowing up front: an unsigned
  binary triggers SmartScreen's "Windows protected your PC" warning, and
  PyInstaller onefile builds draw antivirus false positives fairly
  regularly. A code-signing certificate is a real recurring cost. For a
  handful of friends who'll click through the warning that's tolerable; for
  anything wider it isn't.
- **Items 8, 9 and 10 are all prerequisites for this** -- each one is
  invisible until an actual packaged build runs on someone else's machine,
  which is the worst time to find them.

## 4. Hardcoded personal assumptions -> settings screen

**Done and shipped -- this doc was stale on this point.** The `/settings`
page (`settings.html`, `app.settings()`/`app.settings_save()`) already
covers exactly the two things this item flagged: hauler fee assumptions
(base fee, collateral %, max cargo m³ per contract -- backed by
`hauler_config.py`'s `HAULER_BASE_FEE_SETTING_KEY`/etc.) and the facility
tax / SCC surcharge defaults (backed by `industry_calculator.get_facility_
tax_rate()`/`set_facility_tax_rate()` and the SCC-surcharge equivalents).
It also covers two things this item didn't originally call out but are the
same shape of problem: the sales-tax/broker-fee fallback rates, and the
default trade hub. All of it persists to `app_settings` (via `db.get_
setting`/`set_setting`) and is actually read by the calculators at request
time -- not just a form that writes settings nothing consumes. Nothing left
to build here.

## 5. Local data directory has to move -- real requirement for a real installer

**2026-08-31: done and shipped** -- but see **item 8**: this pass covered
the database and token files and missed four JSON caches with the identical
problem, because it was hunting for user data and those read as disposable.
Fixed 2026-09-16. `db.DB_PATH` and `auth.TOKENS_DIR` now
resolve under `%APPDATA%\EveTrader\` (`db.DATA_DIR`, via `os.getenv("APPDATA")`,
falling back to a dotfile under the user's home directory when APPDATA isn't
set -- dev/test on Linux/Mac only, never a real Windows install). A one-time
`db.migrate_legacy_data_directory()` / `auth.migrate_legacy_tokens_directory()`
pair, called first thing at app startup (before `run_schema_migrations()`
opens a connection or `ensure_legacy_character_migrated()` touches a token
file), moves forward any real `eve_trader.db` (plus `-wal`/`-shm` sidecars)
and `tokens/` directory still sitting at the old project-relative location --
so this shipped without losing the maintainer's actual trade history or saved character
logins on his own machine. Both no-op safely once already migrated, same
idempotent-by-absence pattern as `ensure_legacy_character_migrated`.

`db.SCHEMA_PATH` deliberately stayed at `Path(__file__).parent / "Schema.sql"`
rather than moving too -- it's a read-only resource bundled with the app's
code, never written to, and (unlike the database) a PyInstaller onefile
build can read it fine out of its per-launch temp extraction dir for the
life of that run. `auth.LEGACY_TOKEN_PATH` (the *pre-multi-character*
single `token.json`, a different and older migration than this one) also
deliberately stayed put at the project-relative path, since that's the only
place a file written by that old code could actually still exist.

**One real deployment note:** since this moves the live database out from
under wherever the app currently has it open, the maintainer needs to fully close the
running app (and any DB Browser for SQLite window open on `eve_trader.db`)
before the next launch, so the one-time move isn't fighting an open file
handle on Windows. Also means the 12MB `eve_trader.db` is no longer sitting
inside the OneDrive-synced project folder -- a small reliability win on its
own, since OneDrive trying to sync an actively-written SQLite file was never
a great combination.

Original problem, for the record: `db.DB_PATH`, `db.SCHEMA_PATH`,
`auth.TOKENS_DIR`, and `auth.LEGACY_TOKEN_PATH` were all
`Path(__file__).parent / "..."` -- fine for a dev checkout, broken for a
real installer in two distinct ways: **PyInstaller onefile mode** extracts
to a temporary directory per launch (`sys._MEIPASS`) that's deleted when the
app closes (writing the DB and tokens there would silently lose all data --
every character's login, every trade ever recorded -- at the end of every
single run), and **a standard installer path** (Program Files, or anywhere
outside the user's own profile) isn't writable by a normal, non-admin
Windows account (the app would fail to save on first launch for anyone who
isn't a local admin, or fail silently/confusingly).

## 6. `app.run(debug=True)` can't ship

**2026-08-31: done and shipped.** `app.py` now runs `app.run(debug=_DEBUG_MODE)`
with `_DEBUG_MODE = False` -- Werkzeug's interactive in-browser debugger
(which allows arbitrary code execution from whatever can reach the port;
fine, barely, on the maintainer's own `127.0.0.1`-only dev instance, never something
to ship to anyone else) is off, and so is its auto-reloader.

Turning the reloader off exposed a real, previously-latent bug in the fix
for `eve_trader_code_review.md` finding #3 (double background-watcher
threads): that fix's guard (`_START_BACKGROUND_WATCHERS`, already in place
before this change) only checked `os.environ.get("WERKZEUG_RUN_MAIN") ==
"true"` for the `__name__ == "__main__"` case -- correct as long as running
as `__main__` always implied the reloader was in play, which stopped being
true the moment `debug=False` removed the reloader entirely. Without a
reloader, `WERKZEUG_RUN_MAIN` is never set by anything, so the guard would
have silently stayed `False` forever in normal production use -- the wallet
auto-refresh and alert watchers would never have started at all, with
nothing in the UI to indicate why. Fixed by adding `not _DEBUG_MODE` as a
third, unconditional way to satisfy the guard (see the big comment above
`_START_BACKGROUND_WATCHERS` in `app.py`), and both `_DEBUG_MODE` and
`app.run()`'s `debug=` argument now key off the same single constant so
they can't drift out of sync with each other again. Covered by a new case
in `test_watcher_guard.py` (the "no reloader at all" scenario) alongside
the pre-existing reloader-parent/reloader-child cases, which still pass
unchanged against a scratch copy of the file with `_DEBUG_MODE` flipped
back to `True`, confirming the guard's logic still holds if debug mode is
ever turned back on for local troubleshooting.

One practical consequence worth knowing day to day: with the reloader off,
the maintainer's running instance no longer auto-restarts when a `.py` file on disk
changes -- a manual stop/restart of `python app.py` is now required to pick
up any further code change, including ones shipped later in this same
project.

## Production shopping-list material scoping fix (2026-09-07, not a packaging blocker)

the maintainer reported a real discrepancy: the Production page's shopping list said he
had 229,301 Tritanium "already in stock," but the character he had selected
only actually held 140 of it. Root cause, confirmed directly against the maintainer's
live `eve_trader.db` (not a guess): `report._get_reconciled_holdings_by_type()`
and `report._get_untracked_asset_qty_by_type()` summed `character_assets`
across **all 6 of the maintainer's synced characters** with no `character_id` filter at
all -- correct as a "what do I own in total" number, but inconsistent with the
rest of the Production page (job slots, blueprint availability), which was
already scoped to whichever single character is selected there. The 229,301
was real, non-duplicated data (5 distinct character rows summing correctly),
not a bug in the aggregation itself -- just the wrong scope for this one page.

Presented the maintainer three options (keep pooling / scope to selected character only
/ scope to character+location); he chose **scope to selected character only**,
matching how job slots and blueprint availability already work on that page.

Implemented as an optional `character_id=None` parameter threaded through the
whole material-pricing call chain, defaulting to the old pooled behavior for
every caller that doesn't pass it explicitly (Holdings page's cost-basis view
is untouched):
`report._get_reconciled_holdings_by_type`/`_get_untracked_asset_qty_by_type`
-> `industry_calculator/pricing.py`'s `price_materials`/
`price_materials_cheapest_hub`/`price_materials_at_hubs` -> `industry_calculator/
costing.py`'s `get_build_vs_buy`/`get_invention_job`/`get_invention_amortization`
(these resolve their own `owning_character_id` from the specific blueprint
row already in scope) -> `industry_calculator/opportunities.py`'s
`scan_manufacturing_opportunities`/`scan_potential_inventions` (scoped
per-row to that row's own owning character, so it stays correct even when
scanning "all characters" at once) and `get_shopping_list`/
`get_invention_shopping_list` -> `app_routes/production_routes.py`'s shopping
list routes, which now pass the page's already-selected `selected_character_id`
through.

One real limitation worth remembering: the `lots` cost-basis ledger (built
from wallet buy transactions) has no `character_id` column at all -- trading
has always stayed on one pooled ledger, a separate earlier design decision.
So this fix scopes the **inventory cap** (how much of a material counts as
"already have it") per character, but the lot quantities/cost-basis feeding
into that cap remain whatever they always were.

Broke 3 regression tests that monkeypatch `ic.price_materials`/
`ic.report._get_reconciled_holdings_by_type` with fixed-arity lambdas
(`test_install_cost_unknown.py`, `test_invention_guard.py`,
`test_material_join_fix.py`) plus 2 more with the same `price_materials`
pattern (`test_manufactured_lots_unknown_item_fk.py`,
`test_manufactured_lots_leak_defense_in_depth.py`) -- fixed by adding
`character_id=None` to each stub's signature. Full regression suite back to
the standing 68/71 baseline (3 pre-existing, environment-only failures
unchanged). Verified against the maintainer's real database: the selected character's
Tritanium now correctly isolates to 140 instead of the pooled 229,301, and
characters who own none of a material correctly show none rather than
inheriting the pool.

## 8. The four JSON caches also had to move (same bug as item 5)

**2026-09-16: done and shipped.** Item 5 moved `db.DB_PATH` and
`auth.TOKENS_DIR` to `%APPDATA%\EveTrader\` but missed four on-disk JSON
caches that were still resolving off their own module's `__file__`:

| cache | constant |
| --- | --- |
| `category_cache.json` | `market_universe.CATEGORY_CACHE_PATH` |
| `etag_cache.json` | `market_universe.ETAG_CACHE_PATH` |
| `market_group_tree_cache.json` | `market_browser.GROUP_TREE_CACHE_PATH` |
| `market_prices_cache.json` | `industry_calculator.constants.MARKET_PRICES_CACHE_PATH` |

They were missed because item 5's pass was looking for **user data** --
things whose loss would be unrecoverable -- and these read as disposable
caches. They aren't disposable enough. Under a PyInstaller onefile build
all four would be written into the per-launch temp extraction dir and
deleted on every exit, so ESI's conditional-request ETags, the market group
tree and the category scope would be refetched from scratch on *every
single launch* -- minutes of extra ESI requests each time, not seconds, and
against the same ~4,500-request budget item 2 already has to be careful
with. Under a Program Files install the write would simply fail for a
normal non-admin account. Neither is visible on a dev checkout, where the
project directory is writable and persistent -- same blind spot as item 5.

Fixed the same way: all four now resolve under `db.DATA_DIR`, plus a new
`db.migrate_legacy_cache_files()` called at startup next to the existing
`migrate_legacy_data_directory()`/`migrate_legacy_tokens_directory()` pair.
Three deliberate differences from the database migration:
- **Per-file, not all-or-nothing.** These are four independent caches, so a
  half-finished move (locked file, disk full) leaves the rest to be picked
  up next launch rather than aborting.
- **Never overwrites.** A cache already at the new location wins over a
  stale leftover in an old checkout; throwing away a warm cache for a stale
  copy would be strictly worse than doing nothing.
- **Failures are logged and skipped, never raised.** This runs before the
  app serves its first page; a cache that can't be moved is a slow next
  scan, not a reason to fail startup.

Worth migrating rather than just letting them regenerate: `etag_cache.json`
alone was **~236MB** on the maintainer's machine, so leaving it behind would mean both
refetching all of it *and* stranding a 236MB orphan inside the
OneDrive-synced project folder -- the same OneDrive-vs-actively-written-file
problem item 5 was glad to get the database out of.

`db._MIGRATED_CACHE_FILENAMES` is deliberately a list of plain filename
strings rather than importing those four constants, so `db.py` doesn't have
to import half the app just to know what to move. That list can drift out
of sync with the real constants, so `test_cache_paths_in_data_dir.py`
asserts every real cache constant's filename appears in it -- adding a
fifth cache or renaming one can't silently skip migration. That test also
covers each path resolving under `DATA_DIR` (and *not* back inside the
project directory), the move preserving contents, the second run being a
clean no-op, an existing cache at the new location surviving, and an
unmovable legacy file not taking startup down.

**The `etag_cache.json` growth problem: capped 2026-09-16, made usable
2026-09-17.** `build_all_hub_caches_async` prunes the cache to only the keys
it actually saw that run, but the targeted path does a merge-save with no
pruning at all, so entries for items/regions never scanned again accumulated
forever -- which is how it reached 225MiB. `ETAG_CACHE_MAX_BYTES` (32MB) now
caps it, evicting oldest-added first, and the file is written with compact
separators.

The first version of that cap was correct but **quadratic**: it re-encoded
the entire cache, popped one entry, and re-encoded again, once per eviction.
Measured against synthetic caches of the real shape (ESI order-book pages,
~1000 orders each): 9MB took 1.5s, 18MB 5.9s, 34MB 21s, 66MB 81s -- cleanly
O(n²), extrapolating to **roughly sixteen minutes** on the real 225MiB
cache. It runs on a background scan thread so it wouldn't have frozen the
UI, but the scan would have appeared to hang at the very end with a core
pegged; and because nothing is written until the shrink finishes, killing
the app mid-grind would leave the oversized file untouched and make the
*next* run pay the same sixteen minutes again -- a hang that looks permanent
rather than one-time.

Rewritten as `_evict_etag_entries_to_fit()`: measure each entry's encoded
cost once, then evict against a running total. O(n), seconds instead of
minutes. `_save_etag_cache` also now writes the bytes it already encoded
rather than re-serializing into the file handle, which makes the ordinary
under-the-cap save *cheaper* than it was before the cap existed (one
serialization instead of two).

`test_etag_cache_cap.py` covers the correctness cases (under the cap nothing
is evicted and round-trips; over it, shrinks to fit keeping the newest; an
unsatisfiable cap empties rather than looping) plus, more usefully, a
**complexity guard**: it counts total bytes serialized during a save and
fails past 10x the cache's own size. Correctness alone can't tell the two
implementations apart -- the quadratic one produced identical output, just
slowly -- and a wall-clock assertion would be flaky and would need a
deliberately huge cache. The byte count is deterministic and
machine-independent: the current implementation measures 2.2x on that test's
data, the old one 94.9x.

One property worth knowing: eviction is by dict insertion order, and Python
dicts don't move a key on update, so this is "least recently ADDED", not a
true LRU. That's the right shape here -- what piles up is entries a targeted
scan touched once and never revisited -- but a long-lived, frequently
refreshed entry can be evicted ahead of a stale one added later.

## 9. The ESI client ID only exists in `.env` -- a packaged build has none

**2026-09-16: mechanism done and shipped. One value left to fill in --
`auth.DEFAULT_CLIENT_ID` is still `""`; see the end of this section.**

The problem: `auth.py` did `load_dotenv()` then `CLIENT_ID =
os.getenv("ESI_CLIENT_ID")`. `.env` is gitignored, is not something a
PyInstaller build would carry, and `load_dotenv()` searches the current
working directory -- which, for an installed app launched from a Start Menu
shortcut, is wherever Windows felt like starting it, not the install
directory. So on a fresh install `CLIENT_ID` was `None`, silently, and the
failure didn't surface until someone clicked "add character" and got a
malformed SSO URL and one of EVE's own error pages.

Item 1 had already done the hard part. With PKCE there's no client secret
anywhere in the flow, so the application ID is just a public identifier for
the registered application -- exactly what EVE's native/PKCE flow expects a
distributed desktop app to ship. What was missing was only the mechanism.

`auth.py` now resolves it from three sources, first non-empty wins:
1. **`ESI_CLIENT_ID` in the environment**, including whatever `load_dotenv()`
   lifted out of a `.env`. The maintainer's own checkout behaves exactly as it did
   before this change, and anyone can point an installed build at their own
   registered application without touching code.
2. **`esi_client_id.txt` next to the code.** Lets a build ship, or a user
   drop in, a different application ID with no rebuild. Same category of
   read-only bundled resource as `db.SCHEMA_PATH`, and safe to read out of
   PyInstaller's extraction dir for the same reason: nothing writes to it.
3. **`auth.DEFAULT_CLIENT_ID`**, baked into the source -- what an ordinary
   packaged build actually uses.

Deliberately NOT under `db.DATA_DIR` like the database and the item 8
caches: this is configuration that ships WITH the app, not per-user state
the app writes. A blank or whitespace-only value at any level falls through
to the next rather than shadowing it, so a stray `ESI_CLIENT_ID=` line left
in a `.env` can't silently mask a working default.

The other half of the fix is the failure mode. A new `require_client_id()`
raises a `RuntimeError` naming **every** way to fix it (all three sources,
where to register an application, and the exact callback URL it must use),
and it's called at the point of USE -- the browser login and both token
POSTs -- rather than at import. Two reasons for that: importing `auth.py`
has to keep working with nothing configured (most routes never touch SSO,
and every script in `regression_tests/` imports it transitively), and
`/characters/add` already catches `Exception` and renders `Login failed:
{exc}` straight onto the characters page, so that text *is* the user-facing
error rather than something buried in a console. `login_via_browser()`
checks it before popping a browser window, so the first sign of trouble
isn't EVE's own error page. The refresh path checks it too -- that one runs
on the background character-data watcher every 5 minutes, where posting
`client_id=None` would have meant an opaque SSO error forever.

`require_client_id()` reads the module-level `CLIENT_ID` at call time rather
than capturing it, which keeps `test_auth_pkce_migration.py`'s existing
`auth.CLIENT_ID = "..."` monkeypatch working. `test_client_id_resolution.py`
covers the precedence in both directions, the packaged-build case, blank
values falling through, import-with-nothing-configured still succeeding, and
-- driving the real route with the real test client -- the actionable
message actually arriving in the rendered HTML.

**What's left: `auth.DEFAULT_CLIENT_ID` is an empty string.** It's a public
identifier, but it's still a specific registered application on
developers.eveonline.com, and every install using it has its ESI calls
attributed to that registration -- so it wants to be filled in deliberately
by whoever owns the application rather than guessed at. Until it's set, a
dev checkout keeps working through source 1 and anything else fails with the
explicit message above instead of silently. Filling it in is a one-line
change before cutting a build others will run.

Related cleanup this makes easy: `ESI_CLIENT_SECRET` in `.env` has been
genuinely dead since item 1 (nothing reads it), so `.env` can eventually be
a dev-only convenience rather than a requirement.

## 10. Hardcoded ports -- `localhost:8080` for login, 5000 for the app

**2026-09-16: found, not started.** Two separate ports, one problem each.

`auth.py` sets `REDIRECT_URI = "http://localhost:8080/callback"` and spins
up its own temporary `HTTPServer(("localhost", 8080), CallbackHandler)` to
catch the SSO redirect. That port can't just be changed at runtime, because
the redirect URI has to match what's registered for the application on
developers.eveonline.com exactly. If anything else on a user's machine is
holding 8080 -- not unusual -- login can't complete. The code already fails
with a clear, specific message rather than crashing ("Couldn't start the
local login server on localhost:8080"), which is the right behavior, but
there's no fallback. **Worth checking before designing around it: whether
CCP's developer portal allows registering more than one callback URL per
application.** If it does, the app can try a small list of ports and use
whichever it got; if it doesn't, the honest answer is a good error message
telling the user what to close, which is roughly what's there now.

**The Flask half is done, 2026-09-16.** `app._select_app_port()` honours an
`EVE_TRADER_PORT` environment override (validated as a real port number, and
deliberately NOT given a fallback scan -- an explicitly chosen port should
fail loudly rather than silently move), otherwise probes from 5000 upward
across `APP_PORT_SCAN_LIMIT` (10) ports and raises a message naming the fix
if none are free. `app.run()` now passes `host`/`port` explicitly and the
chosen URL is printed at startup. Binding stays on `127.0.0.1` rather than
`0.0.0.0`, which is worth keeping deliberately: no Windows Firewall prompt
on first run, and nothing on the local network can reach the app.

**One thing to check on Windows before trusting it.** The probe socket sets
`SO_REUSEADDR`. On Linux that only relaxes `TIME_WAIT` reuse, but Windows is
more permissive -- there `SO_REUSEADDR` lets a socket bind to an address
another socket is *actively listening on*, which is why Microsoft documents
`SO_EXCLUSIVEADDRUSE` as the option to use when you want exclusivity. If
that applies here, the probe would report 5000 as free while another process
is serving on it, and instead of cleanly falling back to 5001 you'd get two
listeners on one port with connections going to whichever socket Windows
picks. This has NOT been verified on a real Windows box (it can't be
reproduced from Linux), so treat it as an open question rather than a known
bug -- but it's worth settling, since detecting a busy port on Windows is
the entire reason this code exists. If it does reproduce, the fix is to set
`SO_EXCLUSIVEADDRUSE` on the probe on win32 and leave `SO_REUSEADDR` for
other platforms.

There is also a small time-of-check/time-of-use gap -- the probe binds,
closes, and then Werkzeug binds again -- so another process could take the
port in between. For a single-user desktop app that's not worth engineering
around, but it's the reason a bind error at `app.run()` is still possible
even with the scan in place.

**No regression test covers any of this yet**, which is the one place this
work departs from the pattern the rest of the packaging items followed. It's
straightforwardly testable: occupy a port with a real socket and assert
`_select_app_port` skips it, set `EVE_TRADER_PORT` to something invalid and
assert the error, occupy the whole scan range and assert the message.

## Personal info / legal, not a code fix

CCP's third-party developer terms cover apps that touch other people's
ESI-authenticated data (wallet, assets, industry jobs, etc., per the scopes
`auth.py` requests) -- worth an actual read before this goes past a small
circle of friends, not just a mental note. Separately, worth deliberately
preserving as a stated design principle once this is handed to others: the
app has **zero telemetry or phone-home today** -- nothing it does calls
home to the maintainer or anywhere but CCP's own ESI. That's a genuinely good privacy
stance for a tool that will hold someone else's wallet/trade history; worth
saying so explicitly (e.g. in a README or first-run screen) rather than
leaving it unstated, and worth deliberately not adding crash reporting /
analytics later without calling that out to whoever's installed it.

## Also worth knowing before distributing (from the 2026-08-29 security
review)

- `tokens/{character_id}.json` and `.env` hold live OAuth tokens and the
  ESI client secret in plaintext with no encryption at rest -- true of
  the maintainer's own install today (acceptable single-user tradeoff) and would
  stay true of anyone else's install too. Not a blocker, but worth an
  honest line in any README about what protection the app does and
  doesn't provide (e.g. "this doesn't protect you from malware or another
  user account on the same machine").
- ~~`Test_auth.py` (a stale pre-multi-character debug script) prints a raw
  token to stdout and is currently broken against the new `get_token(
  character_id)` signature. Delete it or fix it before packaging --
  scripts that print credentials shouldn't ship even dormant/broken.~~
  **Done 2026-09-16** -- no longer in the project folder.
- ~~`ESI_CLIENT_ID.env` is an orphaned duplicate of `.env`'s credentials,
  never loaded by any code. Harmless (gitignored) but worth deleting so
  there's one fewer plaintext copy of the client secret sitting around,
  especially before it might get copied into a packaging build directory.~~
  **Done 2026-09-16** -- no longer in the project folder. (Note that `.env`
  itself still holds the now-dead `ESI_CLIENT_SECRET`; inert since item 1,
  see item 9.)
- Mostly outstanding: the root-level scratch/debug scripts. As of
  2026-09-16 `test_quick_scan.py` and the three `diagnose_*.py` files are
  gone; what's left is `test_alerts_minimal.py` (a bare script, no test
  functions -- it monkeypatches `TRADE_HUBS` at import and kicks off a real
  background scan just by being imported, which is exactly the kind of thing
  that shouldn't be sitting loose at the top level) plus `test_alert_watcher.py`
  and `test_arbitrage_app.py`. None of these print credentials -- that was
  `Test_auth.py`'s specific problem -- so this is tidiness, not hygiene.
  **Keep `test_arbitrage_calculator.py`**: it's a genuine 10-case pytest
  module, and it plus `test_arbitrage_app.py` are what root-level `pytest`
  actually collects (see `pytest.ini`, which only excludes
  `regression_tests/`). The cleanup here is deciding which of these are real
  tests worth moving somewhere deliberate vs. scratch worth deleting -- not
  deleting everything matching `test_*.py`.

## If this actually gets picked up, rough order

1. ~~PKCE auth so no secret ships (`auth.py`).~~ **Done and confirmed
   working live, 2026-08-30** -- see item 1 above.
2. ~~Move `DB_PATH`/`TOKENS_DIR`/etc. to `%APPDATA%` (item 5 above).~~
   **Done and shipped, 2026-08-31** -- see item 5 above.
3. ~~`debug=False` + fix the watcher-thread double-start bug some other
   way (item 6 above).~~ **Done and shipped, 2026-08-31** -- see item 6
   above.
4. ~~Automated first-run SDE import with a progress bar (wraps
   `sde_import.py`).~~ **Done and shipped, 2026-08-31** -- see item 2
   above.
5. ~~Settings screen for the currently-hardcoded assumptions
   (`hauler_config.py`, tax/surcharge defaults).~~ **Done and shipped** --
   see item 4 above (this list previously had it as not-started; it was
   actually already built).
6. ~~Move the four JSON caches to `DATA_DIR` too (item 8 above).~~ **Done
   and shipped, 2026-09-16** -- the same class of bug as step 2, found by
   the 2026-09-16 audit rather than by anything breaking.
7. ~~Ship a default ESI client ID that doesn't depend on `.env` (item 9).~~
   **Mechanism done and shipped, 2026-09-16; a fourth source added
   2026-12-11.** The resolution chain is now: the ID stored by the
   Settings page, then `ESI_CLIENT_ID` in the environment, then
   `esi_client_id.txt`, then `auth.DEFAULT_CLIENT_ID`. The settings source
   is read per call rather than at import, so it takes effect on the next
   login with no rebuild and no restart, and the Settings page prints
   which of the four actually won (`auth.effective_client_id_source`) --
   more than one can hold a value at once, and that is exactly when a
   wrong ID is hardest to diagnose.

   This matters for the distribution question, which was checked against
   CCP's own docs on 2026-12-11. EVE's SSO documentation states the
   Client ID "is public and can be shared, but the secret must be kept
   private", and describes the PKCE flow this app uses as aimed at
   desktop applications that cannot keep a secret -- so baking a default
   ID into a build is legitimate, and users do NOT each need their own
   registration. Two caveats found in the same pass, both worth knowing
   before deciding:

   * The registration stays the builder's, and the licence lets CCP
     "immediately and without notice disable the Application's access".
     If that happens it happens to every install at once, which is the
     reason the settings override above exists.
   * ESI's current rate limiting buckets authenticated routes on
     `<applicationID>:<characterID>` and unauthenticated ones on
     `<sourceIP>`, so users sharing one client ID do NOT share a
     throttle. This was the main technical worry and it does not apply.

   Also note CCP's 2017 licence blog says an author "can't include a
   client ID and secret in the application" and that "the user will need
   to provide their own". That reads as superseded -- it predates PKCE
   for ESI and is about the ID-and-secret pair, where the secret is the
   unshippable half -- but it is CCP-authored and it conflicts with the
   current SSO page, so read `/docs/services/sso/native-flow/` and
   `/applications` before committing. Both block automated fetching, so
   they need opening in a browser.

   Still open: paste the real application ID into
   `auth.DEFAULT_CLIENT_ID` if a zero-setup first run is wanted. No
   longer a hard blocker, since Settings can supply one.

7b. **The User-Agent, found and fixed 2026-12-11 -- this one was a real
   defect, not polish.** ESI's best-practices page asks every caller to
   identify itself and says that not doing so "can lead to your app being
   banned, for various time, from accessing the resources".
   `esi_client.get_headers` -- the function all 21 authenticated request
   sites in that file go through, carrying the wallet, orders, blueprints,
   industry jobs, assets, contracts and the LP store -- returned
   `Authorization` alone, so every one of them went out as a plain
   `python-requests/x.y`. A further 13 unauthenticated sites in the same
   file passed no headers at all, and the two modules that HAD noticed the
   problem each carried their own copy of a literal reading
   "contact: local use only" -- true for one machine, wrong the moment a
   build is handed over. Three different answers to one question.

   `app_identity.py` is now the single answer (a leaf module, so anything
   can import it): app name and version always, plus an optional contact
   stored in settings and editable on the Settings page. The checked-in
   default carries no address, because this file is published. A
   regression test walks the AST of `esi_client`, `market_universe`,
   `sde_import` and `lp_store` and fails if any `requests`/`aiohttp` call
   site passes no headers, so the next one cannot be added unidentified.

   Worth filling the contact in before handing a build to anyone: under a
   shared application ID it is the only way CCP could reach whoever is
   actually running the traffic.
8. ~~Handle the hardcoded ports (item 10).~~ **Flask half done 2026-09-16;
   the probe FIXED and covered 2026-12-11** -- `_select_app_port()` with an
   `EVE_TRADER_PORT` override.

   The open question was whether the `SO_REUSEADDR` probe actually detects
   a busy port on Windows. It does not. On Windows that option permits
   binding to an address and port another socket already holds -- which is
   the opposite of what a probe wants, and Microsoft's own documentation
   recommends `SO_EXCLUSIVEADDRUSE` for exactly this case. A busy port
   could therefore be reported free, the app would announce itself
   listening there, and requests would land on whichever server won. The
   option is gone from the probe and `SO_EXCLUSIVEADDRUSE` is requested
   where it exists (`getattr`, since it is Windows-only).

   Note on the coverage, because it is weaker than it looks: this cannot
   be reproduced on Linux, where `SO_REUSEADDR` only affects `TIME_WAIT`
   sockets and the probe fails on a live listener either way. So
   `test_packaged_launch.py` asserts the socket options the probe ASKS
   FOR, which is where the bug lived, and says so rather than implying it
   has reproduced the Windows behaviour. One run on Windows with something
   already on port 5000 would settle it properly.

   Still open: whether CCP's portal allows more than one callback URL (the
   `localhost:8080` half).
9. ~~Cap or prune `etag_cache.json` growth.~~ **Capped 2026-09-16, and the
   cap made O(n) rather than O(n²) on 2026-09-17** -- see item 8's tail;
   the first version would have hung the first scan for ~16 minutes.
10. ~~PyInstaller packaging.~~ **Done 2026-09-16; the remaining polish done
    2026-12-11** -- `requirements.txt`, `eve_trader.spec`, and an .exe.
    * **Browser auto-open** -- `app.open_browser_when_ready`, started in a
      daemon thread beside `app.run()`. It POLLS the port rather than
      sleeping a fixed delay: a first launch runs schema migrations before
      Werkzeug binds, so a timer loses a race it cannot see and drops the
      user on a connection error while the app is starting normally fine.
      The address is still printed first and unconditionally, because that
      is the fallback for every way opening a window can fail, and
      `EVE_TRADER_NO_BROWSER` switches it off for a headless run.
    * **`upx` off.** It was buying a few MB at the cost of more antivirus
      false positives on an unsigned onefile that already attracts
      SmartScreen. Worth revisiting only alongside code signing.
    * **Icon** -- `eve_trader.ico` at the project root (next to the .spec
      that names it), drawn for this app: three ascending bars, nothing
      from EVE or CCP. Published via `publish.py`'s `BINARY_ALLOWED`,
      which lists binaries by exact name so each is a decision rather than
      a widening category.
    * **Installer** -- `installer.iss` for Inno Setup: Start Menu entry,
      uninstaller, a fixed `AppId` so upgrades replace rather than stack,
      and `PrivilegesRequired=lowest` because the app writes nothing to
      its own directory. `[UninstallDelete]` is deliberately empty, and a
      test parses that section to keep it that way -- uninstalling must
      not destroy the database, the saved logins and months of market
      history.
    * **Console removed, log file added. DECIDED 2026-12-12**, the maintainer,
      reversing the previous day's call: "if pushing to get rid of the
      console and create logs makes it easier for testing and bugs, go
      ahead with the next step." The reason is the one this plan had
      already flagged as worth revisiting: a console is a poor way to
      RECEIVE a bug report, because it scrolls away, it gets
      screenshotted partially, and closing the window destroys the
      evidence.

      What the earlier bullet checked still stands and is worth keeping,
      because it is the usual blocker and turns out not to apply:
      PyInstaller sets `sys.stdout` and `sys.stderr` to None in windowed
      mode, which normally makes every `print()` raise. CPython's
      `print()` returns silently when stdout is None (tested), and
      nothing outside the CLI tools writes to those streams directly --
      so dropping the console discards output rather than crashing on
      it. The log file is what makes that output recoverable.

      `console=False` in the spec (verified by reading the built exe's PE
      subsystem byte: 2 = WINDOWS_GUI), and `app_log.install()` is now
      the FIRST thing `app.py` does. It replaces `sys.stdout` and
      `sys.stderr` with a tee that writes to
      `%APPDATA%\EveTrader\eve_trader.log`, rotating at 1 MB keeping two
      older files. In a checkout stdout still exists, so output goes to
      both the terminal and the file and nothing about working on the app
      changes; only the FILE copy is timestamped.

      Streams were redirected rather than ~127 print() calls rewritten
      onto `logging` -- the redirect catches every one of them, including
      the ones in libraries, and needs no call site to change.

      WHAT THE FIRST REAL FROZEN RUN TAUGHT, and the reason that run
      mattered: Flask's startup banner goes through Click, which on
      Windows writes **bytes** to the stream. `_Tee.write()` did
      `str(text)`, which on a bytes object yields its REPR -- so the log
      contained literal `b" * Serving Flask app 'app'\r\n"` text, and
      because a repr escapes the newline instead of containing one, the
      line buffer never flushed and three unrelated messages ran together
      on one line. Fixed by decoding bytes, stripping the trailing CR,
      and exposing a `.buffer` so a caller wanting the binary stream
      finds one instead of falling back to pushing bytes at `write()`.

      None of that is reachable from a checkout, where stdout is an
      ordinary text stream and nothing writes bytes at it -- which is
      exactly why the packaged build has to be RUN, not just built. The
      suite now covers all three behaviours and all three reverts fail
      it.

    * **Its own window, DONE 2026-12-22** (the maintainer: "work on making it a full
      contained app"). `app_window.py`: pywebview, showing the same pages
      in WebView2, the Edge engine that comes with Windows. The browser is
      still there for a machine without it, for a window that won't open,
      and for whoever prefers it (Settings -> Window).
    * **A folder instead of one exe, 2026-12-22.** `dist\EveTrader\`, with
      `EveTrader.exe` in it. One file unpacked itself into a temp folder on
      every start. Build with `-y`, or PyInstaller stops to ask about the
      folder from last time:

          .\.venv\Scripts\python.exe -m PyInstaller -y eve_trader.spec

      then compile `installer.iss`. The installer asks for a running copy
      to be closed first (`AppMutex`).

    Still open here: **code signing** (declined, see step 5).
11. ~~Clean up the credential-hygiene items (`Test_auth.py`,
    `ESI_CLIENT_ID.env`).~~ **Both deleted 2026-09-16**, along with
    `test_quick_scan.py` and the `diagnose_*.py` scripts. What's left is
    tidiness only -- see the last bullet of "Also worth knowing before
    distributing" for which of the remaining root-level `test_*.py` files
    are real tests to keep and which are scratch.

Rough sizing, updated 2026-12-11: **every step 1-10 is now done**, and the
polish that used to sit under "what's left after that" is done with them --
browser auto-open, `upx` off, an icon, and an installer script. Every one
turned out to be the same shape: small on its own, a real prerequisite
rather than polish, and invisible on a dev machine until someone else
tried a fresh install.

What is actually left, in order:

1. ~~**Rebuild the exe.**~~ Done many times since; see step 10 for the
   command.
2. **Decide the application ID question** (step 7). No longer a blocker in
   either direction: Settings can supply one, so the only decision is
   whether a zero-setup first run is wanted enough to bake a default in.
3. **Fill in the ESI contact** on the Settings page before handing a build
   to anyone -- under a shared application ID it is the only way CCP could
   reach whoever is running the traffic.
4. **Step 11 tidiness** -- an hour.
5. ~~**Code signing.**~~ **DECIDED 2026-12-11: not doing it.** the maintainer, asked
   what would cost money: "I'm not paying for anything." It was the only
   item on this list that cost money rather than time, so the list is now
   entirely free.

   The decision is also better supported than it looks. Checking current
   prices turned up that the usual reason to buy the expensive tier no
   longer applies: SmartScreen reputation now builds by file hash and
   download volume regardless of certificate type, and EV no longer
   grants instant trust. So a certificate would buy a slightly different
   warning rather than no warning. (Both sources for that were
   vendor-adjacent; Microsoft's own page refused an automated read. It
   does not change the decision, but it is secondhand.)

   For the record, what was declined: OV roughly $129-400/yr, EV
   $287-685/yr, plus a hardware token or cloud HSM since the 2023
   CA/Browser Forum rule -- one vendor's token is $379 on its own.

   WHAT UNSIGNED ACTUALLY COSTS: one "Windows protected your PC" screen
   per user on first run (More info -> Run anyway), and some chance of an
   antivirus false positive. For a handful of people who know the maintainer, that
   is a sentence of warning in advance.

   The free mitigations are worth more here than a certificate, and the
   biggest one is already done -- `upx=False` in the spec, which was the
   main unforced contributor to AV false positives. The others, if
   wanted: publish the source (already set up), publish a SHA-256 of the
   installer so a download can be checked against what was built, and
   tell people what the warning looks like before they meet it.

Housekeeping, checked 2026-12-11: the two stale debug logs
(`blueprint_sync_debug.log`, `structure_name_debug.log`) are still sitting
in `%APPDATA%\EveTrader\` from past diagnostic sessions. Nothing in the
code writes them any more -- that was verified, not assumed -- so they are
leftovers on one machine rather than something a fresh install would
create. Delete them whenever. The dead `industry_calculator.py` beside the
package is likewise harmless (a package always wins the import) and still
wants removing.
