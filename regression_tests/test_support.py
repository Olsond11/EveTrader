"""
test_support.py

Shared setup for every script in this folder (regression_tests/). The maintainer,
2026-09-05, on the app "seeming kind of bloated and spread out": the
single biggest issue wasn't the app's own code at all -- it was that every
regression test written during recent feature work only ever existed in
Claude's own cloud scratch space, never in this project, and each one
hand-copied the same ~20-30 line setup block at the top. This module is
that block, written once.

WHY THESE AREN'T ORDINARY PYTEST TEST FUNCTIONS: each script below works
by monkeypatching things at module level -- reassigning a function on
another module (e.g. `station_trading.peek_full_hub_caches = lambda: ...`),
pointing db.DB_PATH at a scratch file, sometimes replacing requests.get/
requests.post outright. That's exactly how Claude validated each one while
building the corresponding feature, one script per `python <file>.py`
process. pytest's own monkeypatch fixture auto-restores a patch after each
test function, but these files don't use it -- rewriting 60+ of them to do
so, and re-verifying each still tests the same thing afterward, is real
work with real risk of introducing a subtle mistake in the process, for a
step the maintainer explicitly asked to keep low-risk. So instead: these stay
independent scripts, each run in its OWN process (see run_all.py), which
is what actually guarantees one file's patches can never leak into
another's -- no fixture required, and it's the same isolation these tests
were written and validated under. root-level pytest.ini tells plain
`pytest` to skip this folder entirely so it never tries to import (and
thereby execute) all of these into one shared process by accident.

Converting these into properly isolated pytest tests (fixtures, no shared-
process risk) is exactly the kind of "bigger structural" work the maintainer wants
to talk through separately -- this pass is just getting them saved,
de-duplicated, and runnable with one command.

Usage, at the top of each script (after this file's own directory is
already on sys.path -- true automatically when run directly, since Python
puts a script's own directory at sys.path[0]):

    import test_support
    test_support.install_stubs()
    test_support.new_scratch_db()   # only if the script touches the DB
    import db, app, ...             # etc. -- AFTER install_stubs()
"""

import atexit
import os
import shutil
import sys
import tempfile
import threading
import time
import types

# These scripts live one directory below the project root (in
# regression_tests/), so the project's own modules (db, app,
# industry_calculator, ...) aren't importable by default -- Python only
# puts a script's OWN directory on sys.path, not its parent. Fixed here,
# once, as a side effect of importing this module at all (every script
# does `import test_support` before its first `import db`/`import app`),
# computed from this file's own location rather than a hardcoded path so
# it works the same on the maintainer's machine as it did in the sandbox this was
# built in.
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

# A data folder of its own for every script, thrown away afterwards
# (2026-12-23). new_scratch_db only moves the database. The JSON caches and
# the log stayed in the real one, so running the suite on the maintainer's PC, which
# publish.py does, could leave his app with a test's made-up EVE prices for
# a day and an empty download cache. Here rather than in run_all.py, so a
# script run by itself is covered too. db.py reads this once, when it is
# imported, and every script imports this module before that.
assert "db" not in sys.modules, "import test_support before anything of the app's"
_DATA_HOME = tempfile.mkdtemp(prefix="eve_trader_test_")
os.environ["APPDATA"] = _DATA_HOME
# Nor may one ever make a backup among his (backups.py): a test's data would
# push the real ones out.
os.environ["EVE_TRADER_BACKUPS"] = os.path.join(_DATA_HOME, "backups")
atexit.register(shutil.rmtree, _DATA_HOME, ignore_errors=True)


def _let_it_finish():
    """
    Wait for a scan or a refresh the test left running. One that prints
    while Python is closing down kills the process ("Fatal Python error:
    _enter_buffered_busy"), so test_station_scan_flow passed every check and
    still failed, now and then (2026-12-28). The app leaves by os._exit,
    which skips all that.
    """
    deadline = time.monotonic() + 10
    for thread in threading.enumerate():
        if "(worker)" in thread.name or thread.name == "character-data-refresh":
            thread.join(max(0.0, deadline - time.monotonic()))


atexit.register(_let_it_finish)         # after the line above, so it runs before it


def install_stubs():
    """
    Fakes out three packages this app imports but that aren't (and don't
    need to be) actually installed just to run these tests: dotenv and
    requests_oauthlib are only ever used for real OAuth against ESI,
    aiohttp only for the real concurrent multi-region market fetch --
    none of that runs in a test. Idempotent (checks sys.modules first) so
    it's harmless to call from multiple imports in the same process.
    """
    # Not a stub on check_now: test_update_check would end up testing the stub.
    os.environ.setdefault("EVE_TRADER_NO_UPDATE_CHECK", "1")

    if "dotenv" not in sys.modules:
        dotenv_mod = types.ModuleType("dotenv")
        dotenv_mod.load_dotenv = lambda *a, **k: None
        dotenv_mod.find_dotenv = lambda *a, **k: ""
        sys.modules["dotenv"] = dotenv_mod

    if "requests_oauthlib" not in sys.modules:
        oauth_mod = types.ModuleType("requests_oauthlib")

        class FakeOAuth2Session:
            def __init__(self, *a, **k):
                pass

        oauth_mod.OAuth2Session = FakeOAuth2Session
        sys.modules["requests_oauthlib"] = oauth_mod

    if "aiohttp" not in sys.modules:
        aiohttp_mod = types.ModuleType("aiohttp")

        class FakeClientTimeout:
            def __init__(self, *a, **k):
                pass

        class FakeClientSession:
            def __init__(self, *a, **k):
                pass

        aiohttp_mod.ClientTimeout = FakeClientTimeout
        aiohttp_mod.ClientSession = FakeClientSession
        # The family tree of the real ones, which is what catching them
        # depends on: a bad status and a dropped connection are both a
        # ClientError, and only one of them is worth asking again about.
        aiohttp_mod.ClientError = type("ClientError", (Exception,), {})
        aiohttp_mod.ClientResponseError = type("ClientResponseError", (aiohttp_mod.ClientError,), {})
        aiohttp_mod.ClientConnectionError = type("ClientConnectionError", (aiohttp_mod.ClientError,), {})
        sys.modules["aiohttp"] = aiohttp_mod


def block_item_names(names=None):
    """
    Stop ESI's /universe/names/ being asked to name items.

    THE SUITE MUST NOT TOUCH THE NETWORK. Reached from anything that
    reads about an item the local table has never held -- which, since
    2026-12-17, includes ranking a loyalty store: a brand-new store's
    items exist in no asset list and no order, so lp_store names the ones
    it does not know (see _name_unnamed_items).

    That change immediately put test_lp_store.py on the network. It still
    PASSED, because a failed names call is swallowed on purpose -- names
    are cosmetic and the ranking is not -- which is exactly how
    test_corp_hangar_blueprints hid the same fault for weeks.

    `names` is an optional {type_id: name} fixture; anything not in it
    comes back as "item <id>", which is enough for a test that only needs
    the call not to go out. Patches esi_client's own attribute, which is
    what lp_store calls through.

    NOT part of install_stubs, deliberately: test_item_name_batch_bisect
    tests fetch_item_names ITSELF, and a stub applied to every test would
    leave it asserting nothing while looking green.
    """
    import esi_client

    fixture = dict(names or {})

    def fake_fetch_item_names(type_ids):
        return [{"id": int(t), "category": "inventory_type",
                 "name": fixture.get(int(t), f"item {int(t)}")}
                for t in type_ids]

    esi_client.fetch_item_names = fake_fetch_item_names
    return fake_fetch_item_names


def block_location_lookups(name_prefix="Test Station"):
    """
    Stop market_universe from reaching ESI for station and system names.

    THE SUITE MUST NOT TOUCH THE NETWORK (2026-10-30). These two are the
    leak that keeps coming back, because neither looks like a fetch at
    the call site: get_station_name and get_location_security are
    reached from undercut_check._fetch_one_order_status, so ANY test
    that renders My Orders or builds order statuses pulls on them, and
    a test that inserted a `stations` row still falls through to ESI for
    the system's security status.

    Found by scanning every test with requests.adapters.HTTPAdapter.send
    patched to raise -- four files were calling out, including one
    written the same day the suite was declared offline. A rule nothing
    checks is a rule that quietly stops being true, so this lives in the
    shared helper rather than in each test that happens to remember.

    A test that cares about the real resolution can still patch these
    back to whatever it needs; this is a default, not a lock.
    """
    import market_universe

    # Blocked at the FETCHERS, not at get_station_name. The first
    # attempt patched the public helpers and the scan still found the
    # calls: the real traffic comes from ensure_station_names_cached,
    # which fans _fetch_station_info out across a ThreadPoolExecutor and
    # is reached from several routes that never mention a station name.
    # Stubbing the private fetchers catches every caller, present and
    # future, instead of however many entry points happen to exist today.
    #
    # They raise RequestException because that is what every caller is
    # already written to handle -- so the app behaves exactly as it does
    # when ESI is unreachable, which is the honest thing for a test to
    # be exercising anyway.
    import requests

    def unreachable(*a, **k):
        raise requests.exceptions.RequestException(
            "blocked by test_support.block_location_lookups")

    for fetcher in ("_fetch_station_info", "_fetch_structure_info",
                    "_fetch_structure_info_any_character", "_fetch_system_info",
                    "_fetch_constellation_region"):
        if hasattr(market_universe, fetcher):
            setattr(market_universe, fetcher, unreachable)
    return market_universe


def block_market_prices(prices=None):
    """
    Stop ESI's /markets/prices/ being fetched for real.

    THE SUITE MUST NOT TOUCH THE NETWORK. This one is unusually good at
    hiding: get_adjusted_prices() caches to disk, so on any machine that
    has run the app for real the cache is warm and no request goes out.
    The network scan therefore came back clean for weeks on the
    development sandbox while the same tests called ESI on a cold
    checkout -- which is the state every new tester and every CI box is
    in.

    Blocked at the FETCHER rather than at get_adjusted_prices, for the
    same reason block_location_lookups patches the private fetchers:
    industry_calculator.pricing holds its own module-local reference, so
    stubbing the package attribute misses it entirely. That mistake was
    made once here already. One stub at the bottom catches every caller,
    present and future.

    Reached from the cost-basis sanity gate and from install-cost
    estimation, so it is pulled in by far more tests than obviously
    involve prices -- anything touching manufactured lots, the Build
    Plan, opportunities, or the --lots diagnostic.

    `prices` is an optional {type_id: adjusted_price} fixture. The
    default of "no prices at all" suits tests that merely need the call
    not to happen, but it is NOT neutral everywhere: install-cost
    estimation prices a build from these, so a test whose economics
    depend on a job cost needs real-looking numbers here. Discovering
    that is what revealed test_opportunities_per_run_revenue had been
    quietly ranking its blueprint against whatever the LIVE Jita market
    happened to say that day -- an assertion that could change meaning
    overnight without a line of code changing.
    """
    import esi_client

    rows = [{"type_id": tid, "adjusted_price": price, "average_price": price}
            for tid, price in (prices or {}).items()]
    esi_client.fetch_market_prices = lambda *a, **k: rows

    # The ON-DISK CACHE has to be neutralised too, and this is the part
    # that matters most. get_adjusted_prices() returns a cached value
    # before it ever calls the fetcher, and that cache lives in the data
    # directory -- which new_scratch_db() does NOT redirect. So a stub on
    # the fetcher alone is silently bypassed whenever a cache file
    # exists, which is exactly how a real ESI call hid behind a warm
    # cache on the development machine while firing on every cold
    # checkout. Forcing a cache miss makes the stub actually load-bearing
    # and makes the fixture, not leftover local state, decide the result.
    import industry_calculator.pricing as _pricing

    _pricing._load_adjusted_prices_cache = lambda *a, **k: None
    _pricing._save_adjusted_prices_cache = lambda *a, **k: None
    return esi_client


def block_contract_sync():
    """
    Stop the contracts step of the character refresh from reaching ESI.

    Must be called AFTER `import app` (unlike install_stubs), because it
    patches names on app's own namespace -- that is where
    app_routes.character_data reaches them, via `_app.X`.

    WHY THIS EXISTS, and the lesson worth keeping: contract sync was
    added to _refresh_industry_data on 2026-11-06, and that one line
    instantly put TWO already-passing tests back on the network --
    test_app_multichar_wiring and
    test_refresh_character_data_manufactured_lots. Neither was wrong.
    Each stubs every ESI function the refresh touched on the day it was
    written, which is all a test can do; a step added later is a step
    nobody stubbed. The failure was also intermittent rather than loud,
    because the new step catches RequestException by design, so in the
    sandbox it degraded to a one-line "sync skipped" and the suite still
    reported green -- on the maintainer's machine, with real network, those same
    tests would have made real calls to ESI with fake tokens.

    So the rule generalises: EVERY TIME A NEW ESI STEP IS ADDED TO THE
    REFRESH, the tests that drive the refresh need stubs they cannot
    know to write. Blocking it here, in the shared helper, is what makes
    that a one-line fix in one place rather than an archaeology exercise
    across two dozen files.

    Returns the list that records (character_id, contract_id) item
    reads, for a test that wants to assert on them; by default nothing
    is fetched and nothing is stored.
    """
    import app

    reads = []

    app.fetch_character_contracts = lambda char_id, token: []
    app.store_contracts = lambda char_id, data: 0

    def _items(char_id, contract_id, token):
        reads.append((char_id, contract_id))
        return []

    app.fetch_contract_items = _items
    app.store_contract_items = lambda contract_id, data: 0
    app.contracts_missing_items = lambda character_id=None, limit=None: []
    return reads


def new_scratch_db():
    """
    Points db.DB_PATH at a brand-new, empty scratch SQLite file with
    schema migrations already applied, and returns its path. Every script
    that touches the database calls this once, near the top, right after
    install_stubs() -- so tests never read or write the maintainer's real
    eve_trader.sqlite. Must be called AFTER install_stubs() (db
    transitively imports esi_client, which imports the stubbed packages
    above).
    """
    import tempfile
    import db

    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    db.DB_PATH = tmp.name
    db.run_schema_migrations()
    return tmp.name
