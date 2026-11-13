"""
the maintainer, 2026-09-16/17 -- PACKAGING_PLAN.md item 8's tail. etag_cache.json had
grown to 225MiB: build_all_hub_caches_async prunes the cache to the keys it
actually saw, but the targeted scan path merge-saves with no pruning at all,
so entries for regions/pages scanned once and never revisited accumulated
forever. A cap (ETAG_CACHE_MAX_BYTES, 32MB) was added to _save_etag_cache.

The FIRST version of that cap was correct but quadratic -- it re-encoded the
entire cache, popped one entry, and re-encoded again, once per eviction.
Measured against synthetic caches of the real shape (ESI order-book pages,
~1000 orders each): 9MB 1.5s, 18MB 5.9s, 34MB 21s, 66MB 81s, which
extrapolates to ~16 minutes on the real 225MiB cache. That runs on a
background scan thread so it wouldn't freeze the UI, but the scan would
appear to hang at the end with a core pegged -- and since nothing is written
until the shrink completes, killing the app mid-grind leaves the oversized
file untouched and the next run repeats the whole sixteen minutes. Rewritten
to measure each entry once and evict against a running total: O(n).

The interesting part of this test is the LAST case. Correctness alone can't
tell the two implementations apart -- the quadratic one produced exactly the
same output, just very slowly -- and a wall-clock assertion would be flaky on
a loaded machine and would need a cache big enough to be slow on purpose.
So instead it counts TOTAL BYTES SERIALIZED across the save: that's O(n) for
the current implementation and O(n^2) for the old one, it's deterministic,
and it doesn't care how fast the machine is. Against this test's own data the
old implementation serialized ~100x the cache's size; the current one stays
near 3x.
"""
import json
import os
import tempfile

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import market_universe as mu

scratch_dir = tempfile.mkdtemp()


def make_cache(n_entries, orders_per_entry=8):
    """
    A cache shaped like the real one: keys are the url+params strings
    _fetch_json_with_etag builds, values are {"etag", "body"} where body is
    a parsed ESI order-book page (a list of order dicts), not a string.
    """
    cache = {}
    for i in range(n_entries):
        key = f"https://esi.evetech.net/latest/markets/{10000002 + i}/orders/?page={i}"
        cache[key] = {
            "etag": f"{i:032x}",
            "body": [{
                "duration": 90, "is_buy_order": bool(j % 2), "issued": "2026-09-01T12:00:00Z",
                "location_id": 60003760 + i, "min_volume": 1, "order_id": 1234567890 + j,
                "price": 123456.78, "range": "region", "system_id": 30000142,
                "type_id": 34 + j, "volume_remain": 1000, "volume_total": 1000,
            } for j in range(orders_per_entry)],
        }
    return cache


def encoded_size(cache):
    return len(json.dumps(cache, separators=(",", ":")).encode("utf-8"))


print("=" * 70)
print("Under the cap: nothing is evicted, and it round-trips")
print("=" * 70)

path = os.path.join(scratch_dir, "small.json")
cache = make_cache(20)
original = json.loads(json.dumps(cache))  # deep copy for comparison
mu._save_etag_cache(cache, cache_path=path)

assert cache == original, "nothing should have been evicted from a cache that already fits"
assert mu._load_etag_cache(cache_path=path) == original, (
    "the saved file should load back byte-for-byte equal -- this is what makes the ETags actually reusable "
    "across runs, which is the entire point of persisting them"
)
print(f"OK: {len(cache)} entries ({encoded_size(cache):,}B) saved and reloaded unchanged")

print("=" * 70)
print("Over the cap: shrinks to fit, keeping the NEWEST entries")
print("=" * 70)

path = os.path.join(scratch_dir, "big.json")
cache = make_cache(200)
all_keys = list(cache)
full_size = encoded_size(cache)
cap = full_size // 4

real_cap, mu.ETAG_CACHE_MAX_BYTES = mu.ETAG_CACHE_MAX_BYTES, cap
try:
    mu._save_etag_cache(cache, cache_path=path)
finally:
    mu.ETAG_CACHE_MAX_BYTES = real_cap

on_disk = os.path.getsize(path)
assert on_disk <= cap, f"the written file is {on_disk:,}B, over the {cap:,}B cap"
assert cache, "it should evict down to fit, not empty the cache entirely"

survivors = list(cache)
assert survivors == all_keys[-len(survivors):], (
    "eviction must take the oldest-added entries first and leave the newest intact -- the entries worth "
    f"keeping are the ones a scan just touched. Got {survivors[:2]}... expected {all_keys[-len(survivors):][:2]}..."
)
assert mu._load_etag_cache(cache_path=path) == cache, "the shrunk cache should still load back equal"
print(f"OK: {len(all_keys)} entries ({full_size:,}B) shrank to {len(survivors)} ({on_disk:,}B) under a {cap:,}B cap, newest kept")

print("=" * 70)
print("A single entry larger than the cap empties the cache rather than looping forever")
print("=" * 70)

path = os.path.join(scratch_dir, "oversized.json")
cache = make_cache(2, orders_per_entry=50)
real_cap, mu.ETAG_CACHE_MAX_BYTES = mu.ETAG_CACHE_MAX_BYTES, 100
try:
    mu._save_etag_cache(cache, cache_path=path)
finally:
    mu.ETAG_CACHE_MAX_BYTES = real_cap

assert cache == {}, f"no entry can fit under a 100B cap, so it should end up empty, got {len(cache)} entries"
assert mu._load_etag_cache(cache_path=path) == {}, "an emptied cache should still write a valid, loadable file"
print("OK: an unsatisfiable cap empties the cache and still writes valid JSON")

print("=" * 70)
print("Complexity guard: the shrink must not re-encode the whole cache per eviction")
print("=" * 70)

path = os.path.join(scratch_dir, "complexity.json")
cache = make_cache(200)
full_size = encoded_size(cache)
cap = full_size // 4

serialized_bytes = 0
real_dumps = json.dumps


def counting_dumps(*args, **kwargs):
    global serialized_bytes
    result = real_dumps(*args, **kwargs)
    serialized_bytes += len(result)
    return result


real_cap, mu.ETAG_CACHE_MAX_BYTES = mu.ETAG_CACHE_MAX_BYTES, cap
json.dumps = counting_dumps
try:
    mu._save_etag_cache(cache, cache_path=path)
finally:
    json.dumps = real_dumps
    mu.ETAG_CACHE_MAX_BYTES = real_cap

ratio = serialized_bytes / full_size
# O(n) work is ~3x the cache size here (one encode to check the size, one
# pass encoding each entry to measure it, one encode of the survivors).
# The old quadratic version hit ~100x on this same data, and the gap only
# widens with size -- so anything past 10x means the per-eviction re-encode
# is back.
assert ratio <= 10, (
    f"saving serialized {serialized_bytes:,}B for a {full_size:,}B cache ({ratio:.1f}x) -- that's the "
    "quadratic re-encode-per-eviction shape again, which extrapolates to ~16 minutes on the real "
    "225MiB cache. Measure each entry once and evict against a running total instead."
)
print(f"OK: serialized {serialized_bytes:,}B total for a {full_size:,}B cache ({ratio:.1f}x, well under the 10x ceiling)")

print()
print("ALL CASES PASSED")
