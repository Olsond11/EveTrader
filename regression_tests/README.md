# regression_tests/

Regression tests written during recent feature work (Settings page, Potential
Inventions shopping list, the Best Days tab, and the bug fixes found along the
way). Until 2026-09-05 these only ever existed in Claude's own scratch space
and were never saved into this project -- this folder is that fixed.

## Running them

```
python run_all.py
```

runs every `test_*.py` in this folder, each in its own process, and prints a
pass/fail summary. To run just one or a few:

```
python run_all.py test_settings_getters_setters.py test_trade_timing.py
```

or run any single file directly: `python test_settings_getters_setters.py`.

## Why these aren't ordinary pytest tests

The project's own root-level tests (`test_arbitrage_calculator.py` and
friends) use real pytest conventions -- `def test_x():` functions, the
`monkeypatch` fixture, auto-restored patches. These scripts predate that
convention being followed here and instead monkeypatch things at module
level (reassigning a function on another module, sometimes `requests.get`/
`requests.post` directly) without restoring them -- exactly how each one was
built and validated, one file at a time via `python <file>.py`.

That's safe as long as each script gets its own fresh Python process, but
would cause bogus failures if pytest ever imported several of these into one
shared process (one file's patch leaking into the next). That's what
`run_all.py`'s subprocess-per-file design avoids, and it's also why the
project root's `pytest.ini` tells plain `pytest` to skip this folder
entirely (`norecursedirs = regression_tests`) -- so running `pytest` at the
project root only ever touches the real pytest-style tests, never this
folder. Worth a quick sanity check after pulling this in:
`pytest --collect-only` from the project root should list the same tests it
always did, nothing from here.

Converting these into fully isolated pytest tests (fixtures, no
shared-process risk, one `def test_...()` per assertion group rather than
one big script) is real work, and is part of the bigger structural cleanup
still to talk through -- this pass was deliberately just "get them saved,
de-duplicated, and runnable with one command" without changing how any of
them work.

## `test_support.py`

Every script here starts with:

```python
import test_support
test_support.install_stubs()
```

`install_stubs()` fakes out `dotenv`, `requests_oauthlib`, and `aiohttp` --
none of which need to be genuinely installed just to import this app's
modules for testing -- replacing the ~20-30 lines every one of these files
used to duplicate for that with one call. `test_support` also fixes up
`sys.path` so `import db`, `import app`, etc. resolve to the project root
regardless of where these scripts are run from.

A few files additionally override one specific fake beyond the shared one
(e.g. `test_auth_pkce_migration.py` needs an `OAuth2Session` stub with a real
`authorization_url()` method; `test_app_multichar_wiring.py` needs a fake
`jwt` module) -- that's done inline, right after `install_stubs()`, in just
those files.

## Known environment-only failures: none

**The expected result is 78 passed, 0 failed.** If anything is red, something
is actually wrong -- there is no longer a list of failures to wave past.

That wasn't true until 2026-09-24. This section used to name three tests and
assert all three were environment-only: offline, no browser, port races. All
three turned out to be test bugs, every one of them reproducible on any
machine, and the "environment-only" label is the only reason they sat
unexamined for weeks. Worth remembering the next time a red test looks
explainable:

- `test_browser_opportunities_ui.py` located the Sell price cell by
  positional index (`td).nth(8)`), and that index had drifted onto the
  *margin* cell -- whose perfectly correct 10x scaling then looked like a
  Sell price that refused to hold still. **The app was right the whole
  time.** Fixed by giving the cell a `cell-sell-price` class in
  `production.html`, alongside the `cell-build-cost`/`cell-margin`/
  `cell-margin-pct` classes already there, and locating by that. That row
  has 11 cells and five conditional blocks, so a positional index there was
  always going to drift again.
- `test_auth_multichar.py` was stubbing `OAuth2Session.refresh_token`, a
  path `get_token()` stopped taking at the 2026-08-29 PKCE migration. The
  real refresh ran instead, reached `require_client_id()`, and raised
  because a scratch checkout has no `.env`. Now stubs `requests.post`
  (with `auth.CLIENT_ID` set the way `test_auth_pkce_migration.py` does it)
  so everything above the network runs for real, and additionally asserts
  the refresh sends the right character's refresh token and no
  `client_secret`.
- `test_sticky_scrollbar_diagnosis.py` called `httpd.shutdown()` between its
  two passes, so the second pass loaded from a server the test had already
  killed -- a guaranteed `ERR_CONNECTION_REFUSED`, nothing to do with
  displays or port races. **This file has since been deleted** (see below),
  so the fix is only of historical interest; the diagnosis is recorded
  because the mislabelling is the part worth learning from.

## Deleted: test_sticky_scrollbar_diagnosis.py (2026-09-24)

Removed rather than kept green. Once its server-lifecycle bug was fixed it
passed, but it contained **zero assertions** -- it was an exploratory script
that printed sticky-scrollbar geometry while that feature was being built,
and it "passed" merely by not raising. A green tick that can never fail is
worse than no test: it pads the count and implies coverage that isn't there.

`test_sticky_scroll_behavior.py` is the real test for that feature and does
assert on behavior; it is unaffected. If sticky-scrollbar geometry ever needs
investigating again, write the probe fresh against whatever the question
actually is rather than resurrecting this one.

## Added: corp-hangar coverage (2026-10-02)

the maintainer asked whether the app ever looked at the corp hangar (it didn't), then
asked for it with a toggle. Three new files, 84 tests total:

- **`test_corp_hangar_materials.py`** -- corp stock folding into the
  untracked-asset pool and so into shopping lists and Buildable Now;
  per-character corp scoping; the containment walk reaching inside a *corp*
  container; the duplicate-`item_id` staleness guard; the toggle both ways;
  and the separation that matters most -- corp stock must never reach
  personal Holdings, cost basis or any profit figure, because corp ISK isn't
  the maintainer's.
- **`test_corp_hangar_blueprints.py`** -- all four blueprint *listing*
  queries and all three by-`item_id` *lookup* queries. The split between
  those two groups is the point: a first draft moved only the listings onto
  the corp union, so a corp blueprint appeared in the dropdown and then
  rendered "That blueprint couldn't be found" when picked. Also asserts the
  ownership fields stay honest (a corp blueprint has `character_name` None,
  not a corp name smuggled into a character field) and that another corp's
  blueprint stays unresolvable even when its `item_id` is passed directly.
- **`test_corp_hangar_sync.py`** -- the failure handling, which here is the
  *normal* path rather than defensive padding: ESI gates both corp endpoints
  on the in-game **Director** role, so a permanent 403 is an ordinary state
  for some users forever. Asserts each corp step fails independently, a
  failed fetch never empties a table that was already populated, the
  once-per-corporation dedupe, and that the toggle suppresses the calls
  entirely so a non-Director who switched it off gets no 403 logged.

Each was verified to FAIL against the pre-change code, by temporarily making
`report._corp_ids_in_scope` return `[]` (the pre-change world), by
reintroducing the pooled-source bug found mid-build, and by reverting just
the lookup half of the blueprint change.

### A note on `fetch_character_corporation_id`

`_refresh_industry_data` now resolves each character's `corporation_id` from
the PUBLIC `/characters/{id}/` endpoint. Seven existing files that drive a
real refresh gained a stub for it. They all **passed** without one -- the
real call raises a `RequestException` that the sync catches and logs by
design -- but each was paying a pointless network round-trip per character.
Worth knowing if you add another test that calls
`get_or_refresh_character_data`: stub it, or the file quietly gets slower
rather than failing.
