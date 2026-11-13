"""
What the background alert watcher is allowed to fetch, and how often the
same volume lookup is paid for (the maintainer, 2026-10-05 -- found while explaining
how auto-refresh works, not reported as a bug).

WHAT WENT WRONG. The absorption cap shipped earlier that day needs daily
traded volume per item, and defaults to on. app_routes.alerts._check_alerts
sweeps EVERY hub pair on a five-minute timer with the scanner's defaults,
so it inherited that cap -- and market_history.get_history syncs from ESI
on a cold or stale entry. A background sweep across 5 origins x 4 targets
x 2 directions, re-sized up to 450 rows deep, therefore stood to fire
thousands of unattended ESI requests every five minutes.

Measured on the maintainer's own database before the fix: 0.93ms per lookup against
a warm local cache (~17s of SQLite across one sweep, which is merely
wasteful), and a full ESI round-trip per lookup against a cold one, which
is not.

Two fixes, both tested here:
  - the watcher reads only what's already stored and never fetches, the
    same peek-vs-build split station_trading.peek_full_hub_caches exists
    for; items with no stored history are left uncapped rather than
    dropped, since "not fetched yet" is not evidence about an item;
  - the lookup is memoized per order-book generation, so one item asked
    about from a dozen hub pairs is read once, and the memo can never
    outlive the prices it was gathered beside.
"""
import tempfile

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import market_history
import arbitrage_calculator as ac

REGION = 10000032
FETCHED, PEEKED = [], []

STORED = {34: 50.0}        # the only item anything has ever pulled history for


def fake_get_history(region_id, type_id, days=30):
    FETCHED.append(type_id)
    return [{"volume": STORED.get(type_id, 7.0)}] * days


def fake_peek_history(region_id, type_id, days=30):
    PEEKED.append(type_id)
    if type_id not in STORED:
        return None            # never fetched -- distinct from "trades nothing"
    return [{"volume": STORED[type_id]}] * days


market_history.get_history = fake_get_history
market_history.peek_history = fake_peek_history
ac.market_history = market_history

print("=" * 72)
print("The same item, asked about many times, is read once")
print("=" * 72)

ac._HUB_CACHE_GENERATION = 1
ac._DAILY_VOLUME_MEMO = {}
ac._DAILY_VOLUME_MEMO_GENERATION = None

for _ in range(40):
    assert ac.daily_volume_at(REGION, 34) == (50.0, True)
assert len(FETCHED) == 1, (
    f"40 lookups for one item cost {len(FETCHED)} reads. A scan asks about the same item once per hub "
    f"pair and direction, and the alert watcher asks again from every origin hub -- without a memo that "
    f"is dozens of two-connection, year-of-rows reads for one answer."
)
print(f"   40 lookups -> {len(FETCHED)} read")

print("=" * 72)
print("...but never across a price refresh")
print("=" * 72)

ac._HUB_CACHE_GENERATION = 2       # order books refetched
assert ac.daily_volume_at(REGION, 34) == (50.0, True)
assert len(FETCHED) == 2, (
    "the memo survived an order-book refresh. Volume has to be re-read alongside the prices it's "
    "judged with, or a cap can be computed from one day's data against another day's book."
)
print(f"   after the generation bumped -> {len(FETCHED)} reads total")

print("=" * 72)
print("A background sweep reads, and never fetches")
print("=" * 72)

FETCHED.clear(); PEEKED.clear()
ac._DAILY_VOLUME_MEMO = {}
ac._DAILY_VOLUME_MEMO_GENERATION = None

assert ac.daily_volume_at(REGION, 34, allow_fetch=False) == (50.0, True)
assert ac.daily_volume_at(REGION, 99, allow_fetch=False) == (None, False), (
    "an item with no stored history came back as a known answer. Cache-only means 'we haven't looked', "
    "which has to stay distinct from 'we looked and it trades nothing' -- the second drops a route."
)
assert FETCHED == [], (
    f"the cache-only path still fetched {FETCHED}. That is the whole point: this runs on a timer with "
    f"nobody watching, and a cold cache would make every sweep thousands of ESI requests."
)
assert PEEKED == [34, 99], PEEKED
print(f"   cache-only: {len(PEEKED)} local reads, {len(FETCHED)} fetches")

print("=" * 72)
print("An un-fetched item is left alone, not dropped")
print("=" * 72)

rows = [{"type_id": 99, "max_units": 500, "volume_per_unit": 1.0, "net_profit": 1000.0,
         "total_m3": 500.0, "profit_per_m3": 2.0}]
kept = ac.cap_to_daily_volume(
    list(rows), {99: {"sell": [], "buy": []}}, {99: {"sell": [], "buy": []}},
    cargo_m3=500, fee_rate=0.05, days_of_volume=7, sell_region_id=REGION,
    resize_limit=50, allow_fetch=False)
assert len(kept) == 1 and kept[0]["max_units"] == 500 and kept[0]["days_to_sell"] is None, (
    f"a route was dropped because its history hadn't been fetched yet: {kept}. The background sweep "
    f"can't fetch, so treating 'not fetched' as 'doesn't sell' would silently empty the alert feed."
)
print("   uncapped, days unknown, still present")

print("=" * 72)
print("The watcher actually asks for the cache-only mode")
print("=" * 72)

import station_trading as st
st.peek_full_hub_caches = lambda: {}
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0}
import app as flaskapp
from app_routes import alerts

seen = {}


def fake_scan(origin_hub, cargo_m3, **kwargs):
    seen[origin_hub] = kwargs
    return {}


alerts.scan_hub_against_all = fake_scan
alerts._check_alerts()
assert seen, "the alert sweep never scanned anything"
for origin_hub, kwargs in seen.items():
    assert kwargs.get("allow_history_fetch") is False, (
        f"the alert watcher scanned {origin_hub} with allow_history_fetch={kwargs.get('allow_history_fetch')}. "
        f"Left to fetch, this five-minute sweep pulls market history for every candidate on every hub pair."
    )
print(f"   all {len(seen)} origin hubs swept with allow_history_fetch=False")

print("=" * 72)
print("A cache-only result is never served to a scan that can fetch")
print("=" * 72)

key_fetching = None
key_peeking = None
real_cache = dict(ac._ROUTE_RESULTS_CACHE)
ac._ROUTE_RESULTS_CACHE.clear()
EMPTY = {hub: {} for hub in ac.TRADE_HUBS}
ac.get_or_build_hub_caches = lambda: EMPTY
ac.get_effective_fee_rate = lambda: 0.05
ac.get_effective_fee_components = lambda: (0.05, 0.02, "stub")
scan_calls = []
ac.scan_direction = lambda *a, **k: scan_calls.append(1) or []

ac.scan_hub_against_all("Jita", cargo_m3=5000, allow_history_fetch=False)
first = len(scan_calls)
assert first > 0
scan_calls.clear()
ac.scan_hub_against_all("Jita", cargo_m3=5000, allow_history_fetch=True)
assert len(scan_calls) == first, (
    f"a scan allowed to fetch reused the result of one that wasn't ({len(scan_calls)} vs {first} "
    f"scan_direction calls). The cache-only sweep leaves rows uncapped for want of history, which is a "
    f"different answer from the one the maintainer gets when he runs the scan himself."
)
print("   the two modes keep separate cache entries")

print()
print("ALL CASES PASSED")
