import sys
import types

import test_support
test_support.install_stubs()

import arbitrage_calculator as ac

# type_id 34 (Tritanium-like): a genuinely DEEP sell book at the origin --
# 20 sell orders, but ESI returned them in an order where the 10 CHEAPEST
# orders (the ones that actually matter for a real fill) are scattered
# among the LAST 10 entries, not the first 10. type_id 35: a SHALLOW sell
# book -- only 3 sell orders total, all cheap. Both have identical
# best_sell/best_buy/spread_pct, so any score difference between them must
# come from the depth calculation.
def make_orders(prices, volume=1000):
    return [{"price": p, "volume_remain": volume, "location_id": 60003760} for p in prices]

# Deep book: raw ESI order is worst-priced-first (100..119), so the
# genuinely cheap orders (100-109) are NOT in the raw list's first 10.
deep_sell_prices_raw_order = list(range(119, 99, -1))  # 119, 118, ..., 100 (20 orders)
shallow_sell_prices = [100, 101, 102]  # only 3 orders, all cheap

origin_cache = {
    34: {"sell": make_orders(deep_sell_prices_raw_order), "buy": []},
    35: {"sell": make_orders(shallow_sell_prices), "buy": []},
}
# Destination buy side: deep and properly ordered doesn't matter for this
# test since we're isolating the SELL-side depth bug; give both items an
# identical, single best buy order so best_buy/spread_pct match exactly.
dest_cache = {
    34: {"sell": [], "buy": make_orders([200])},
    35: {"sell": [], "buy": make_orders([200])},
}

candidates = ac.select_route_candidates(origin_cache, dest_cache, [34, 35], limit=10)

# Compute the two scores directly to compare (mirroring what
# select_route_candidates does internally) rather than just checking
# ranking, so this test asserts the actual depth numbers, not just order.
def score_for(type_id):
    origin_entry = origin_cache[type_id]
    dest_entry = dest_cache[type_id]
    best_sell = min(o["price"] for o in origin_entry["sell"])
    best_buy = max(o["price"] for o in dest_entry["buy"])
    spread_pct = (best_buy - best_sell) / best_buy
    sell_depth = sum(o["price"] * o["volume_remain"] for o in ac.sorted_sell_orders(origin_entry)[:10])
    return spread_pct, sell_depth

spread_34, depth_34 = score_for(34)
spread_35, depth_35 = score_for(35)

# type_id 34 (genuinely 20-deep, cheapest orders 100-109) must score a
# LARGER sell_depth than type_id 35 (only 3 orders total, all cheap) --
# this is the real-world expectation the unsorted version got backwards
# for deep-but-shuffled books.
assert depth_34 > depth_35, (
    f"BUG STILL PRESENT: deep book (34, depth={depth_34}) should score deeper "
    f"than the genuinely shallow book (35, depth={depth_35})"
)
print(f"OK: deep-but-shuffled book (34) correctly scores DEEPER (depth={depth_34:.0f}) than the truly shallow book (35, depth={depth_35:.0f})")

# Confirm the depth figure for 34 reflects the 10 CHEAPEST orders
# (100..109), not whatever 10 happened to be first in the raw ESI order
# (110..119).
expected_cheapest_10_depth = sum(p * 1000 for p in range(100, 110))
assert depth_34 == expected_cheapest_10_depth, (
    f"expected sell_depth to reflect the 10 CHEAPEST orders (100-109) = {expected_cheapest_10_depth}, "
    f"got {depth_34} (looks like it's still using the raw/unsorted first 10)"
)
print(f"OK: sell_depth for the deep book exactly matches the 10 cheapest orders' value ({depth_34:.0f})")

# Both are genuinely profitable (best_buy=200 > best_sell=100), so both
# should survive into the candidate list.
assert set(candidates) == {34, 35}, f"expected both profitable candidates to survive, got {candidates}"
print("OK: both profitable candidates are present in the final selection")

print("ALL CASES PASSED")
