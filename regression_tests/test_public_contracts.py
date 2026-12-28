"""
What a blueprint COPY sells for, read from public contracts.

The maintainer, 2026-11-26: "If these are not profitable to build, they are
profitable to sell. They can only be sold with contracts though."

The hard part here is not fetching, it is deciding which observations
are allowed to become a price. A contract's price describes its WHOLE
contents, so almost every plausible-looking observation has to be
thrown away:

  * a contract holding the copy and something else -- the price is
    split between them and apportioning it would be invention;
  * a contract asking for items as well as ISK -- the price is only
    part of what the seller wants;
  * a copy at a different run count -- a 1-run and a 10-run copy of one
    blueprint are different goods;
  * a blueprint ORIGINAL -- worth far more than a copy, and the one
    mistake here that would overstate a copy's value enormously.

Each of those is asserted below, because each one, admitted, produces a
confident wrong number rather than a visible failure.
"""
import tempfile
from datetime import datetime, timedelta, timezone

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import esi_client
import public_contracts

# Captured BEFORE any case replaces it. Later cases swap in fakes, so by
# the time the real request path is tested the genuine function is long
# gone -- which is how a case meant to exercise it silently exercised a
# stub instead and proved nothing.
_REAL_FETCH_ITEMS = esi_client.fetch_public_contract_items

REGION = 10000002
BP = 1000          # the blueprint whose copies we price
OTHER = 2000       # anything else that might share a contract
# The candidate-set cases below store real-looking contracts too. They
# use their OWN blueprint id so they cannot quietly become observations
# in the pricing cases -- a fixture from case 1 turning up in case 4's
# results made that assertion pass for the wrong reason once already.
EARLY_BP = 1001
JITA = 60003760


# Relative to the clock: this was a fixed 2026-12-20, so the whole file
# started failing on that date with nothing wrong in the app.
NOT_EXPIRED = (datetime.now(timezone.utc) + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")


def contract(cid, price, volume=0.01, type_="item_exchange", issued="2026-11-20T00:00:00Z"):
    return {"contract_id": cid, "type": type_, "price": price, "volume": volume,
            "date_issued": issued, "date_expired": NOT_EXPIRED,
            "start_location_id": JITA}


def item(record_id, type_id, quantity=1, included=True, copy=True, runs=1, me=0):
    return {"record_id": record_id, "type_id": type_id, "quantity": quantity,
            "is_included": included, "is_blueprint_copy": copy, "runs": runs,
            "material_efficiency": me, "time_efficiency": 0}


print("=" * 72)
print("1. Volume filters the candidate set before a single items call")
print("=" * 72)
# This is what makes the whole thing affordable: a trade hub has tens of
# thousands of public contracts, and reading contents is one call each.
# A blueprint is 0.01 m3, so anything bigger cannot be a lone blueprint.
listed = [
    contract(1, 20_000_000.0, volume=0.01),        # candidate
    contract(2, 50_000_000.0, volume=2_500.0),     # a ship: skipped
    contract(3, 1_000_000.0, volume=0.02),         # two blueprints: skipped
    contract(4, 9_000_000.0, volume=0.01, type_="auction"),   # not item_exchange
    contract(5, 5_000_000.0, volume=0.01, type_="courier"),   # not item_exchange
    contract(6, 0.0, volume=0.01),                 # candidate (price checked later)
]
db.store_public_contracts(listed, REGION)   # the full listing: records the pass
pending = db.public_contracts_needing_items(
    REGION, public_contracts.BLUEPRINT_VOLUME_CEILING, limit=100)
ids = sorted(p["contract_id"] for p in pending)
assert ids == [1, 6], f"candidate set should be the two 0.01 m3 item exchanges, got {ids}"
print(f"   6 contracts listed, {len(ids)} worth reading: {ids}")
print("   the ship, the 2-blueprint contract, the auction and the courier cost nothing")

print("=" * 72)
print("2. Contents are read once, never again")
print("=" * 72)
# A contract's contents cannot change after it is created, so re-reading
# them on every scan would make a one-off cost a recurring one. On a
# trade hub that is the difference between a feature and a liability.
db.store_public_contract_items(1, [item(11, EARLY_BP, runs=1)])
pending = db.public_contracts_needing_items(
    REGION, public_contracts.BLUEPRINT_VOLUME_CEILING, limit=100)
assert [p["contract_id"] for p in pending] == [6], pending
print("   contract 1 read; the next scan asks only about contract 6")

# Re-listing the region must not undo that stamp.
db.store_public_contracts(listed, REGION)
pending = db.public_contracts_needing_items(
    REGION, public_contracts.BLUEPRINT_VOLUME_CEILING, limit=100)
assert [p["contract_id"] for p in pending] == [6], (
    "re-listing the region cleared items_fetched_at -- every scan would pay "
    "the per-contract cost again, forever")
print("   re-listing the region did not clear it")

print("=" * 72)
print("3. A 404 is recorded, not retried forever")
print("=" * 72)
# Contracts finish or expire between the region list and the items call.
db.mark_public_contract_items_unavailable(6)
pending = db.public_contracts_needing_items(
    REGION, public_contracts.BLUEPRINT_VOLUME_CEILING, limit=100)
assert pending == [], pending
print("   contract 6 went away mid-scan and is no longer asked about")

print("=" * 72)
print("4. Only a contract holding NOTHING BUT the copy sets a price")
print("=" * 72)
# full_listing=False: these are fixture additions, not a fresh region
# listing. Recording a pass here would disqualify everything stored
# above it -- the failure this flag exists to prevent.
db.store_public_contracts([
    contract(10, 20_000_000.0),   # clean: one 1-run copy
    contract(11, 95_000_000.0),   # copy + another item
    contract(12, 15_000_000.0),   # copy, but the seller also wants items
    contract(13, 80_000_000.0),   # a blueprint ORIGINAL, not a copy
    contract(14, 70_000_000.0),   # a 10-run copy
    contract(15, 24_500_000.0),   # clean: one 1-run copy, dearer
], REGION, full_listing=False)
db.store_public_contract_items(10, [item(1, BP, runs=1)])
db.store_public_contract_items(11, [item(1, BP, runs=1), item(2, OTHER, copy=False)])
db.store_public_contract_items(12, [item(1, BP, runs=1),
                                    item(2, OTHER, included=False, copy=False)])
# A real original reports runs = -1, not NULL. The first version of this
# fixture used NULL, which meant the runs filter excluded it before the
# is_blueprint_copy filter was ever consulted -- so removing that filter
# broke nothing and the test proved nothing about it. The second row
# below is deliberately unrealistic (an original carrying runs = 1) and
# exists only so the copy filter has to do the work on its own: I am not
# confident enough about what ESI puts in `runs` for an original to let
# these two filters cover for each other.
db.store_public_contract_items(13, [item(1, BP, runs=-1, copy=False)])
db.store_public_contracts([contract(16, 85_000_000.0)], REGION, full_listing=False)
db.store_public_contract_items(16, [item(1, BP, runs=1, copy=False)])
db.store_public_contract_items(14, [item(1, BP, runs=10)])
db.store_public_contract_items(15, [item(1, BP, runs=1)])

obs = db.blueprint_copy_observations(BP, runs=1)
got = sorted(o["contract_id"] for o in obs)
assert got == [10, 15], (
    f"usable observations should be 10 and 15, got {got}"
    + (" -- contract 16 is an ORIGINAL and pricing it as a copy would "
       "overstate a copy's resale value enormously" if 16 in got else ""))
print(f"   {len(obs)} usable observation(s): {got}")
print("   excluded 11 (copy plus another item -- price describes both)")
print("   excluded 12 (seller also wants items -- price is only part of the ask)")
print("   excluded 13 (an ORIGINAL at runs -1, worth far more than a copy)")
print("   excluded 16 (an original whose runs happen to match -- the "
      "is_blueprint_copy flag has to carry this on its own)")
print("   excluded 14 (a 10-run copy is a different good)")

print("=" * 72)
print("5. The estimate is the cheapest comparable ask, with its spread")
print("=" * 72)
# To sell you must beat the cheapest competing contract, so an average
# would describe a price you cannot rely on getting.
est = public_contracts.estimate_copy_price(BP, runs=1)
assert est is not None
assert est["price"] == 20_000_000.0, est
assert est["observations"] == 2, est
assert est["low"] == 20_000_000.0 and est["high"] == 24_500_000.0, est
assert est["broker_fee_excluded"] is True, (
    "the listing broker fee isn't modelled, and that has to be stated rather "
    "than silently treated as zero")
print(f"   {est['observations']} asks: {est['low']:,.0f} to {est['high']:,.0f}")
print(f"   estimate {est['price']:,.0f} (the cheapest -- you have to beat it)")

print("=" * 72)
print("6. Nothing comparable returns None, never a zero")
print("=" * 72)
# An unscanned region and a copy nobody wants look identical from a
# zero, and the caller has to be able to tell them apart.
assert public_contracts.estimate_copy_price(BP, runs=3) is None, (
    "a run count with no observations produced a price anyway")
assert public_contracts.estimate_copy_price(999999, runs=1) is None
est10 = public_contracts.estimate_copy_price(BP, runs=10)
assert est10 is not None and est10["price"] == 70_000_000.0, est10
print("   no 3-run copy on the market -> None, not 0")
print(f"   the 10-run copy prices separately at {est10['price']:,.0f}")

print("=" * 72)
print("7. A free or priceless contract never becomes an observation")
print("=" * 72)
db.store_public_contracts([contract(20, 0.0), contract(21, None)], REGION,
                          full_listing=False)
db.store_public_contract_items(20, [item(1, BP, runs=1)])
db.store_public_contract_items(21, [item(1, BP, runs=1)])
obs = db.blueprint_copy_observations(BP, runs=1)
got = sorted(o["contract_id"] for o in obs)
assert got == [10, 15], (
    f"a 0-ISK or priceless contract leaked into the observations: {got}")
print("   a 0 ISK giveaway and a null price are both excluded")
print(f"   the estimate is unchanged at "
      f"{public_contracts.estimate_copy_price(BP, runs=1)['price']:,.0f}")

print("=" * 72)
print("8. sync_region survives a dead contract and reports honestly")
print("=" * 72)
import requests


class _Resp:
    status_code = 404


calls = []


def _fake_list(region_id):
    return [contract(30, 30_000_000.0), contract(31, 31_000_000.0)]


def _fake_items(contract_id):
    calls.append(contract_id)
    if contract_id == 31:
        err = requests.HTTPError("gone")
        err.response = _Resp()
        raise err
    return [item(1, BP, runs=1)]


esi_client.fetch_public_contracts = _fake_list
esi_client.fetch_public_contract_items = _fake_items
result = public_contracts.sync_region(REGION, limit=50)
assert result["items_read"] == 1, result
assert result["expired"] == 1, result
assert result["failed"] == 0, (
    "a 404 was counted as a failure -- it is an ordinary race, and conflating "
    "the two hides real breakage behind expected noise")
assert result["copies_found"] == 1, result
print(f"   read {result['items_read']}, expired {result['expired']}, "
      f"failed {result['failed']}, copies {result['copies_found']}")

# A genuine failure must NOT be stamped as read, or it is lost for good.
def _fake_items_broken(contract_id):
    raise requests.ConnectionError("network down")


# Contract 32 has to be IN the listing the fake returns. A contract
# absent from the latest listing is one that has gone, and the scanner
# deliberately never asks about those -- asking is a guaranteed 404, and
# 404s spend ESI's error budget, which is what earned an HTTP 420 block
# on the first large run.
esi_client.fetch_public_contracts = lambda region_id: [
    contract(32, 32_000_000.0),
]
esi_client.fetch_public_contract_items = _fake_items_broken
result = public_contracts.sync_region(REGION, limit=50)
assert result["failed"] >= 1, result
still_pending = [p["contract_id"] for p in db.public_contracts_needing_items(
    REGION, public_contracts.BLUEPRINT_VOLUME_CEILING, limit=100)]
assert 32 in still_pending, (
    "a contract whose items call failed was stamped as read anyway -- it "
    "would never be retried and that contract is lost")
print(f"   a network failure leaves contract 32 pending for the next scan")

print("=" * 72)
print("9. A contract that has gone no longer prices anything")
print("=" * 72)
# THE BUG THIS FIXES, found on the first real scan: 39,180 contracts
# stored against 35,000 in the live listing. Roughly 4,000 had been
# accepted or had expired, and every one of them was still being treated
# as a live ask -- so a copy that sold last week set the price of a copy
# for sale today.
#
# Expiry alone cannot catch this. An ACCEPTED contract disappears from
# the listing immediately while its date_expired is still in the future,
# so the test has to be presence in the last complete listing.
FRESH_BP = 1002
db.store_public_contracts([
    contract(40, 11_000_000.0),
    contract(41, 30_000_000.0),
], REGION, full_listing=False)
db.store_public_contract_items(40, [item(1, FRESH_BP, runs=1)])
db.store_public_contract_items(41, [item(1, FRESH_BP, runs=1)])
est = public_contracts.estimate_copy_price(FRESH_BP, runs=1)
assert est is not None and est["observations"] == 2, est
assert est["price"] == 11_000_000.0, est
print(f"   both on offer: cheapest {est['price']:,.0f} of "
      f"{est['observations']} asks")

# A new full listing arrives WITHOUT contract 40 -- somebody bought it.
# Its date_expired is untouched and still in the future, which is
# exactly the case a date check would miss.
db.store_public_contracts([contract(41, 30_000_000.0)], REGION)
est = public_contracts.estimate_copy_price(FRESH_BP, runs=1)
assert est is not None, (
    "contract 41 is still listed, so there must still be an observation")
assert est["observations"] == 1, (
    f"the accepted contract is still being counted: {est['observations']} "
    "observations")
assert est["price"] == 30_000_000.0, (
    f"price is {est['price']:,.0f} -- still anchored to the contract that "
    "sold, which is how a stale ask becomes today's valuation")
print(f"   contract 40 accepted and dropped from the listing")
print(f"   -> {est['observations']} ask remains, price now "
      f"{est['price']:,.0f} (was {11_000_000.0:,.0f})")

# An expired-by-date contract is excluded even while still listed.
db.store_public_contracts([
    contract(42, 1_000_000.0, issued="2026-01-01T00:00:00Z"),
    contract(41, 30_000_000.0),
], REGION)
conn = db.get_connection()
conn.execute("UPDATE public_contracts SET date_expired = ? WHERE contract_id = 42",
             ("2026-01-15T00:00:00Z",))
conn.commit()
conn.close()
db.store_public_contract_items(42, [item(1, FRESH_BP, runs=1)])
est = public_contracts.estimate_copy_price(FRESH_BP, runs=1)
assert est["observations"] == 1, (
    f"a contract whose date_expired has passed is still counted: {est}")
assert est["price"] == 30_000_000.0, est
print("   a listed-but-expired contract is excluded on its date too")

print("=" * 72)
print("10. A partial write never invalidates the recorded pass")
print("=" * 72)
# The first version derived the pass from MAX(last_listed_at), which
# looked equivalent and was not: storing a handful of contracts raised
# the maximum past every contract the real listing had seen, and a full
# set of observations silently became zero. Silently is the problem --
# nothing would have looked wrong.
before = public_contracts.estimate_copy_price(FRESH_BP, runs=1)
db.store_public_contracts([contract(43, 99_000_000.0)], REGION,
                          full_listing=False)
after = public_contracts.estimate_copy_price(FRESH_BP, runs=1)
assert after is not None, (
    "a partial write wiped out every observation -- this is the regression "
    "that the recorded pass exists to prevent")
assert after["observations"] == before["observations"], (
    f"{before['observations']} observations before a partial write, "
    f"{after['observations']} after")
print(f"   {before['observations']} observation(s) before a partial write, "
      f"{after['observations']} after")

print("=" * 72)
print("11. A contract that has left the listing is never asked about")
print("=" * 72)
# THIS IS THE CAUSE OF THE HTTP 420, and the defence that matters.
#
# The candidate set used to accumulate every blueprint contract ever
# seen. Thousands had since been accepted or expired, and asking ESI for
# a vanished contract's items is a guaranteed 404. ESI counts 404s
# against a budget of 100 errors per 60 seconds and then blocks EVERY
# endpoint with HTTP 420 -- so a 20,000-contract scan did not just fail
# itself, it stopped the loyalty-store lookups too.
#
# Tolerating those errors would have been the wrong fix. Not generating
# them is the right one.
GONE_REGION = 10000099
db.store_public_contracts([
    contract(50, 10_000_000.0),
    contract(51, 11_000_000.0),
], GONE_REGION)
pending = [c["contract_id"] for c in db.public_contracts_needing_items(
    GONE_REGION, public_contracts.BLUEPRINT_VOLUME_CEILING, limit=100)]
assert sorted(pending) == [50, 51], pending
print(f"   both listed -> both candidates: {sorted(pending)}")

# Contract 50 gets accepted: the next full listing simply omits it.
db.store_public_contracts([contract(51, 11_000_000.0)], GONE_REGION)
pending = [c["contract_id"] for c in db.public_contracts_needing_items(
    GONE_REGION, public_contracts.BLUEPRINT_VOLUME_CEILING, limit=100)]
assert pending == [51], (
    f"contract 50 has gone from the listing and must not be fetched; "
    f"candidates are {pending} -- every one of those absences is a "
    "guaranteed 404 and a spent error")
print(f"   50 accepted and dropped -> candidates now {pending}")

status = db.public_contract_scan_status(
    GONE_REGION, volume_ceiling=public_contracts.BLUEPRINT_VOLUME_CEILING)
assert status["candidates_remaining"] == 1, (
    f"the remaining count says {status['candidates_remaining']} but only 1 "
    "contract is actually fetchable -- the count must not promise work the "
    "scan will skip")
print(f"   remaining count agrees: {status['candidates_remaining']}")

print("=" * 72)
print("12. An HTTP 420 stops the scan instead of deepening the block")
print("=" * 72)
# Defence two: contracts can still be accepted between the listing and
# the fetch, and a 420 earned elsewhere in the app blocks this just the
# same. Continuing to fire requests at a rate-limited endpoint can only
# extend the block.
LIMITED_REGION = 10000098
db.store_public_contracts(
    [contract(60 + i, 1_000_000.0) for i in range(8)], LIMITED_REGION)


class _LimitedResp:
    status_code = 420
    headers = {"X-ESI-Error-Limit-Remain": "0", "X-ESI-Error-Limit-Reset": "47"}


attempts = []


def _limited_items(contract_id):
    attempts.append(contract_id)
    err = requests.HTTPError("error limited")
    err.response = _LimitedResp()
    raise err


esi_client.fetch_public_contracts = lambda region_id: [
    contract(60 + i, 1_000_000.0) for i in range(8)]
esi_client.fetch_public_contract_items = _limited_items
result = public_contracts.sync_region(LIMITED_REGION, limit=50)

assert result["stopped_early"] == "error_limited", result
assert result["items_read"] == 0, result
assert result["more_to_read"] is True, (
    "a run cut short must report more to read, whatever the budget said")
print(f"   stopped_early={result['stopped_early']!r}, "
      f"more_to_read={result['more_to_read']}")
# Nothing may be stamped as read: those contracts were never looked at.
still = [c["contract_id"] for c in db.public_contracts_needing_items(
    LIMITED_REGION, public_contracts.BLUEPRINT_VOLUME_CEILING, limit=100)]
assert len(still) == 8, (
    f"{8 - len(still)} contract(s) were stamped despite never being read")
print(f"   all {len(still)} contracts still pending, none wrongly stamped")

print("=" * 72)
print("13. The error budget is read from ESI's own headers")
print("=" * 72)
# Guessing the budget is pointless when every response states it. The
# headers on an ERROR response are the ones that matter, since a stream
# of 404s is how the budget gets spent.
esi_client._ERROR_BUDGET.update(
    {"remain": None, "reset_in": None, "observed_at": None})


class _Headers:
    def __init__(self, remain, reset_in):
        self.headers = {"X-ESI-Error-Limit-Remain": str(remain),
                        "X-ESI-Error-Limit-Reset": str(reset_in)}


esi_client.note_error_budget(_Headers(90, 55))
budget = esi_client.error_budget()
assert budget["remain"] == 90, budget
assert budget["low"] is False, budget
print(f"   90 left of the window -> low={budget['low']}")

esi_client.note_error_budget(_Headers(4, 12))
budget = esi_client.error_budget()
assert budget["remain"] == 4, budget
assert budget["low"] is True, (
    "4 errors left must count as low, or the scan has no warning before the "
    "block lands")
assert budget["seconds_until_reset"] is not None
assert budget["seconds_until_reset"] <= 12, budget
print(f"   4 left -> low={budget['low']}, "
      f"reset in {budget['seconds_until_reset']:.0f}s")

# A malformed header must not break a working request.
class _Junk:
    headers = {"X-ESI-Error-Limit-Remain": "not a number"}


esi_client.note_error_budget(_Junk())
print("   a malformed header is ignored rather than raising")

# AND THE HEADERS ON A FAILING RESPONSE ARE THE ONES THAT MATTER.
# A burst of 404s is precisely how the budget drains, so reading the
# headers only after raise_for_status would leave the app blind to the
# draining and the stop would never fire. The first version of this case
# called note_error_budget directly and so proved nothing about the real
# request path -- a revert that moved the call after raise_for_status
# broke no test at all. This goes through fetch_public_contract_items.
import requests as _requests

esi_client._ERROR_BUDGET.update(
    {"remain": None, "reset_in": None, "observed_at": None})


class _ErrResp:
    status_code = 404
    headers = {"X-ESI-Error-Limit-Remain": "7", "X-ESI-Error-Limit-Reset": "33"}

    def raise_for_status(self):
        err = _requests.HTTPError("404 for test")
        err.response = self
        raise err

    def json(self):
        return []


_saved_get = esi_client.requests.get
esi_client.requests.get = lambda url, **kwargs: _ErrResp()
try:
    _REAL_FETCH_ITEMS(12345)
except _requests.HTTPError:
    pass
finally:
    esi_client.requests.get = _saved_get

budget = esi_client.error_budget()
assert budget["remain"] == 7, (
    f"a 404's budget headers were not recorded (remain={budget['remain']}) -- "
    "so a run burning the window through 404s would never notice")
assert budget["low"] is True, budget
print(f"   a 404 response recorded remain={budget['remain']}, "
      f"low={budget['low']}")

print("=" * 72)
print("14. A nearly-spent budget stops the scan before the block")
print("=" * 72)
NEARLY = 10000097
db.store_public_contracts(
    [contract(70 + i, 1_000_000.0) for i in range(6)], NEARLY)
esi_client.fetch_public_contracts = lambda region_id: [
    contract(70 + i, 1_000_000.0) for i in range(6)]


def _ok_but_draining(contract_id):
    # Succeeds, but the window is nearly spent -- which happens when
    # something ELSE in the app has been erroring.
    esi_client.note_error_budget(_Headers(2, 30))
    return [item(1, BP, runs=1)]


esi_client.fetch_public_contract_items = _ok_but_draining
result = public_contracts.sync_region(NEARLY, limit=50)
assert result["stopped_early"] == "error_budget_low", result
assert result["items_read"] < 6, (
    f"the scan read all {result['items_read']} despite 2 errors left in the "
    "window -- it should stop rather than risk blocking the whole app")
assert result["items_read"] >= 1, (
    "the scan discarded a fetch it had already paid for. Checking the budget "
    "BEFORE storing the result in hand throws away work and the budget it "
    "cost, which is the one outcome with no upside")
assert result["error_budget_remain"] == 2, result
print(f"   read {result['items_read']} of 6 then stopped: "
      f"{result['stopped_early']!r}, {result['error_budget_remain']} left")
print("   work already done is kept, so resuming costs nothing extra")

print("")
print("ALL PUBLIC CONTRACT CASES PASSED")
