import sys
import types
import threading
import time

import test_support
test_support.install_stubs()

import arbitrage_calculator as ac
import station_trading as st

# --- arbitrage_calculator.get_or_build_hub_caches ---
build_calls = {"count": 0}
def slow_build_all_hub_caches(allowed_type_ids=None):
    build_calls["count"] += 1
    time.sleep(0.2)  # simulate a real multi-hub ESI fetch taking a while
    return {hub: {} for hub in ac.TRADE_HUBS}

ac.market_universe.build_allowed_type_ids = lambda: set()
ac.market_universe.ensure_item_volumes_cached = lambda allowed: None
ac.market_universe.build_all_hub_caches = slow_build_all_hub_caches
ac._HUB_CACHE["data"] = None
ac._HUB_CACHE["expires_at"] = 0.0

results = []
def worker():
    results.append(ac.get_or_build_hub_caches())

threads = [threading.Thread(target=worker) for _ in range(10)]
for t in threads:
    t.start()
for t in threads:
    t.join()

assert build_calls["count"] == 1, f"expected exactly 1 real rebuild across 10 concurrent racing callers, got {build_calls['count']}"
assert len(results) == 10 and all(r is results[0] for r in results), "expected all callers to get the SAME cached object back"
print(f"OK (arbitrage_calculator): {len(threads)} concurrent cold-cache callers triggered exactly 1 real rebuild (not {len(threads)})")

# --- station_trading.get_or_build_full_hub_caches ---
station_build_calls = {"count": 0}
def slow_build_all_hub_caches_station(allowed_type_ids=None):
    station_build_calls["count"] += 1
    time.sleep(0.2)
    return {"Jita": {}}

st.market_universe.build_all_hub_caches = slow_build_all_hub_caches_station
st._STATION_HUB_CACHE["data"] = None
st._STATION_HUB_CACHE["expires_at"] = 0.0

station_results = []
def station_worker():
    station_results.append(st.get_or_build_full_hub_caches())

station_threads = [threading.Thread(target=station_worker) for _ in range(10)]
for t in station_threads:
    t.start()
for t in station_threads:
    t.join()

assert station_build_calls["count"] == 1, f"expected exactly 1 real rebuild across 10 concurrent racing callers, got {station_build_calls['count']}"
assert len(station_results) == 10 and all(r is station_results[0] for r in station_results)
print(f"OK (station_trading): {len(station_threads)} concurrent cold-cache callers triggered exactly 1 real rebuild (not {len(station_threads)})")

# --- Sanity: a WARM cache still returns immediately without touching the
# lock's rebuild path at all (no regression to the fast path). ---
build_calls["count"] = 0
warm_result = ac.get_or_build_hub_caches()
assert build_calls["count"] == 0, "warm cache hit should not trigger any rebuild"
print("OK: a warm cache is still served without any rebuild (fast path unaffected)")

print("ALL CASES PASSED")
