"""
Ranking a big store must not cost you your next market scan.

The maintainer, 2026-12-17, pasted from the running app:

    Cache warm failed: 429, message='Too Many Requests',
    url='https://esi.evetech.net/latest/markets/10000032/orders/
         ?order_type=all&page=1'

The async fetcher behind that warm DOES honour 429 -- Retry-After plus
jitter, three retries. Getting refused on page 1 through all four
attempts means the limiter was hard against him for the whole span.

WHAT FILLED THE BUCKET, and it was this file's own doing. lp_store used
to discard every zero-LP offer before pricing anything, so Nexus FreeNet
cost zero ESI calls. Making all 57 rankable (the cost_unit work, the day
before) turned one button press into 57 products plus their turn-in
items, each a paginated call against /markets/{region}/orders/ -- the
group ESI has rate-limited since 2026-02-24. The module comment that
blessed the live fallback still said the call count was "bounded by the
offers whose runs are recorded, which is a handful". It had stopped being
true and nobody re-read it.

So: a budget in OFFERS (calls per offer vary with how many items it
demands; offers are what this code can count), spent only when the shared
snapshot is cold, with the remainder LISTED rather than dropped and the
fix in the reason. A warm snapshot prices the whole store for nothing, so
there is nothing to ration there -- case 2.
"""
import sys
import tempfile
import time

import test_support
test_support.install_stubs()
test_support.block_item_names()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA = 60003760
SYS = 30000142
CHAR = 1001
CORP = 1000513
COMPONENT = 98839
FIRST_ITEM = 7000

# Comfortably more offers than the budget, so the cut-off is visible.
OFFER_COUNT = 40
ITEM_IDS = [FIRST_ITEM + n for n in range(OFFER_COUNT)]

conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (?, 'Cryonic Component')", (COMPONENT,))
for type_id in ITEM_IDS:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)",
                 (type_id, f"Nexus Module {type_id}"))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', ?, 0)", (JITA, SYS))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (?, 'Main', 1, 1, ?)", (CHAR, time.time()))

# THE OTHER PRICING SITE. A blueprint offer prices its build materials
# live too (cost_build_from_type), and that path is checked separately
# from the resale one -- revert-testing found the first version of this
# file could not see the blueprint check removed at all, because every
# offer in it was a resale. Federation Navy is ~320 offers, so this is
# the bigger exposure of the two.
BLUEPRINT, PRODUCT, MATERIAL = 8000, 8001, 8002
for type_id, name in ((BLUEPRINT, "Nexus Blueprint"), (PRODUCT, "Nexus Hull"),
                      (MATERIAL, "Tritanium")):
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
             "product_type_id, quantity, probability) VALUES (?, 1, ?, 1, NULL)",
             (BLUEPRINT, PRODUCT))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
             "material_type_id, quantity) VALUES (?, 1, ?, 100)", (BLUEPRINT, MATERIAL))
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, "
             "fetched_at) VALUES (?, 'manufacturing', 0.0, ?)", (SYS, time.time()))
conn.commit()
conn.close()

PRICE = 20_000_000.0
COMPONENT_PRICE = 5_000_000.0
test_support.block_market_prices(
    {COMPONENT: COMPONENT_PRICE, MATERIAL: 5.0, PRODUCT: PRICE,
     **{t: PRICE for t in ITEM_IDS}})


def _book(price):
    return {"liquid": True,
            "sell": [{"price": price, "location_id": JITA, "volume_remain": 999}],
            "buy": []}


import standing_orders
standing_orders.daily_volume_detail = (
    lambda region_id, type_id, **kw: {"volume": 1_000.0, "checked": True, "days": 30})

import esi_client
BLUEPRINT_OFFER_ID = 900
OFFERS = [{"offer_id": 100 + n, "type_id": type_id, "quantity": 1, "lp_cost": 0,
           "isk_cost": 0,
           "required_items": [{"type_id": COMPONENT, "quantity": 2}]}
          for n, type_id in enumerate(ITEM_IDS)]
# LAST, so it falls past the cut-off: this is the case where the budget
# check at the blueprint site is the only thing standing between a cold
# ranking and an unbounded burst of material pricing.
OFFERS.append({"offer_id": BLUEPRINT_OFFER_ID, "type_id": BLUEPRINT, "quantity": 1,
               "lp_cost": 0, "isk_cost": 0,
               "required_items": [{"type_id": COMPONENT, "quantity": 2}]})
esi_client.fetch_loyalty_store_offers = lambda corporation_id: OFFERS
db.set_lp_offer_runs(CORP, BLUEPRINT_OFFER_ID, BLUEPRINT, runs_per_copy=1,
                     material_efficiency=0)

# EVERY LIVE CALL IS COUNTED. The point of the budget is the call volume,
# so the test watches the thing that makes calls rather than trusting the
# counter the code reports about itself.
import market_browser
live_calls = []


def _fake_live_book(type_id, hub_name):
    live_calls.append(type_id)
    return {"sell_orders": [{"price": PRICE, "location_id": JITA,
                             "volume_remain": 999, "station_name": "Jita IV - Moon 4"}],
            "buy_orders": []}


market_browser.get_item_order_book = _fake_live_book

import station_trading as st
import lp_store

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"   OK  {label}")
    else:
        print(f"   FAIL {label}")
        if detail:
            print(f"        {detail}")
        failures.append(label)


print("=" * 72)
print("1. A cold snapshot rations live pricing and says so")
print("=" * 72)

st.peek_full_hub_caches = lambda: None          # cold
del live_calls[:]
cold = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)

budget = lp_store.LIVE_PRICING_OFFER_BUDGET
check("the budget is a real, positive number of offers",
      isinstance(budget, int) and 0 < budget < OFFER_COUNT,
      f"{budget!r} against {OFFER_COUNT} offers -- a budget at or above the "
      "offer count cannot ration anything")
check("only the budgeted offers were ranked",
      len(cold["ranked"]) == budget,
      f"ranked {len(cold['ranked'])}, budget {budget}")
# The budget is counted in OFFERS and one offer can be several calls, so
# the guarantee worth asserting is not a call count -- it is that NO
# offer past the cut-off made a call at all. (The first version asserted
# calls <= budget and failed at 51 for 25, which is how the duplicate
# fetching below was found.)
priced_items = set(live_calls)
beyond_cutoff = set(ITEM_IDS[budget:])
check("no offer past the cut-off priced anything",
      not (priced_items & beyond_cutoff),
      f"{sorted(priced_items & beyond_cutoff)} were priced despite being past "
      f"the {budget}-offer budget")

# Bounded, but not BY the budget: each offer prices its product and its
# turn-in, so the honest bound is a small multiple. Stated as a number
# rather than left open, so a change that starts pricing five things per
# offer has to come past this line.
check("and the lookups per offer stay small",
      len(live_calls) <= budget * 2 + 1,
      f"{len(live_calls)} item lookups for {budget} offers")
print(f"      {len(live_calls)} item lookups for {budget} offers "
      f"({len([t for t in live_calls if t == COMPONENT])} of them the shared "
      "component -- de-duplicated one level down, see case 4)")
check("the rest are listed, not dropped",
      len(cold["ranked"]) + len(cold["unrankable"]) == OFFER_COUNT + 1,
      f"{len(cold['ranked'])} + {len(cold['unrankable'])} of {OFFER_COUNT + 1}")

blueprint_row = next((u for u in cold["unrankable"]
                      if u["offer_id"] == BLUEPRINT_OFFER_ID), None)
check("a BLUEPRINT offer past the cut-off is stopped too",
      blueprint_row is not None and "budget" in blueprint_row["reason"],
      f"got {blueprint_row!r} -- the blueprint route prices build materials "
      "live and is checked separately from the resale route")
check("the result says the budget ran out",
      cold["live_budget_exhausted"] is True and cold["live_priced"] == budget,
      f"live_priced={cold['live_priced']} exhausted={cold['live_budget_exhausted']}")

over = [u for u in cold["unrankable"] if "budget" in u["reason"]]
check("and each unpriced offer carries the fix, not just the fact",
      len(over) == OFFER_COUNT + 1 - budget
      and "Load market prices on the Opportunities tab" in over[0]["reason"],
      f"{len(over)} rows; first reason: {over[0]['reason'] if over else None!r}")
if over:
    print(f"      {over[0]['reason']}")

print("=" * 72)
print("2. A WARM snapshot has nothing to ration")
print("=" * 72)

# The budget exists because of live calls. Warm, there are none -- so
# every offer must rank however many there are. A budget applied
# unconditionally would silently cap a store at 25 rows forever, which is
# a worse bug than the one it was built to fix and looks identical.
st.peek_full_hub_caches = lambda: {"Jita": {
    COMPONENT: _book(COMPONENT_PRICE),
    MATERIAL: _book(5.0),
    PRODUCT: _book(PRICE),
    **{t: _book(PRICE) for t in ITEM_IDS}}}
del live_calls[:]
warm = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)

check("every offer ranked, budget or no budget",
      len(warm["ranked"]) == OFFER_COUNT + 1,
      f"ranked {len(warm['ranked'])} of {OFFER_COUNT + 1}: "
      f"{[u['reason'] for u in warm['unrankable']][:2]}")
check("no live calls were made at all",
      live_calls == [], f"{len(live_calls)} live calls against a warm snapshot")
check("and nothing claims the budget ran out",
      warm["live_budget_exhausted"] is False and warm["live_priced"] == 0,
      f"live_priced={warm['live_priced']} exhausted={warm['live_budget_exhausted']}")

print("=" * 72)
print("3. The live fetcher backs off on 429 instead of giving up")
print("=" * 72)

# The per-item path had NO 429 handling: a bare requests.get and
# raise_for_status, while the async fetcher honours Retry-After. Both hit
# the same endpoint under the same rule.
import market_universe  # noqa: E402  (needed by _clear_rate_limit_state below)


class _Resp:
    def __init__(self, status, headers=None, body=None):
        self.status_code = status
        self.headers = headers or {}
        self._body = body if body is not None else []

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise AssertionError(f"unexpected raise_for_status on {self.status_code}")


# THE SHARED REFUSAL IS MODULE STATE, and the stubs below hand it real
# 429s. Cleared between cases so each one starts from "not limited" --
# otherwise a Retry-After left over from an earlier sub-case refuses the
# next before it sends anything, which is the gate working and this case
# measuring nothing.
def _clear_rate_limit_state():
    with market_universe._RATE_LIMIT_LOCK:
        market_universe._RATE_LIMIT_STATE.update(
            {"remaining": None, "limit": None, "group": None,
             "observed_at": None, "limited_until": 0.0})


attempts = []
slept = []


def _refuse_then_serve(url, params=None, timeout=None, **kwargs):
    attempts.append(params.get("page"))
    if len(attempts) <= 2:
        return _Resp(429, {"Retry-After": "0.01"})
    return _Resp(200, {"X-Pages": "1"}, [{"price": 1.0, "location_id": JITA}])


real_get, real_sleep = market_browser.requests.get, market_browser.time.sleep
_clear_rate_limit_state()
market_browser.requests.get = _refuse_then_serve
market_browser.time.sleep = lambda s: slept.append(s)
try:
    orders = market_browser.fetch_region_order_book(10000002, 34)
finally:
    market_browser.requests.get = real_get
    market_browser.time.sleep = real_sleep

check("it retried rather than raising on the first 429",
      len(attempts) == 3 and len(orders) == 1,
      f"attempts={attempts} orders={len(orders)}")
check("and waited the server's own Retry-After, plus jitter",
      slept and all(0.01 <= s <= 1.02 for s in slept),
      f"slept {slept!r} -- the header said 0.01s")

# ...and gives up with a type that means what it says.
attempts.clear()
slept.clear()


def _always_refuse(url, params=None, timeout=None, **kwargs):
    attempts.append(params.get("page"))
    return _Resp(429, {"Retry-After": "0.01"})


_clear_rate_limit_state()
market_browser.requests.get = _always_refuse
market_browser.time.sleep = lambda s: slept.append(s)
try:
    try:
        # A DIFFERENT type_id from the sub-case above, which succeeded and
        # is therefore cached now. Reusing 34 made this assert nothing:
        # the call returned from cache with zero attempts and no refusal
        # to observe.
        market_browser.fetch_region_order_book(10000002, 35)
        raised = None
    except market_browser.RateLimited as exc:
        raised = exc
    except Exception as exc:                      # noqa: BLE001
        raised = exc
finally:
    market_browser.requests.get = real_get
    market_browser.time.sleep = real_sleep

check("a persistent refusal raises RateLimited, not a generic error",
      isinstance(raised, market_browser.RateLimited), f"raised {raised!r}")
check("after the agreed number of attempts, no more",
      len(attempts) == market_universe.MAX_RATE_LIMIT_RETRIES + 1,
      f"{len(attempts)} attempts for {market_universe.MAX_RATE_LIMIT_RETRIES} retries")
check("and it says the limit is about volume, not the item",
      "not about the item" in str(raised), f"{raised!r}")

# The reason a caller shows must not blame the item either.
from industry_calculator.build_economics import _product_sell_price


def _rate_limited_book(type_id, hub_name):
    raise market_browser.RateLimited("refused")


market_browser.get_item_order_book = _rate_limited_book
price, reason, _asking = _product_sell_price(None, "Jita", 34, allow_live=True)
market_browser.get_item_order_book = _fake_live_book
check("a rate-limited price reports the limit, not 'no market data'",
      price is None and "rate limit" in reason and "volume" in reason,
      f"got {reason!r} -- 'couldn't fetch a price for this item' invites a "
      "conclusion about the item")
print(f"      {reason}")

print("=" * 72)
print("4. The same item is not re-fetched within one screen's work")
print("=" * 72)

# WHERE THE OTHER HALF OF THE CALLS WENT. Those 25 offers all demand the
# same component, and each asked for its order book separately: 26 calls
# for one answer. The cache lives in fetch_region_order_book, BELOW the
# per-item lookup the budget counts -- which is why case 1 cannot see it
# and why this case stubs requests itself. undercut_check has had the
# same 60s cache for the same reason since long before this.
http_calls = []


def _count_pages(url, params=None, timeout=None, **kwargs):
    http_calls.append((params.get("type_id"), params.get("page")))
    return _Resp(200, {"X-Pages": "1"}, [{"price": 1.0, "location_id": JITA}])


_clear_rate_limit_state()
market_browser.requests.get = _count_pages
try:
    first = market_browser.fetch_region_order_book(10000002, 99001)
    second = market_browser.fetch_region_order_book(10000002, 99001)
    other = market_browser.fetch_region_order_book(10000002, 99002)
finally:
    market_browser.requests.get = real_get

check("asking twice for the same item costs one call",
      len(http_calls) == 2,
      f"calls: {http_calls!r} -- the second ask should come from the cache")
check("and the cached answer is the same book",
      first == second and first, f"{first!r} vs {second!r}")
check("a different item is still fetched",
      other and http_calls[-1][0] == 99002, f"calls: {http_calls!r}")

# A FAILED WALK MUST NOT BE CACHED. A truncated book reads as a thin
# market, which is a claim about the item rather than about the fetch.
http_calls.clear()
pages_served = []


def _die_on_page_two(url, params=None, timeout=None, **kwargs):
    pages_served.append(params.get("page"))
    if params.get("page") == 1:
        return _Resp(200, {"X-Pages": "2"}, [{"price": 1.0, "location_id": JITA}])
    raise market_browser.requests.ConnectionError("dropped mid-walk")


_clear_rate_limit_state()
market_browser.requests.get = _die_on_page_two
try:
    try:
        market_browser.fetch_region_order_book(10000002, 99003)
    except Exception:
        pass
    # Second attempt: a cached partial book would answer instantly with
    # page 1 only and never touch the network again.
    pages_served.clear()
    try:
        market_browser.fetch_region_order_book(10000002, 99003)
    except Exception:
        pass
finally:
    market_browser.requests.get = real_get

check("a walk that failed partway through is not cached",
      pages_served, "the retry served from cache -- a half-read book cached as "
                    "whole is indistinguishable from a thin market")

print("=" * 72)
print("5. One set of numbers for one server-side rule")
print("=" * 72)

check("the sync path uses market_universe's own retry constants",
      market_universe.MAX_RATE_LIMIT_RETRIES == market_universe._MAX_RATE_LIMIT_RETRIES
      and market_universe.RATE_LIMIT_RETRY_FALLBACK_SECONDS
      == market_universe._RATE_LIMIT_RETRY_FALLBACK_SECONDS,
      "the async fetcher's legacy local names must stay aliases, not a second "
      "opinion about how long to wait")
source = __import__("inspect").getsource(market_browser._get_with_rate_limit_backoff)
check("and does not restate them",
      "MAX_RATE_LIMIT_RETRIES" in source and "= 3" not in source,
      "a hardcoded retry count here is a second set of numbers for one rule")

print()
if failures:
    print(f"{len(failures)} CASE(S) FAILED: {failures}")
    sys.exit(1)
print("ALL CASES PASSED")
