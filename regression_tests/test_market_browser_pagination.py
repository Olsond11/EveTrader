import sys
import types
from unittest.mock import patch, MagicMock

import test_support
test_support.install_stubs()

import market_browser as mb

# Simulate a 3-page order book: the BEST sell order (lowest price, 4.0)
# deliberately sits on page 3, not page 1 -- exactly the scenario the old
# single-page fetch would have silently gotten wrong (missing the real
# best price, not just under-counting depth).
PAGES = {
    1: [{"order_id": 1, "price": 10.0, "is_buy_order": False, "volume_remain": 100, "location_id": 60003760}],
    2: [{"order_id": 2, "price": 9.0, "is_buy_order": False, "volume_remain": 100, "location_id": 60003760}],
    3: [{"order_id": 3, "price": 4.0, "is_buy_order": False, "volume_remain": 100, "location_id": 60003760}],
}

calls = []
mb._ORDER_BOOK_CACHE.clear()

def fake_get(url, params=None, timeout=None, **kwargs):
    calls.append(dict(params))
    page = params["page"]
    resp = MagicMock()
    resp.raise_for_status = lambda: None
    resp.headers = {"X-Pages": "3"}
    resp.json = lambda: PAGES[page]
    return resp

with patch.object(mb, "requests") as fake_requests:
    fake_requests.get = fake_get
    orders = mb.fetch_region_order_book(10000002, 34)

assert len(calls) == 3, f"expected 3 page requests, got {len(calls)}"
assert [c["page"] for c in calls] == [1, 2, 3], f"expected pages fetched in order 1,2,3, got {[c['page'] for c in calls]}"
print(f"OK: fetch_region_order_book made {len(calls)} paginated requests (pages {[c['page'] for c in calls]})")

order_ids = {o["order_id"] for o in orders}
assert order_ids == {1, 2, 3}, f"expected all 3 orders merged across pages, got order_ids={order_ids}"
print(f"OK: all {len(orders)} orders from all 3 pages were merged into the result")

prices = sorted(o["price"] for o in orders)
assert prices == [4.0, 9.0, 10.0], f"expected prices [4.0, 9.0, 10.0] present, got {prices}"
print("OK: the best price (4.0, on page 3) is present in the merged result -- not silently dropped")

# Single-page case (X-Pages absent/1) must still work with exactly 1 request.
#
# CLEARING THE ORDER-BOOK CACHE FIRST (2026-12-17). fetch_region_order_book
# keeps a 60s cache per (region, type_id) -- added because ranking a
# loyalty store re-fetched the same turn-in item once per offer, against
# the one endpoint ESI rate-limits. This case asks for the same
# (10000002, 34) the pagination case above just fetched, so without this
# it is served from cache and makes ZERO requests: the assertion below
# failed with "got 0", which is the cache working rather than pagination
# breaking. A test about pagination should not depend on cache state in
# either direction.
mb._ORDER_BOOK_CACHE.clear()
calls.clear()
def fake_get_single_page(url, params=None, timeout=None, **kwargs):
    calls.append(dict(params))
    resp = MagicMock()
    resp.raise_for_status = lambda: None
    resp.headers = {}  # no X-Pages header at all -- defaults to 1
    resp.json = lambda: PAGES[1]
    return resp

with patch.object(mb, "requests") as fake_requests:
    fake_requests.get = fake_get_single_page
    orders_single = mb.fetch_region_order_book(10000002, 34)

assert len(calls) == 1, f"expected exactly 1 request for a single-page result, got {len(calls)}"
assert len(orders_single) == 1
print("OK: single-page case (no X-Pages header) still makes exactly 1 request")

print("ALL CASES PASSED")
