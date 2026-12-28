import sys
import types

import test_support
test_support.install_stubs()

import arbitrage_calculator as ac

# Every hub present but empty: we're only testing the cache KEY/reuse
# behavior, not route content.
EMPTY_HUB_CACHES = {hub: {} for hub in ac.TRADE_HUBS}
ac.get_or_build_hub_caches = lambda hubs: EMPTY_HUB_CACHES

# Controllable fee rates. BOTH are stubbed, because the scan resolves two
# of them now: sales tax always, and the broker rate whenever the exit is a
# sell order (2026-10-05 -- an order you leave on the book pays one, an
# immediate fill doesn't; see calculate_arbitrage_from_cache). Neither call
# may reach the database here: this test deliberately runs with no schema
# at all, since it is about the cache KEY and nothing else.
_fee_rate_holder = {"value": 0.05}
_broker_rate_holder = {"value": 0.02}
ac.get_effective_fee_rate = lambda: _fee_rate_holder["value"]
ac.get_effective_fee_components = lambda location_id=None: (_fee_rate_holder["value"], _broker_rate_holder["value"], "stub")

# Count real scan work (scan_direction) -- a cache HIT returns before ever
# calling this; a cache MISS calls it (twice: outbound + inbound).
scan_direction_calls = []
_real_scan_direction = ac.scan_direction
def counting_scan_direction(*a, **k):
    scan_direction_calls.append(1)
    return []
ac.scan_direction = counting_scan_direction

ac._ROUTE_RESULTS_CACHE.clear()

# --- Call 1: fee_rate=0.05 -- must be a cache MISS (first time), so
# scan_direction runs (2 calls: outbound + inbound).
_fee_rate_holder["value"] = 0.05
ac.scan_hub_against_all("Jita", cargo_m3=5000)
assert len(scan_direction_calls) > 0, f"expected scan_direction to run on first call, got {len(scan_direction_calls)}"
first_call_count = len(scan_direction_calls)
print(f"OK: first call (fee_rate=0.05) is a cache MISS ({first_call_count} scan_direction calls -- all other hubs x 2 directions)")

# --- Call 2: SAME fee_rate=0.05 -- must be a cache HIT, so scan_direction
# is NOT called again.
scan_direction_calls.clear()
ac.scan_hub_against_all("Jita", cargo_m3=5000)
assert len(scan_direction_calls) == 0, f"expected a cache HIT (0 scan_direction calls) for unchanged fee_rate, got {len(scan_direction_calls)}"
print("OK: second call with the SAME fee_rate is a cache HIT (reused, 0 scan_direction calls)")

# --- Call 3: DIFFERENT fee_rate=0.08 (e.g. skills changed) -- this is the
# actual bug: before the fix, fee_rate wasn't part of route_cache_key, so
# this would have been a false cache HIT reusing stale, wrong-fee-rate
# results. After the fix it must be a cache MISS.
scan_direction_calls.clear()
_fee_rate_holder["value"] = 0.08
ac.scan_hub_against_all("Jita", cargo_m3=5000)
assert len(scan_direction_calls) == first_call_count, f"expected a cache MISS ({first_call_count} scan_direction calls) for a CHANGED fee_rate, got {len(scan_direction_calls)}"
print("OK: third call with a CHANGED fee_rate is correctly a cache MISS (not stale-reused)")

# --- Call 4: back to fee_rate=0.05 -- should hit the ORIGINAL cache entry
# again (both fee-rate-specific entries coexist under the same generation).
scan_direction_calls.clear()
_fee_rate_holder["value"] = 0.05
ac.scan_hub_against_all("Jita", cargo_m3=5000)
assert len(scan_direction_calls) == 0, f"expected the original fee_rate=0.05 entry to still be cached, got {len(scan_direction_calls)} calls"
print("OK: reverting fee_rate back to 0.05 hits that entry's still-cached result")

# --- Call 5: fee_rate unchanged, BROKER rate changed. Same bug, same
# shape: the broker rate moves with trained skills independently of the
# hub-cache generation, so leaving it out of the key would serve a route
# priced at the old rate. It only affects a sell-order exit, which is the
# default, so this must be a MISS.
scan_direction_calls.clear()
_broker_rate_holder["value"] = 0.04
ac.scan_hub_against_all("Jita", cargo_m3=5000)
assert len(scan_direction_calls) == first_call_count, (
    f"expected a cache MISS ({first_call_count} scan_direction calls) for a CHANGED broker rate, got "
    f"{len(scan_direction_calls)}. The broker fee is charged on every sell-order exit, so a stale entry "
    f"priced at the old rate misstates net profit on every route it returns."
)
print("OK: a changed BROKER rate is also a cache MISS")

# --- Call 6: the instant exit never pays a broker fee, so it must not be
# dragged into a rescan by one changing. Prime it, then move the broker
# rate and confirm the entry still stands.
scan_direction_calls.clear()
ac.scan_hub_against_all("Jita", cargo_m3=5000, exit_mode=ac.EXIT_INSTANT)
primed = len(scan_direction_calls)
assert primed == first_call_count, primed
scan_direction_calls.clear()
_broker_rate_holder["value"] = 0.09
ac.scan_hub_against_all("Jita", cargo_m3=5000, exit_mode=ac.EXIT_INSTANT)
assert len(scan_direction_calls) == 0, (
    f"an instant-exit scan was re-run because the BROKER rate moved ({len(scan_direction_calls)} calls). "
    f"That exit fills existing orders on both ends and never pays a broker fee, so its results can't "
    f"depend on that rate -- throwing the entry away is pure wasted work."
)
print("OK: an instant-exit scan ignores the broker rate entirely")

# --- The broker fee is the one of the hub you SELL at (2026-12-23): EVE
# takes 1.15% from the maintainer at Dodixie and 1.5% where he has no standings.
import market_universe as mu
rates = {station: 0.01 + n / 1000 for n, station in enumerate(mu.HUB_STATIONS.values())}
ac.get_effective_fee_components = lambda location_id=None: (0.05, rates[location_id], "stub")
used, capped = [], []
ac.scan_direction = lambda origin, destination, *a, broker_fee_rate=None, **k: used.append(broker_fee_rate) or []
ac.cap_to_daily_volume = lambda results, *a, broker_fee_rate=None, **k: capped.append(broker_fee_rate) or []
ac.scan_hub_against_all("Dodixie", cargo_m3=5000)
home = rates[mu.HUB_STATIONS["Dodixie"]]
others = [rates[station] for hub, station in mu.HUB_STATIONS.items() if hub != "Dodixie"]
assert sorted(used[0::2]) == sorted(others) and set(used[1::2]) == {home}, (used, "out sells there, back sells here")
assert capped == used, "and again when a route is cut down to what sells"
print("OK: each way of each route pays the broker fee of the hub it sells at")

ac.scan_direction = _real_scan_direction
print("ALL CASES PASSED")
