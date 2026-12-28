"""
public_contracts.py -- what a blueprint COPY actually sells for.

The maintainer, 2026-11-26: "If these are not profitable to build, they are
profitable to sell. They can only be sold with contracts though."

He is right that copies are contract-only -- there is no market order
for a BPC -- and right that the two questions are different. But the
conclusion does not follow automatically, and it is worth being clear
about why this module exists rather than assuming the answer:

  A copy's worth to ANY builder is capped by that builder's own build
  margin on it. The maintainer's margin on a Vexor Navy Issue copy is about 18.8M
  against the 20M ISK plus 100,000 LP the store charges. A buyer with
  better structure rigs and skills clears more than he does, so a copy
  CAN fetch more than his own margin -- which is exactly why the resale
  price has to be observed rather than derived. Deriving it from his own
  costs would just reproduce the number that already says "don't build".

WHERE THE PRICES COME FROM. ESI's public contracts, which need no token
and no scope:

  * /contracts/public/{region_id}/ lists the region's contracts with
    price and volume, but NOT their contents.
  * /contracts/public/items/{contract_id}/ gives one contract's
    contents, and -- unlike the character-contracts items endpoint --
    publishes is_blueprint_copy, runs, material_efficiency and
    time_efficiency. Runs are not available anywhere else in ESI, which
    is why this endpoint is worth the trouble.

WHY THIS IS AFFORDABLE. A naive version reads items for every contract
in the region: tens of thousands of calls in a trade hub, per scan.
Two things cut that to a few hundred, once:

  1. VOLUME. A blueprint is 0.01 m3 and the region list publishes each
     contract's volume, so a contract whose entire volume is 0.01 holds
     exactly one blueprint. Filtering on volume costs nothing and throws
     away the ships, modules and minerals before a single items call is
     spent. It is a CANDIDATE filter only -- the items themselves still
     decide whether a contract holds a copy, because 0.01 m3 is not
     unique to blueprints and a blueprint may be an original.
  2. IMMUTABILITY. A contract's contents cannot change once created, so
     items_fetched_at makes the call a one-off per contract. The first
     scan is the expensive one; later scans only pay for contracts that
     have appeared since.

WHAT IS DELIBERATELY NOT MODELLED. The broker fee for listing a public
contract is not subtracted anywhere here. It is small against these
figures, but "small" is an argument for stating it rather than hiding
it, so estimate_copy_price reports it as a known omission instead of
quietly treating it as zero.
"""
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

import db
import esi_client
import market_universe as _market_universe

# Blueprints are 0.01 m3. The ceiling is set to exactly that rather than
# something generous: a contract of 0.02 holds two blueprints, and a
# two-item contract's price cannot be attributed to either of them, so
# including it would only waste a call on something that can never
# produce a usable observation.
BLUEPRINT_VOLUME_CEILING = 0.01

# How many items calls one scan will spend.
#
# Raised from 400 after the first real scan found 19,148 candidates
# waiting in The Forge: at 400 a run that is 2% of the job is not a
# budget, it is nineteen more runs. Blueprint trading in Jita is simply
# enormous and the candidate pool is far bigger than the few hundred
# this was sized for.
DEFAULT_SCAN_LIMIT = 2000

# Items calls run concurrently. Serial fetching was the real limit --
# 19,148 round trips one at a time is half an hour of waiting whatever
# the budget is set to. Ten matches what price_materials already uses
# against ESI, so it is a tested load for this app rather than a number
# picked to look fast.
#
# The FETCHES are parallel; the database WRITES are not. Results are
# written on the main thread as they arrive, because SQLite connections
# are not shareable across threads and concurrent writers invite
# "database is locked" on exactly the long job that must not fail.
SCAN_WORKERS = 10

# ESI blocks EVERY endpoint with HTTP 420 once 100 errors accumulate in
# a 60-second window. A scan that asks about contracts which have since
# been accepted generates 404s, 404s are errors, and the first large run
# of this scanner earned a 420 that stopped the loyalty-store lookups
# too. Two defences, in order of importance:
#
#   1. Don't generate the errors. public_contracts_needing_items now
#      only offers contracts present in the latest listing, so a
#      vanished contract is never asked about. This removes the cause.
#   2. Stop when the budget runs low anyway. Contracts can still be
#      accepted between the listing and the fetch, and a 420 from
#      somewhere else in the app is just as blocking, so the scan checks
#      the budget and stops cleanly instead of making it worse.
ERROR_BUDGET_STOP = 25

# Hub name to region id. Taken from market_universe rather than written
# out again: this module had its own identical copy, which is two
# definitions of one fact and exactly the kind of duplication that goes
# wrong silently when one of them is updated.
REGION_IDS = _market_universe.HUBS

THE_FORGE = REGION_IDS["Jita"]


def sync_region(region_id, limit=DEFAULT_SCAN_LIMIT, progress=None):
    """
    Refresh one region's public contract list, then read the contents of
    up to `limit` blueprint-sized contracts whose contents are unknown.

    Returns a dict of counts. Deliberately returns rather than prints,
    and takes an optional `progress` callback, so the same function
    serves a CLI that wants a running commentary and a test that wants
    neither.

    The list refresh is NOT optional and NOT limited: it is a handful of
    paged calls, it is what discovers new contracts, and skipping it
    would leave the scan working from a stale candidate set.
    """
    contracts = esi_client.fetch_public_contracts(region_id)
    stored = db.store_public_contracts(contracts, region_id)
    if progress:
        progress(f"{len(contracts):,} contracts in the region list")

    pending = db.public_contracts_needing_items(
        region_id, BLUEPRINT_VOLUME_CEILING, limit=limit)
    if progress:
        progress(f"{len(pending):,} blueprint-sized contract(s) to read"
                 f" (limit {limit:,})")

    read = 0
    gone = 0
    failed = 0
    copies = 0

    stopped_early = None

    def _fetch(contract_id):
        """Returns (contract_id, items, outcome). Never raises."""
        try:
            return contract_id, esi_client.fetch_public_contract_items(contract_id), "ok"
        except requests.HTTPError as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status == 404:
                # Finished or expired between the list and this call. An
                # ordinary race -- but it still SPENDS ESI's error
                # budget, which is why the candidate set is filtered to
                # live contracts rather than this being treated as free.
                return contract_id, None, "gone"
            if status in (420, 429):
                # Error limited. Every ESI endpoint is blocked now, so
                # continuing can only extend the block.
                return contract_id, None, "limited"
            return contract_id, None, "failed"
        except esi_client.EsiRateLimited:
            return contract_id, None, "limited"
        except requests.RequestException:
            return contract_id, None, "failed"

    with ThreadPoolExecutor(max_workers=SCAN_WORKERS) as pool:
        futures = [pool.submit(_fetch, r["contract_id"]) for r in pending]
        for done in as_completed(futures):
            contract_id, items, outcome = done.result()
            if outcome == "limited":
                # Cancel what hasn't started. Results already collected
                # are kept: they were paid for and the stamps that go
                # with them stop the next run paying again.
                stopped_early = "error_limited"
                for f in futures:
                    f.cancel()
                break
            if outcome == "gone":
                db.mark_public_contract_items_unavailable(contract_id)
                gone += 1
                continue
            if outcome == "failed":
                # Left UNSTAMPED so the next scan retries it, and counted
                # separately from "gone" so a scan that mostly failed
                # cannot be mistaken for one that mostly found nothing.
                failed += 1
                continue
            db.store_public_contract_items(contract_id, items)
            read += 1
            copies += sum(1 for i in items if i.get("is_blueprint_copy"))
            if progress and read % 250 == 0:
                progress(f"{read:,} read...")

            # Budget checked AFTER this result is stored, not before.
            # Checking first threw away a fetch that had already been
            # paid for -- and already spent whatever budget it cost --
            # which is the one outcome with no upside at all.
            if esi_client.error_budget()["low"]:
                stopped_early = "error_budget_low"
                for f in futures:
                    f.cancel()
                break

    budget = esi_client.error_budget()
    return {"listed": len(contracts), "stored": stored, "pending": len(pending),
            "items_read": read, "expired": gone, "failed": failed,
            "copies_found": copies,
            # A run cut short has more to read whatever the budget said,
            # so this must not be decided by the limit alone.
            "more_to_read": len(pending) >= limit or bool(stopped_early),
            "stopped_early": stopped_early,
            "error_budget_remain": budget["remain"],
            "error_budget_reset_in": budget["seconds_until_reset"]}


def estimate_copy_price(blueprint_type_id, runs, region_id=None):
    """
    What one copy of this blueprint, at this run count, is being asked
    for -- or None with a reason.

    THE FIGURE IS THE CHEAPEST COMPARABLE ASK, not an average. To sell,
    you have to be at least as attractive as the cheapest competing
    contract; an average would describe a price you cannot reliably get.
    The spread and the count come back alongside it so a single
    optimistic outlier is visible as exactly that rather than being
    presented as the market.

    Returns None when there is nothing comparable. That is a different
    statement from "it is worth nothing", and the caller must say so --
    an unscanned region and a copy nobody wants look identical from a
    zero.
    """
    observations = db.blueprint_copy_observations(
        blueprint_type_id, runs=runs, region_id=region_id)
    if not observations:
        return None
    prices = [o["price"] for o in observations]
    return {
        "price": prices[0],              # cheapest; the list is price-ordered
        "observations": len(prices),
        "low": prices[0],
        "high": prices[-1],
        "median": prices[len(prices) // 2],
        "runs": runs,
        "broker_fee_excluded": True,
        "contract_ids": [o["contract_id"] for o in observations[:5]],
    }
