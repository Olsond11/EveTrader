import math
import os
import socket
import sys
import threading
import time
import traceback
import webbrowser
from urllib.parse import urlparse

import requests
from flask import Flask, render_template, redirect, url_for, request, jsonify, send_from_directory
import db
from db import get_connection, run_schema_migrations, get_setting, set_setting
from report import get_profit_by_item, get_total_broker_fees, get_total_sell_value, get_holdings_with_cost_basis, get_broker_fees_by_type_id, tag_personal_holding, untag_personal_holding
import auth
from auth import get_token
from esi_client import (
    fetch_wallet_transactions, fetch_wallet_journal,
    fetch_item_names, store_items, store_transactions, store_journal_entries,
    open_market_details, set_autopilot_waypoint,
    fetch_character_skills, store_character_skills,
    fetch_character_blueprints, store_character_blueprints,
    fetch_character_industry_jobs, store_character_industry_jobs,
    fetch_character_assets, store_character_assets,
    fetch_character_corporation_id, store_character_corporation,
    fetch_corporation_info, store_corporation,
    fetch_corporation_assets, store_corporation_assets,
    fetch_corporation_blueprints, store_corporation_blueprints,
    fetch_corporation_industry_jobs, store_corporation_industry_jobs,
    record_corporation_sync_failure,
    fetch_character_contracts, store_contracts,
    fetch_contract_items, store_contract_items, contracts_missing_items,
    record_contracts_sync,
)
from matching import run_matching
from undercut_check import get_order_statuses, sync_character_orders
from arbitrage_calculator import (
    scan_hub_against_all, TRADE_HUBS, MIN_PROFIT_MARGIN, MIN_FILL_VALUE_ISK, get_hub_cache_status,
    get_default_sales_tax_rate, set_default_sales_tax_rate, get_default_broker_fee_rate, set_default_broker_fee_rate,
    EXIT_MODES, EXIT_INSTANT, EXIT_SELL_ORDER, DEFAULT_EXIT_MODE, DEFAULT_MAX_UNITS_DAYS_OF_VOLUME,
)
import hauler_config
import event_calendar
import http_pool
import market_browser
import app_identity
import app_lifecycle
import app_window
import app_log
import undercut_check
import update_check
import market_history
import market_universe
import market_volatility
import my_jobs
import station_trading
import industry_calculator
import manufactured_lots
import sde_import
import trade_timing
from background_job import BackgroundJob

app = Flask(__name__)

# The maintainer, 2026-09-14: without this, Flask/Jinja only ever compiles each
# template ONCE per process and caches it in memory for that process's
# entire lifetime -- it does NOT re-check the .html file's mtime on later
# requests unless app.debug is True (which it isn't, deliberately -- see
# _DEBUG_MODE above) or this is set explicitly. That silently broke the
# "just refresh the page, no restart needed" guidance given for template-
# only changes: any template already rendered once since the last restart
# keeps serving its stale, in-memory-compiled version forever, no matter
# how many times the file on disk changes or the page is refreshed --
# exactly what happened with the shopping-list "Copy list" button fix.
# This does add one filesystem stat() per template per request to check
# its mtime, which is negligible, and carries none of the interactive-
# debugger security exposure that keeps _DEBUG_MODE itself off.
app.config["TEMPLATES_AUTO_RELOAD"] = True


# Make `import app as _app` (used throughout app_routes/*.py -- see their
# own docstrings) always resolve to THIS already-executing module object,
# whether this file is run directly (`python app.py`) or imported normally
# (`import app as flaskapp` in tests/other code).
#
# Python does NOT automatically register a directly-run script under its
# own filename-derived module name -- only under "__main__". So without
# this line, running `python app.py` and then having any app_routes file
# execute `import app as _app` would make Python treat "app" as a brand-
# new, never-yet-imported module and execute this ENTIRE file's body a
# SECOND time from scratch as a separate module object (its own distinct
# `app` Flask instance, its own distinct ALERTS/SCAN_RESULTS/etc.) --
# silently breaking every route's shared state and registering every route
# twice. Verified empirically in a sandbox (two independent reproductions:
# plain `python <script>.py`, and `runpy.run_path(..., run_name="__main__")`
# matching test_watcher_guard.py's own technique) both without this line
# (double execution occurred) and with it (single execution, state
# correctly shared). `setdefault` (rather than a plain assignment) is a
# no-op on the ordinary `import app as flaskapp` path, since Python has
# already registered this module under "app" itself in that case.
sys.modules.setdefault("app", sys.modules[__name__])

# EVERYTHING THIS APP PRINTS, INTO A FILE -- installed before any other
# startup step so the migrations, the schema upgrade and anything that
# fails during them are all captured (2026-12-12). A log that starts
# after the interesting part is no log at all.
#
# In a dev checkout this ADDS a file copy and leaves the console exactly
# as it was. In the packaged build, where console=False means
# sys.stdout is None, the file is the only copy. See app_log's docstring.
app_log.install()

# One-time move of the database and saved character tokens out of the
# project checkout into %APPDATA%\EveTrader\ (the maintainer, 2026-08-31 -- see
# PACKAGING_PLAN.md item 2). Must run FIRST, before run_schema_migrations()
# below opens the very first database connection and before
# ensure_legacy_character_migrated() reads/writes any token file --
# otherwise either could quietly create/operate on a brand-new empty
# location while a real existing db/tokens directory still sat at the old
# path. Safe/idempotent to run every startup; see each function's own
# docstring for why.
db.migrate_legacy_data_directory()
auth.migrate_legacy_tokens_directory()
# Same move, for the four JSON caches that were missed by the 2026-08-31
# pass above because they read as disposable rather than as user data
# (the maintainer, 2026-09-16 -- see db.migrate_legacy_cache_files' own docstring for
# why they aren't disposable enough, and PACKAGING_PLAN.md item 5). Runs
# here rather than lazily on first cache read so the ~236MB etag cache
# gets moved once at startup instead of being silently abandoned and
# refetched by whichever scan happens to look first.
db.migrate_legacy_cache_files()

# Runs on every app startup, before any route can touch the database --
# picks up any new columns/tables Schema.sql has gained since this
# person's live db was first created (see db.run_schema_migrations'
# docstring). Safe/idempotent to run every time.
run_schema_migrations()

# One-time upgrade for a pre-multi-character install (the maintainer, 2026-08-29) --
# moves a still-existing legacy token.json into the new per-character
# token layout and backfills character_id onto that character's
# pre-existing rows. No-ops immediately (see its own docstring) on a
# fresh install or one that's already been migrated, so this is safe and
# cheap to run on every startup rather than needing its own "have I done
# this before" flag.
auth.ensure_legacy_character_migrated()

DEFAULT_CARGO_M3 = 5000
DEFAULT_HUB = "Dodixie"
# The maintainer, 2026-09-03: user-editable from the Settings page rather than
# requiring a source edit -- get_default_hub()/set_default_hub() below
# back this with app_settings; DEFAULT_HUB itself remains the shipped
# fallback default. Deliberately NOT applied to LAST_SCAN_PARAMS/
# LAST_STATION_SCAN_PARAMS's dict-literal initial values just below --
# those are seeded once at import time to represent "no scan has run
# yet," not a per-request fallback, so they stay pinned to the constant.
DEFAULT_HUB_SETTING_KEY = "default_hub"


def get_default_hub():
    """Live default trade hub, falling back to DEFAULT_HUB when never set
    or when the saved value isn't one of TRADE_HUBS anymore -- same
    "saved value falls back to a sane default" pattern used throughout
    this app (liquidity preset, cargo profile, selected character)."""
    saved = get_setting(DEFAULT_HUB_SETTING_KEY)
    if saved in TRADE_HUBS:
        return saved
    return DEFAULT_HUB


def set_default_hub(hub_name):
    set_setting(DEFAULT_HUB_SETTING_KEY, hub_name)
# Shown pre-filled in the UI as a percentage; converted back to a fraction
# (e.g. 3.0 -> 0.03) before being passed into scan_hub_against_all.
DEFAULT_MIN_PROFIT_MARGIN_PCT = MIN_PROFIT_MARGIN * 100
# Liquidity/fill thresholds -- same pre-filled-then-overridable pattern as
# min_profit_margin_pct above. Exposed on the scan form so these can be
# loosened or tightened per scan without a code change; see
# market_universe.MIN_ORDER_COUNT/MIN_ISK_DEPTH and
# arbitrage_calculator.MIN_FILL_VALUE_ISK for what each one actually gates
# and why their defaults are what they are.
DEFAULT_MIN_ORDER_COUNT = market_universe.MIN_ORDER_COUNT
DEFAULT_MIN_ISK_DEPTH = market_universe.MIN_ISK_DEPTH
DEFAULT_MIN_FILL_VALUE_ISK = MIN_FILL_VALUE_ISK
SCAN_PROGRESS = {
    "status": "idle",
    "percent": 0,
    "step": "waiting",
    "message": "Ready",
    "eta_seconds": 0,
    "total_steps": 0,
    "completed_steps": 0,
    "hub_total": 0,
    "hub_done": 0,
    "started_at": None,
    "segment_started_at": None,
    "updated_at": None,
}
SCAN_RESULTS = None
SCAN_LOCK = threading.Lock()
# The GET /arbitrage route used to always render the page using the
# hardcoded DEFAULT_HUB/DEFAULT_CARGO_M3/DEFAULT_MIN_PROFIT_MARGIN_PCT
# constants instead of whatever was actually used for the most recent
# scan -- so every completed scan's own JS redirects back to /arbitrage
# (see the "window.location.href = '/arbitrage'" in arbitrage.html), and
# that fresh page load mislabeled every result section with the DEFAULT
# origin hub instead of the real one. Picking any origin hub other than
# "Dodixie" would then show hub-pair headers like "Dodixie <-> Dodixie"
# for what was actually e.g. "Jita <-> Dodixie" -- the data itself was
# correct, only the label was wrong. Tracking the real last-used
# parameters here and rendering from them fixes that.
LAST_SCAN_PARAMS = {
    "origin_hub": DEFAULT_HUB,
    "cargo_m3": DEFAULT_CARGO_M3,
    "target_hubs": None,  # None means "not run yet" -> template defaults to all-checked
    # From Jita to Dodixie is one way, unless he ticks "and back" (the maintainer,
    # 2026-12-26: "it is giving me results for both ways").
    "both_ways": False,
    "min_profit_margin_pct": DEFAULT_MIN_PROFIT_MARGIN_PCT,
    "min_order_count": DEFAULT_MIN_ORDER_COUNT,
    "min_isk_depth": DEFAULT_MIN_ISK_DEPTH,
    "min_fill_value_isk": DEFAULT_MIN_FILL_VALUE_ISK,
    # None means "not a specialized-hold scan" (the normal, unrestricted
    # category universe). When set, it's a tuple of market group names
    # (see market_universe.SPECIALIZED_HOLD_PRESETS) the scan was
    # restricted to -- kept so a page reload can re-select the right
    # dropdown option, same pattern as the liquidity preset matching.
    "hold_category_names": None,
    # False = normal ship-cargo scan (cargo_m3 caps trade size, no
    # freight fee). True = paying a courier instead (see
    # arbitrage_calculator.calculate_arbitrage_from_cache's freight_mode)
    # -- cargo_m3 stops being a cap, a freight fee is charged against
    # each route, and results carry daily-volume context. Tracked here so
    # a page reload re-selects the checkbox and the results table shows
    # the right columns for whichever kind of scan actually ran.
    "freight_mode": False,
    # How the trade exits at the far end (the maintainer, 2026-10-05) -- see
    # arbitrage_calculator.EXIT_MODES. "sell_order" is the default: it
    # models listing the cargo at the destination rather than dumping it
    # into existing buy orders, which is the only one of the two that
    # surfaces the routes people actually fly.
    "exit_mode": DEFAULT_EXIT_MODE,
    # 0 means "no budget set" -- scan as if ISK weren't the constraint.
    "isk_budget": 0.0,
    # Days of the destination's own traded volume a single trade may be
    # sized to. 0 goes back to pure cargo/capital sizing, which is what was
    # asking the maintainer to buy a hold full of something nobody there buys.
    "max_units_days_of_volume": DEFAULT_MAX_UNITS_DAYS_OF_VOLUME,
}

# Station trading has its own scan/lock/results state, separate from the
# hub-to-hub scanner's -- they're independent scans (single-station order
# book vs. whole-region caches) and can run concurrently without
# interfering with each other. Kept deliberately simpler than
# SCAN_PROGRESS (no percent/ETA) since a single-region fetch is much
# shorter than the hub-to-hub scanner's multi-hub, multi-step scan.
STATION_SCAN_JOB = BackgroundJob()
LAST_STATION_SCAN_PARAMS = {
    "hub_name": DEFAULT_HUB,
    "isk_budget": station_trading.DEFAULT_ISK_BUDGET,
    "min_margin_pct_pct": 0.0,  # shown/entered as a percentage in the UI, same pattern as min_profit_margin_pct
    "min_daily_orders": station_trading.MIN_DAILY_ORDER_COUNT,
    "max_jumps": station_trading.DEFAULT_MAX_JUMPS,
    "max_units_days_of_volume": station_trading.DEFAULT_MAX_UNITS_DAYS_OF_VOLUME,
    # The slow-order screener is the one substrategy that can spend ESI
    # calls of its own, so it is the one with an off switch -- and the
    # switch has to survive a page reload like every other scan setting.
    "include_standing": True,
}


# Single source of truth for whether app.run() at the very bottom of this
# file uses Werkzeug's debugger + auto-reloader (the maintainer, 2026-08-31 --
# PACKAGING_PLAN.md item 3: debug=True can't ship, since the interactive
# in-browser debugger it enables allows arbitrary code execution from
# whatever can reach the port). _START_BACKGROUND_WATCHERS just below and
# the app.run() call at the bottom both key off this ONE constant rather
# than each separately hardcoding True/False, specifically so they can
# never independently drift out of sync with each other again -- which is
# exactly how the debug=False case below would otherwise silently break.
_DEBUG_MODE = False
DEFAULT_APP_HOST = "127.0.0.1"
DEFAULT_APP_PORT = 5000
APP_PORT_SCAN_LIMIT = 10


# How a second launch recognises an instance of THIS app, as opposed to
# anything else that happens to hold the port.
INSTANCE_PING_PATH = "/__eve_trader_instance"
INSTANCE_PING_TIMEOUT_SECONDS = 3
INSTANCE_SHOW_PATH = "/__eve_trader_show"


app_lifecycle.install(app)


@app.route(INSTANCE_PING_PATH)
def instance_ping():
    """
    Identify this process to another launch of the same app.

    Deliberately tiny and unauthenticated: it is bound to localhost like
    everything else here, and it answers exactly one question -- "is the
    thing on this port an EVE Trader, and which process is it?"
    """
    return jsonify({"app": app_identity.APP_NAME,
                    "version": app_identity.APP_VERSION,
                    "pid": os.getpid(),
                    "window": app_window.is_open()})


@app.route(INSTANCE_SHOW_PATH, methods=["POST"])
def instance_show():
    """Started again while its window was already open: bring that one to the front."""
    return jsonify({"shown": app_window.bring_forward()})


def find_running_instance(host=DEFAULT_APP_HOST, port=DEFAULT_APP_PORT):
    """
    The already-running instance's details, or None.

    WHY THIS EXISTS, and it is the worst bug this app has had. The maintainer's
    machine, 2026-12-18, listed TWELVE EveTrader processes -- six
    instances, the oldest up since the previous morning:

        EveTrader  8124 12/17/2026  6:34:22 AM
        EveTrader 17256 12/17/2026 11:45:44 AM
        EveTrader 26056 12/18/2026 12:17:12 AM          (and so on)

    Every launch found port 5000 busy and _select_app_port helpfully
    scanned on to 5001, 5002, 5003 -- starting a COMPLETE second
    application each time: its own Flask server, its own character-data
    watcher, its own alert watcher, its own update check, all sharing one
    database, one set of tokens and one log file.

    Six copies polling ESI from one IP with one application id is what
    actually exhausted the rate limits. It also explains log lines that
    looked like a single process looping -- "Matching complete" three
    times in 26 seconds was three different processes, each with its own
    in-memory cache, each certain it was the only one.

    The port scan was meant kindly. On this app it turned "the user
    double-clicked the icon again" into "another copy runs for a day".

    Returns None when nothing answers, or when what answers is not us --
    a stray service on 5000 is a different situation, and the caller
    still falls back to scanning for that one.
    """
    try:
        resp = requests.get(f"http://{host}:{port}{INSTANCE_PING_PATH}",
                            timeout=INSTANCE_PING_TIMEOUT_SECONDS)
        if resp.status_code != 200:
            return None
        payload = resp.json()
    except Exception:
        return None
    if not isinstance(payload, dict) or payload.get("app") != app_identity.APP_NAME:
        return None
    return payload


def find_other_copy(host=DEFAULT_APP_HOST):
    """
    The copy that is already running, with its port, or None.

    On the first port a launch would try, and past it only for as long as
    those are taken: a copy always has the first port that was free.
    """
    for port in _candidate_ports():
        if _port_is_free(host, port):
            return None
        found = find_running_instance(host, port)
        if found:
            return {**found, "port": port}
    return None


def hand_over_to(running):
    """
    Show the copy that is already open instead of starting this one.
    False if it is just closing, and this launch should go ahead after all.
    """
    url = f"http://{DEFAULT_APP_HOST}:{running['port']}"
    print(f"EVE Trader is already running (pid {running.get('pid')}) at {url}. "
          f"Showing that instead of starting a second copy.", flush=True)
    if running.get("window"):
        app_window.let_it_come_forward(running.get("pid"))
        try:
            return requests.post(url + INSTANCE_SHOW_PATH, timeout=20).json()["shown"]
        except Exception:
            return False
    try:
        webbrowser.open(url)
    except Exception:
        # The address is printed above either way; a browser that will not
        # open is not a reason to start a second server.
        pass
    return True


def _candidate_ports(preferred_port=DEFAULT_APP_PORT):
    configured_port = os.getenv("EVE_TRADER_PORT")
    if configured_port:
        try:
            preferred_port = int(configured_port)
        except ValueError as exc:
            raise RuntimeError("EVE_TRADER_PORT must be a valid TCP port number") from exc
        if not 1 <= preferred_port <= 65535:
            raise RuntimeError("EVE_TRADER_PORT must be between 1 and 65535")
        return [preferred_port]
    return list(range(preferred_port, preferred_port + APP_PORT_SCAN_LIMIT))


def _port_is_free(host, port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        # NO SO_REUSEADDR HERE (removed 2026-12-11 -- PACKAGING_PLAN.md
        # item 10 listed "verify the SO_REUSEADDR probe actually detects
        # a busy port on Windows" as open, and the answer is that it
        # does not).
        #
        # This probe asks one question: is anything already using this
        # port? SO_REUSEADDR makes the answer less likely to be "yes".
        # On Windows it permits binding to an address and port another
        # socket is already bound to -- Microsoft's own documentation
        # recommends SO_EXCLUSIVEADDRUSE instead for exactly this
        # reason -- so the probe could succeed on a busy port, the app
        # would report itself listening there, and requests would land
        # on whichever server won. On POSIX the option only affects
        # TIME_WAIT sockets, so dropping it costs nothing and makes the
        # probe stricter. Either way a probe wants the DEFAULT bind
        # semantics, which is to fail when the port is taken.
        #
        # SO_EXCLUSIVEADDRUSE is Windows-only, hence getattr: asking
        # for it where it doesn't exist would raise AttributeError at
        # startup on the machine this is developed on.
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is not None:
            try:
                probe.setsockopt(socket.SOL_SOCKET, exclusive, 1)
            except OSError:
                # Refused by the platform: fall through and probe with
                # default semantics rather than refusing to start. A
                # slightly weaker check still beats no app.
                pass
        try:
            probe.bind((host, port))
        except OSError:
            return False
        return True


def _select_app_port(host=DEFAULT_APP_HOST, preferred_port=DEFAULT_APP_PORT):
    """Return a free localhost port, preferring the configured default."""
    ports = _candidate_ports(preferred_port)
    for port in ports:
        if _port_is_free(host, port):
            return port

    raise RuntimeError(
        f"EVE Trader could not find a free port on {host} starting at {ports[0]}. "
        "Close the application using that port or set EVE_TRADER_PORT to an available port."
    )


# How long open_browser_when_ready waits for the server to start accepting
# before giving up and just printing the address. Generous on purpose: a
# first launch runs schema migrations before it serves anything, and on a
# cold disk that is seconds rather than milliseconds. Giving up early would
# put us back where we started, with a user staring at a console.
BROWSER_WAIT_SECONDS = 20.0
BROWSER_POLL_SECONDS = 0.1
# Set to anything non-empty to stop the browser opening -- for running this
# headless, under a service wrapper, or on a machine where the default
# browser is something you don't want launched.
NO_BROWSER_ENV = "EVE_TRADER_NO_BROWSER"


def _wait_until_listening(host, port, wait_seconds=BROWSER_WAIT_SECONDS,
                          poll_seconds=BROWSER_POLL_SECONDS):
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=poll_seconds):
                return True
        except OSError:
            time.sleep(poll_seconds)
    return False


def open_browser_when_ready(url, host, port,
                            wait_seconds=BROWSER_WAIT_SECONDS,
                            poll_seconds=BROWSER_POLL_SECONDS):
    """
    Wait until the server is actually accepting, then open the browser.

    What the app does when it isn't in a window of its own: see
    app_window.why_not.

    POLLS RATHER THAN SLEEPING A FIXED DELAY. The obvious version is a
    timer for a second or two, and it loses a race it cannot see: a first
    launch runs schema migrations before Werkzeug binds, so the browser
    can arrive at a port nothing is listening on yet and show a connection
    error. The user then has a failed tab and no idea the app is fine. A
    poll costs nothing and is right in both cases.

    Returns True if a browser was opened. Never raises: this is a
    convenience, and failing to open one must not stop an app that is
    running perfectly well -- which is also why the caller prints the
    address regardless of what happens here.
    """
    if os.getenv(NO_BROWSER_ENV):
        return False

    if not _wait_until_listening(host, port, wait_seconds, poll_seconds):
        print(
            f"EVE Trader is taking longer than {wait_seconds:.0f}s to start listening, so "
            f"your browser wasn't opened automatically. Once it has started, go to {url}",
            flush=True,
        )
        return False

    try:
        # webbrowser.open can return False, and can also claim success
        # without a visible window -- auth.py's login flow already
        # documents that. Hence the printed address either way: the one
        # thing that must not happen is a user with no window and no URL.
        if webbrowser.open(url):
            return True
        print(f"Couldn't open a browser automatically. Go to {url}", flush=True)
        return False
    except Exception as exc:
        print(f"Couldn't open a browser automatically ({exc}). Go to {url}", flush=True)
        return False

# When _DEBUG_MODE is True, Werkzeug's auto-reloader spawns a child
# subprocess to actually serve requests (marked with WERKZEUG_RUN_MAIN=true
# in its environment) while the original parent process becomes a pure
# file-watcher. Critically, the parent executes every module-level
# statement -- including the start_*_watcher() calls below -- once on its
# own before the child even starts, so without this guard both background
# watcher threads get started twice: once in the parent process (which
# never serves any traffic) and once in the child that actually does.
# Gating on WERKZEUG_RUN_MAIN ensures they start exactly once, in the
# process that's actually serving requests.
#
# When _DEBUG_MODE is False (2026-08-31 onward -- see above), app.run()
# never spawns a reloader child at all: the single `python app.py`
# process IS the one and only process that will ever serve traffic, so
# `not _DEBUG_MODE` on its own is enough reason to start the watchers --
# checking WERKZEUG_RUN_MAIN in that case would wrongly find it unset
# (nothing ever sets it, because no reloader ever runs) and silently skip
# starting them forever, taking wallet auto-refresh and alerts down with
# it. This is a real gap the debug=False switch would otherwise have
# opened silently -- see test_watcher_guard.py's "no reloader at all"
# case.
#
# The `__name__ != "__main__"` clause is unrelated to any of the above --
# it keeps watchers starting immediately when this module is merely
# imported (e.g. by a test suite) rather than run as a script, regardless
# of _DEBUG_MODE, since no reloader is ever involved in that case either.
_START_BACKGROUND_WATCHERS = (
    not _DEBUG_MODE
    or __name__ != "__main__"
    or os.environ.get("WERKZEUG_RUN_MAIN") == "true"
)


# The manufacturing-opportunities scanner (industry_calculator.
# scan_manufacturing_opportunities) deliberately never builds
# station_trading's shared 5-hub cache itself -- see that function's
# docstring for why (same 429 risk that already hit My Orders once).
# This is the opportunities page's own "warm it now" action: a lighter
# background trigger than a full Station Trading scan (station/margin/
# flip/haul math), since all the opportunities page actually needs is the
# raw order-book snapshot get_or_build_full_hub_caches() builds. Same
# BackgroundJob shape as MOVERS_JOB/WEEKDAY_JOB/STATION_SCAN_JOB above --
# neither of these two has a "result" worth exposing (the warm itself is
# the whole point), so their routes only ever use status_only().
OPPORTUNITIES_WARM_JOB = BackgroundJob()


TRENDS_WARM_JOB = BackgroundJob()


# Trends page's "Top Movers" panel -- see market_volatility.py. A scan
# walks a curated ~100-200 item candidate list across all 5 hubs (each a
# market_history fetch, most of which are cache hits after the first run),
# so it's slow enough to need the same background-thread-plus-poll
# treatment as the other scans in this file, not something to run inline
# on every page view. MOVERS_JOB.snapshot() returns the last completed
# scan (alongside its status) so the panel has something to show
# immediately on later page loads without forcing a rescan. (the maintainer,
# 2026-09-05 -- MOVERS_JOB is a BackgroundJob, see background_job.py; this
# used to be its own hand-rolled lock+status+results trio.)
MOVERS_JOB = BackgroundJob()


# Trends page's "Best Days" tab -- see trade_timing.py. The maintainer, 2026-09-04:
# "Is there a way to track items I am commonly buying and selling to see
# the best time of the week to buy and sell?", then: "using a combination
# of my trades and market history will be the best route... This can live
# as a new tab in the trends/opportunities. Default to most frequently
# traded." A scan pulls market_history for up to `limit` items (each a
# cache hit most of the time, but a cold cache is a real ESI fetch per
# item -- same concern as the Top Movers scan above), so this gets the
# same background-thread-plus-poll treatment rather than running inline on
# every page view. WEEKDAY_JOB.snapshot() returns the last completed scan
# (including the hub/limit/market_days it was run with, since unlike Top
# Movers this result IS hub-specific) so the panel has something to show
# on later page loads without forcing a rescan every time. (the maintainer,
# 2026-09-05 -- WEEKDAY_JOB is a BackgroundJob, see background_job.py;
# this used to be its own hand-rolled lock+status+results trio, same shape
# as MOVERS_JOB above.)
WEEKDAY_DEFAULT_LIMIT = 10
WEEKDAY_DEFAULT_MARKET_DAYS = 180
WEEKDAY_MARKET_DAYS_CHOICES = (90, 180, 365)

WEEKDAY_JOB = BackgroundJob()


# Automatic first-run SDE import (the maintainer, 2026-08-31 -- PACKAGING_PLAN.md item
# 4). sde_import.py used to be a script the maintainer knew to run by hand once;
# someone installing this fresh has no way to know that, and without it the
# whole Production page silently renders empty -- a SQL JOIN against an
# empty sde_blueprint_materials just returns zero rows, no error, nothing
# telling you why. This runs the ~4,500-request import in a background
# thread automatically, the first time the app starts against a database
# that's never had it run. SDE_IMPORT_STATUS is polled by GET
# /sde_import/status and checked directly by the /production route (see
# _sde_data_present below), so it can show a progress banner instead of a
# confusingly empty page while this is in flight.
SDE_IMPORT_LOCK = threading.Lock()
SDE_IMPORT_STATUS = {"status": "idle", "done": 0, "total": 0, "percent": 0, "message": "", "updated_at": None}


# Same TTL-cache-with-countdown-badge shape used for the market hub caches
# (arbitrage_calculator.get_or_build_hub_caches, station_trading's
# equivalent) -- applied here to your own wallet/transaction data so the
# Overview page refreshes itself instead of requiring a manual click, while
# still telling you how stale what's on screen is. 5 minutes matches the
# TTL used everywhere else in the app; ESI's own server-side cache on the
# wallet endpoints is in a similar ballpark, so refreshing much more often
# than that wouldn't get you newer data anyway even if you asked for it.
#
# Unlike the market-hub caches, this data is character-scoped (your own
# wallet), not the shared-rate-limited /markets/ endpoint -- there's no
# 429 risk analogous to what hit My Orders/Overview earlier, so this is
# safe to trigger directly from report() on every stale page view without
# needing a separate "peek vs. build" split.
_CHARACTER_DATA_CACHE_TTL_SECONDS = 300
_CHARACTER_DATA_FAILURE_BACKOFF_SECONDS = 30
_CHARACTER_DATA_CACHE = {"has_run": False, "expires_at": 0.0}
# Now that this can be triggered from TWO places running concurrently --
# a page view (the Flask request thread) and character_data_watcher's
# background timer thread below -- without a lock they could both decide
# "stale, refresh now" at the same moment and fire off two overlapping
# ESI refresh cycles. Same SCAN_LOCK/STATION_SCAN_LOCK pattern already
# used elsewhere in this file for the same reason.
_CHARACTER_DATA_LOCK = threading.Lock()

# The maintainer, 2026-08-27: "a check box to disable auto esi refresh... on by
# default, with the option to turn it off." Persisted via db.app_settings
# (survives app restarts, unlike an in-memory flag) rather than a new
# dedicated table, since this is the only setting like it so far -- see
# Schema.sql's app_settings comment. Stored as "1"/"0" text; get_setting's
# default ("1") is what makes a BRAND NEW database (or one that's never
# had this key written) come up with auto-refresh ON, matching "on by
# default" -- there's deliberately no separate "has this ever been set"
# check, since an unset key and an explicitly-enabled key should behave
# identically.
AUTO_REFRESH_SETTING_KEY = "auto_refresh_enabled"


# Same generic app_settings mechanism as auto-refresh above, for the
# Production page's "Exclude Abyssal blueprint copies" checkbox (the maintainer,
# 2026-08-28). Default ("0"/off) keeps a brand-new database's behavior
# identical to before this setting existed -- unlike auto-refresh, there's
# no reason to default this ON, since it only ever narrows what's shown
# and the maintainer asked for it as an "if I want" opt-in, not an opt-out.
ABYSSAL_EXCLUDE_SETTING_KEY = "exclude_abyssal_blueprints"


# Corp-hangar inclusion (the maintainer, 2026-10-02). Re-exported from db rather
# than defined here, unlike the three setting keys above -- report.py and
# industry_calculator/ both have to read this one and both sit below
# app.py in the import graph. db.py's own comment on it has the full
# reasoning, the default, and what it gates.
CORP_ASSETS_SETTING_KEY = db.CORP_ASSETS_SETTING_KEY


# App-wide "which character" selector (the maintainer, 2026-09-03: "make the entire
# app just work off of that... have an option to switch character at the
# main page, and the rest of the app adjusts to that one character").
# Supersedes the two page-local settings this started as -- Arbitrage's
# "Skills from" dropdown (2026-08-31) and Production's page-wide selector
# (2026-09-02) -- both now read/write this SAME key instead of their own,
# so picking a character on any one of them changes it everywhere else
# too. The widget itself still lives on each page that uses it (Overview,
# Arbitrage, Production -- there's no shared base template these all
# extend, so there's no single place to put one copy of the control), but
# they all point at this one setting and this one POST route.
#
# Deliberately NOT wired into Overview's or My Orders' own numbers, and
# not because it's unfinished -- report.py/undercut_check.py's tables
# (transactions/journal_entries/lots/flips/character_orders) don't even
# carry a character_id at all, since get_or_refresh_character_data only
# ever syncs wallet/orders/transactions for the primary character in the
# first place (skills/blueprints/industry-jobs/assets are what spans
# every active character). That's the same "trading stays on one
# character, keep the ledger pooled" design MULTI_CHARACTER_PLAN.md's
# Phase 4 already concluded on 2026-08-29 -- the maintainer's stated trading model
# moves stock between characters as a normal step (one character per
# hub), so partitioning the ledger per character would misrepresent that
# as a loss. Confirmed again, 2026-09-03, after a first draft of this
# comment wrongly suggested "at least for now": this isn't a gap waiting
# to be filled, it's the intended design. This setting only drives
# Arbitrage's skill-adjusted Ship dropdown and the whole Production page;
# Overview/My Orders show the selector (so it's changeable from "the main
# page" as asked) but never filter anything by it.
#
# Also deliberately NOT wired into the "open in game" remote-command
# buttons (market window, autopilot/waypoint) -- see _get_primary_token's
# docstring below. The maintainer's explicit call, 2026-09-03: those stay pinned to
# the primary character regardless of this selector, since they only make
# sense for whoever's actually logged into the EVE client right now.
SELECTED_CHARACTER_SETTING_KEY = "selected_character_id"


PRODUCTION_ACTIVITIES = {
    "manufacturing": industry_calculator.MANUFACTURING_ACTIVITY_ID,
    "me": industry_calculator.MATERIAL_EFFICIENCY_ACTIVITY_ID,
    "te": industry_calculator.TIME_EFFICIENCY_ACTIVITY_ID,
    "invention": industry_calculator.INVENTION_ACTIVITY_ID,
}
# The maintainer, 2026-09-27: "I am more interested in what my net margin is over just
# what the margin is. I will need to pay the fees regardless" -- and then
# "the filters can also just be for net as well". So these are NET only: the
# gross margin_pct/margin fields still exist on every row and are still shown
# (as the muted second line under each figure), they're just not something
# you can rank by any more. One ordering, one meaning.
#
# The routes sort with `key=lambda o: o[sort_field]` and fall back to
# net_margin_pct for anything not named here, so an old bookmarked URL
# carrying ?opp_sort=margin_pct quietly lands on the net ordering rather
# than erroring.
#
# profit_per_day (2026-12-23) is the third: the margin on one, times how many
# of what sells in a day are usually his. See standing_orders.earning_rate.
OPPORTUNITIES_SORT_FIELDS = ("net_margin_pct", "net_margin", "profit_per_day")
# "all" since 2026-12-23. Ten was for a page where the table pushed everything
# after it down; it scrolls in its own box now, and ten rows left most of that
# empty.
OPPORTUNITIES_DEFAULT_LIMIT = "all"


# Re-imports every function that used to live directly in this file, now
# split out into app_routes/ by feature area (see PACKAGING_PLAN.md, item 5
# -- same 2026-09 structural-split effort as industry_calculator.py's own
# package split). Purely mechanical: these `from app_routes.X import ...`
# lines make each function an attribute of THIS module again, exactly like
# before the split, which is what makes three things keep working
# unchanged: (1) every regression test that does
# `flaskapp.<name> = fake_fn` (get_token, run_matching,
# get_or_refresh_character_data, the ESI fetch_*/store_* functions, etc.)
# still patches the one real, shared copy of that name; (2) every
# app_routes/*.py file's own `_app.<name>` references (its
# "import app as _app" pattern -- see any of those files' own docstrings)
# resolve to that same shared copy, patched or not; and (3) the bare calls
# to start_character_data_watcher()/
# start_sde_import_if_needed() just below and in the __main__ block still
# just work as ordinary names in this file's own namespace.
#
# Placed here -- AFTER every other module-level constant/state assignment
# above, not right after `app = Flask(__name__)` -- because several
# app_routes/*.py functions use one of those constants (e.g.
# DEFAULT_MIN_ORDER_COUNT, DEFAULT_MIN_ISK_DEPTH) as a DEFAULT ARGUMENT
# VALUE, which Python evaluates immediately at function-definition time
# (i.e. the moment this import executes), not lazily when the function is
# later called. Importing any app_routes file before its needed constants
# exist yet would raise "partially initialized module 'app' has no
# attribute ..." -- caught by the regression suite (test_watcher_guard.py
# and test_weekday_scan_flow.py both failed this exact way during
# development). Placing this block after ALL of this file's own state is
# defined sidesteps the whole class of ordering bugs without having to
# reason about which specific constant each function's defaults happen to
# use.
from app_routes.scans import (
    update_scan_progress, start_background_scan, start_station_scan,
    start_opportunities_cache_warm, start_trends_item_cache_warm, start_movers_scan,
    start_weekday_scan,
)
from app_routes.sde_import_routes import (
    _sde_data_present, start_sde_import_if_needed, start_ore_import_if_needed,
    start_times_import_if_needed,
    sde_import_status, sde_import_retry, sde_import_update,
)
from app_routes.report_and_holdings import report, holdings_tag, holdings_untag
from app_routes.character_data import (
    _refresh_trading_data, _refresh_industry_data, is_auto_refresh_enabled,
    set_auto_refresh_enabled, is_abyssal_excluded, set_abyssal_excluded,
    get_selected_character_id, set_selected_character_id, _selected_character_context,
    settings_character, get_or_refresh_character_data, refresh_in_background,
    get_character_data_status,
    character_data_watcher, start_character_data_watcher, refresh,
    settings_auto_refresh, settings_exclude_abyssal_blueprints,
    _refresh_corporation_data, _refresh_character_corporation, CORP_ENDPOINTS,
    corp_verdict_line,
    is_corp_assets_enabled, set_corp_assets_enabled,
    settings_include_corp_assets,
)
from app_routes.settings_and_orders import (
    _parse_settings_float, _clean_settings_number, settings, settings_save, orders,
    _get_primary_token, _esi_remote_ui_error, open_in_game_market,
    open_in_game_waypoint, open_in_game_route,
)
from app_routes.characters_routes import (
    _render_characters_page, characters, characters_add, characters_set_primary,
    characters_set_active, characters_remove,
)
from app_routes.arbitrage_routes import (
    arbitrage_hub_prices, arbitrage, cargo_profiles_add, cargo_profiles_delete,
    arbitrage_status, arbitrage_scan,
)
from app_routes.station_trading_routes import (
    station_trading_page, station_trading_scan, station_trading_status,
)
from app_routes.production_routes import (
    _get_job_slots_for_active_characters, _production_character_context,
    _render_production_opportunities, _render_production_potential_inventions,
    _render_production_buildable, production, production_opportunities_warm_cache,
    production_opportunities_warm_status, production_shopping_list,
    production_potential_inventions_shopping_list,
)
from app_routes.trends_routes import (
    trends, trends_search, trends_warm_cache, trends_warm_status, trends_movers_scan,
    trends_movers_status, trends_weekday_scan, trends_weekday_status,
)
from app_routes.build_plan_routes import (
    build_plan_page, build_plan_add, build_plan_update, build_plan_cover_days, build_plan_archive_finished,
)
from app_routes.jobs_routes import jobs_page, jobs_results_page, settings_tell_when_jobs_finish


# The watcher start is placed here, rather than back at its original
# interleaved position among the state above -- see the big
# comment on the import block just above for why the app_routes import
# itself has to happen after all of this file's own state is defined.
# Moving this call down to sit right after that import (instead of
# leaving it wherever it originally fell relative to
# unrelated later constants like SELECTED_CHARACTER_SETTING_KEY/
# PRODUCTION_ACTIVITIES/etc.) is a no-op behaviorally: starting a
# background thread doesn't read or depend on anything defined after it,
# and nothing between the old and new positions ever depended on the
# watcher having already started. _START_BACKGROUND_WATCHERS itself is
# unchanged (still decided once, up above, before any of this).
if _START_BACKGROUND_WATCHERS:
    start_character_data_watcher()
    my_jobs.start_watching()

if _START_BACKGROUND_WATCHERS:
    # Same guard as the watcher above: one process does this, and a
    # reloader parent that is about to be replaced does not. Shows the
    # cached answer immediately and only makes a request if a day has
    # passed -- see update_check.start_background_check.
    update_check.start_background_check()


def _reusing_connections(wsgi_app):
    """One request, a few database connections: see db.reuse_connections."""
    def answer(environ, start_response):
        with db.reuse_connections():
            return wsgi_app(environ, start_response)
    return answer


app.wsgi_app = _reusing_connections(app.wsgi_app)


@app.before_request
def _refuse_impossible_numbers():
    """
    Turn away a form carrying "inf", "nan" or a number too long for the
    database to hold. Python reads the first two as perfectly good floats,
    so they pass every route's own "is it a number" check, and one of them
    saved as a setting broke the Build Plan page every time it was opened
    afterwards. Once, here, rather than in each of forty places. The
    Settings page has its own check, which also says which box it was.
    """
    if request.path == "/settings":
        return None
    for value in request.form.values():
        try:
            number = float(value)
        except ValueError:
            continue
        if not abs(number) < 2 ** 63:       # also false for nan
            return f"{value[:40]!r} isn't a number this can use. Go back and change it.", 400
    return None


@app.errorhandler(500)
def _something_went_wrong(_error):
    """In place of Flask's bare "Internal Server Error". The log has the details."""
    try:
        return render_template("error.html", log_path=app_log.log_path()), 500
    except Exception:
        # Whatever broke the page is in something every page needs.
        return f"Something went wrong. The details are in {app_log.log_path()}", 500


@app.route("/favicon.ico")
def favicon():
    return send_from_directory(os.path.dirname(os.path.abspath(__file__)),
                               "eve_trader.ico", max_age=86400)


@app.template_filter("price")
def _format_price(value):
    """
    An ISK price, with cents only where they mean something.

    EVE keeps four significant figures in a price, so nothing at or above
    1,000 has any cents to show and ".00" down a column of millions is
    noise. A worked-out figure (a breakeven) can have them; at that size
    they are rounding.
    """
    return f"{value:,.0f}" if abs(value) >= 1000 else f"{value:,.2f}"


@app.template_filter("days")
def _format_days(value, form="number"):
    """
    An estimate of days, for a person to read.

    Past a year it only says so. These come from a share of what trades
    (market_share.py), and "142105d" claims an accuracy the estimate does
    not have; no EVE order stays up longer than 90 days anyway. Sort by the
    number itself, not by this.
    """
    under, over = {"number": ("under 1", "over 365"),
                   "short": ("<1d", ">1y"),
                   "words": ("under a day", "over a year"),
                   "about": ("under a day", "over a year")}[form]
    if value < 1:
        return under
    if value > 365:
        return over
    whole = f"{value:.0f}"
    return {"number": whole, "short": f"{whole}d", "about": f"~{whole}d",
            "words": f"{whole} day{'' if whole == '1' else 's'}"}[form]


@app.template_filter("how_long")
def _format_how_long(seconds):
    """
    How long a job takes: "45 min", "4 h 10 min", "1 day 9 h". Two parts at
    most, since nobody plans a three-day job by the minute.
    """
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{max(minutes, 1)} min"
    if minutes < 24 * 60:
        return f"{minutes // 60} h" + (f" {minutes % 60} min" if minutes % 60 else "")
    days, hours = divmod(round(minutes / 60), 24)
    return f"{days} day{'s' if days != 1 else ''}" + (f" {hours} h" if hours else "")


@app.template_filter("short_station")
def _short_station(name):
    """ "Dodixie IX - Moon 20 - Federation Navy Assembly Plant" -> "Dodixie" """
    return undercut_check.short_station_name(name)


@app.context_processor
def _inject_app_version():
    """
    Make the version and the update banner available to EVERY template.

    A context processor rather than a variable threaded through each
    render: there are dozens of render_template calls across the route
    files, and the banner belongs in base.html, which all of them extend.
    Adding an argument to every one of them would mean the banner silently
    missing from whichever route someone forgot -- and the pages most
    worth warning on are the ones nobody thinks about.

    update_state is read, never computed, here: the check runs in a
    background thread and a page render must never wait on the network.

    The nav_* values are for the side menu, which is on every page too
    (2026-12-22). Same rule for them: local reads only. The undercut
    count in particular is whatever the last My Orders or Overview view
    worked out, never a fresh check -- that is one ESI call per order.
    """
    nav_characters, nav_selected, _name = _selected_character_context()
    return {
        "nav_characters": nav_characters,
        "nav_selected_character_id": nav_selected,
        "nav_status": get_character_data_status(),
        "nav_undercut": undercut_check.last_undercut_count(),
        "nav_finished_jobs": my_jobs.how_many_finished(),
        "in_app_window": app_window.is_open(),
        "app_version": app_identity.APP_VERSION,
        "update_state": update_check.state(),
        "update_download_url": update_check.RELEASES_PAGE_URL,
    }


if __name__ == "__main__":
    # Before anything below makes a request.
    http_pool.install()

    # Reuses _START_BACKGROUND_WATCHERS (see its own big comment above) --
    # inside this `__name__ == "__main__"` block its `__name__ != "__main__"`
    # disjunct is always False, so what's left is exactly the "am I the one
    # process that's actually going to serve requests, not a reloader
    # parent that's about to be replaced" check this needs too. Starting
    # the SDE import in a would-be-replaced reloader parent (relevant again
    # only if _DEBUG_MODE is ever flipped back to True for local
    # troubleshooting) would waste the first chunk of the ~4,500-request
    # budget on a process that's about to stop existing.
    # BEFORE ANYTHING EXPENSIVE, and before any watcher starts: if this
    # app is already running, show that window and stop. See
    # find_running_instance for the six-instance day that earned this.
    if _START_BACKGROUND_WATCHERS:
        _running = app_lifecycle.wait_for_turn(find_other_copy)
        while _running:
            if hand_over_to(_running):
                sys.exit(0)
            time.sleep(0.5)             # it is closing; this one takes over
            _running = app_lifecycle.wait_for_turn(find_other_copy)
        start_sde_import_if_needed()
        start_ore_import_if_needed()
        start_times_import_if_needed()
    app_port = _select_app_port()
    app_url = f"http://{DEFAULT_APP_HOST}:{app_port}"
    print(f"EVE Trader listening at {app_url}", flush=True)
    # The address is printed FIRST and unconditionally, because it is the
    # fallback for every way opening a window or a browser can fail.

    def _serve(**how):
        app.run(host=DEFAULT_APP_HOST, port=app_port, debug=_DEBUG_MODE, **how)

    def _use_browser():
        # daemon=True so a waiting poll can never keep the process alive
        # after the server stops -- the same rule every other thread in
        # this app follows. (Closing the tab ends the process through
        # watch_for_close; see app_lifecycle.)
        threading.Thread(
            target=open_browser_when_ready,
            args=(app_url, DEFAULT_APP_HOST, app_port),
            daemon=True,
        ).start()
        threading.Thread(
            target=app_lifecycle.watch_for_close,
            args=(_CHARACTER_DATA_LOCK,),
            daemon=True,
        ).start()

    # A reloader (only if _DEBUG_MODE is flipped back on) restarts the
    # process at will, which a window would not survive.
    _browser_because = ("it is being debugged" if _DEBUG_MODE
                        else f"{NO_BROWSER_ENV} is set" if os.getenv(NO_BROWSER_ENV)
                        else app_window.why_not())
    if _browser_because:
        print(f"Using the browser: {_browser_because}.", flush=True)
        if _START_BACKGROUND_WATCHERS:
            _use_browser()
        _serve()
    else:
        # The window has to have the main thread, so the server gets one of
        # its own.
        _server = threading.Thread(target=_serve, kwargs={"use_reloader": False},
                                   daemon=True, name="server")
        _server.start()
        if not _wait_until_listening(DEFAULT_APP_HOST, app_port):
            raise RuntimeError(f"EVE Trader couldn't start listening at {app_url}. "
                               f"The log has the details: {app_log.log_path()}")
        if app_window.run(app_url, _CHARACTER_DATA_LOCK):
            print("EVE Trader is closing: its window was closed.", flush=True)
            # Not sys.exit: see app_lifecycle.watch_for_close.
            os._exit(0)
        _use_browser()
        _server.join()
