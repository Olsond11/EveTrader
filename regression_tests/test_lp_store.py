"""
Ranking loyalty-point store offers by ISK per LP.

The maintainer, 2026-11-26: "I have enough points to buy more of these, but I have
no way to compare which would be more profitable overall."

THE METRIC IS ISK PER LP. Margin ranks by how efficiently ISK is used,
and ISK is not the scarce thing here -- loyalty points are. A high-margin
item costing 50,000 LP can be a far worse use of a balance than a
thin-margin one costing 3,000. The tests below are mostly about that
distinction, and about refusing to rank what can't honestly be ranked.

ESI does NOT publish how many runs a blueprint offer's copy grants, nor
its ME, and neither does the most complete third-party source. So those
come from the user's own blueprint_acquisition_costs record, and an
offer without one is listed as unrankable -- never assumed to be a
1-run copy, which would be the difference between a good buy and a bad
one.
"""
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
CORP = 1000125

# Two blueprint offers plus one that isn't a blueprint at all.
CHEAP_BP, RICH_BP, NOT_A_BP = 100, 110, 120
CHEAP_PRODUCT, RICH_PRODUCT = 300, 310
MATERIAL = 400

conn = db.get_connection()
for tid, name in [(CHEAP_BP, "Cheap Blueprint"), (RICH_BP, "Rich Blueprint"),
                  (NOT_A_BP, "Some Implant"), (CHEAP_PRODUCT, "Cheap Ship"),
                  (RICH_PRODUCT, "Rich Ship"), (MATERIAL, "Tritanium")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (tid, name))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', ?, 0)", (JITA, SYS))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (?, 'Main', 1, 1, ?)", (CHAR, time.time()))
for bp, product in ((CHEAP_BP, CHEAP_PRODUCT), (RICH_BP, RICH_PRODUCT)):
    conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
                 "product_type_id, quantity, probability) VALUES (?, 1, ?, 1, NULL)", (bp, product))
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
                 "material_type_id, quantity) VALUES (?, 1, ?, 100)", (bp, MATERIAL))
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) "
             "VALUES (?, 'manufacturing', 0.0, ?)", (SYS, time.time()))
conn.commit()
conn.close()

test_support.block_market_prices({MATERIAL: 5.0})

import station_trading as st
WARM_CACHE = {"Jita": {
    MATERIAL: {"liquid": True, "sell": [{"price": 5.0, "location_id": JITA, "volume_remain": 9999999}], "buy": []},
    CHEAP_PRODUCT: {"liquid": True, "sell": [{"price": 2_000_000.0, "location_id": JITA, "volume_remain": 999}], "buy": []},
    RICH_PRODUCT: {"liquid": True, "sell": [{"price": 60_000_000.0, "location_id": JITA, "volume_remain": 999}], "buy": []},
}}


# TRADED HISTORY FOR THE FIXTURE ITEMS.
#
# The cases below this point were written before ranked rows were
# grouped by whether the item actually sells, so they assume demand is
# not consulted. It now is: an item with no stored history lands in the
# "not checked" group and no longer counts toward "something here beats
# your LP rate". Stubbing a volume keeps those cases testing what they
# were written to test; the grouping itself is asserted in its own case
# at the end, where the three outcomes are set deliberately.
import standing_orders

# Captured before anything stubs them. daily_volume DELEGATES to
# daily_volume_detail, so stubbing the detail function silently changes
# the older one too -- which is the point of there being one
# implementation, and the reason the real pair has to be put back before
# they can be tested.
_REAL_DAILY_VOLUME = standing_orders.daily_volume
_REAL_DAILY_VOLUME_DETAIL = standing_orders.daily_volume_detail

standing_orders.daily_volume_detail = (
    lambda region_id, type_id, **kw: {"volume": 1_000.0, "checked": True,
                                      "days": 30})


def _warm_cache():
    return WARM_CACHE


def _boom():
    raise AssertionError("market data was touched when it shouldn't have been")


st.peek_full_hub_caches = _warm_cache

import esi_client
OFFERS = [
    # Thin margin, but very cheap in LP.
    {"offer_id": 1, "type_id": CHEAP_BP, "quantity": 1, "lp_cost": 1_000,
     "isk_cost": 100_000, "required_items": []},
    # Far more profit per purchase, but 50x the LP.
    {"offer_id": 2, "type_id": RICH_BP, "quantity": 1, "lp_cost": 50_000,
     "isk_cost": 1_000_000, "required_items": []},
    # Not a blueprint -- counted, not listed.
    {"offer_id": 3, "type_id": NOT_A_BP, "quantity": 1, "lp_cost": 500,
     "isk_cost": 0, "required_items": []},
]
esi_client.fetch_loyalty_store_offers = lambda corporation_id: OFFERS

import lp_store

# Both blueprints are buildable, but only one OFFER has its runs
# recorded. Runs are stored per OFFER, not per blueprint, because a
# store sells the same blueprint several times over at different LP
# prices granting different run counts (the maintainer, 2026-11-26).
db.set_lp_offer_runs(CORP, 1, CHEAP_BP, runs_per_copy=1, material_efficiency=0)

print("=" * 72)
print("1. An offer with no recorded runs is listed, never guessed at")
print("=" * 72)
import industry_calculator as _ic_fees
import market_universe as _mu_fees
_at_hub, _fee_asked_for = _ic_fees.get_sell_fee_rate, []
_ic_fees.get_sell_fee_rate = lambda location_id=None: _fee_asked_for.append(location_id) or _at_hub(location_id)
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
_ic_fees.get_sell_fee_rate = _at_hub
assert _fee_asked_for == [_mu_fees.HUB_STATIONS["Jita"]], ("sold at Jita, so Jita's broker fee", _fee_asked_for)
# The implant is NOT skipped any more. A non-blueprint offer is bought
# and sold on as-is, which is a route in its own right -- and in a real
# loyalty store it is most of the catalogue. It has no sell price in
# this fixture's cache, so it lands in unrankable WITH THAT REASON,
# which is the honest outcome: "I could not price this" rather than
# silently vanishing into a count.
# There is no "skipped" count any more (2026-12-16). It only ever held
# offers that cost no LP, and those are now ranked per turn-in item
# instead of discarded -- see lp_store._price_required_items. A count
# that cannot be anything but zero is worse than no count: it reads like
# a check that passed.
assert "skipped" not in out, (
    "the skipped count was removed when zero-LP offers became rankable; "
    "a caller still reading it would see a reassuring 0 for a store whose "
    "offers were ranked by a different denominator entirely")
assert out["cost_units"] == ["LP"], (
    f"this fixture's store is paid in points: {out.get('cost_units')}")
implant = next(u for u in out["unrankable"] if u["offer_id"] == 3)
assert "market data" in implant["reason"] or "sell" in implant["reason"], (
    f"the implant should say why it couldn't be priced: {implant['reason']}")
print(f"   the implant was costed, not skipped: {implant['reason']}")
unranked_ids = {u["offer_id"] for u in out["unrankable"]}
assert 2 in unranked_ids, (
    "the offer with no recorded runs must be listed as unrankable, not dropped "
    "and not assumed to be 1 run")
reason = next(u["reason"] for u in out["unrankable"] if u["offer_id"] == 2)
assert "recorded for this offer" in reason, reason
print(f"   unrankable: {reason}")
assert [r["offer_id"] for r in out["ranked"]] == [1], out["ranked"]


print("=" * 72)
print("2. Ranking is by ISK per LP, not by profit")
print("=" * 72)
# Now record the expensive one too. It makes far MORE profit per
# purchase, and must still rank BELOW the cheap one, because each point
# spent on it buys less.
db.set_lp_offer_runs(CORP, 2, RICH_BP, runs_per_copy=1, material_efficiency=0)
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
ranked = {r["offer_id"]: r for r in out["ranked"]}
assert set(ranked) == {1, 2}, out
cheap, rich = ranked[1], ranked[2]
print(f"   cheap offer: profit {cheap['profit']:,.0f} over {cheap['lp_cost']:,} LP "
      f"-> {cheap['isk_per_lp']:,.0f} ISK/LP")
print(f"   rich  offer: profit {rich['profit']:,.0f} over {rich['lp_cost']:,} LP "
      f"-> {rich['isk_per_lp']:,.0f} ISK/LP")
assert rich["profit"] > cheap["profit"], (
    "fixture is wrong: the expensive offer must make more profit per purchase")
assert cheap["isk_per_lp"] > rich["isk_per_lp"], (
    "the cheap offer buys more ISK per point and must rank first")
assert out["ranked"][0]["offer_id"] == 1, (
    "ranked by raw profit instead of ISK per LP -- which is the whole point, "
    "since LP is what's scarce")
print("   ranked cheapest-per-point first, despite making less profit overall")


print("=" * 72)
print("3. Costs that can't be priced block a ranking, they don't vanish")
print("=" * 72)
# An offer demanding an item with no price would otherwise be ranked as
# if that part of its cost were free.
db.set_lp_offer_runs(CORP, 4, CHEAP_BP, runs_per_copy=1, material_efficiency=0)
esi_client.fetch_loyalty_store_offers = lambda corporation_id: [
    {"offer_id": 4, "type_id": CHEAP_BP, "quantity": 1, "lp_cost": 1_000,
     "isk_cost": 0, "required_items": [{"type_id": 999999, "quantity": 1}]},
]
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
assert not out["ranked"], "an offer with an unpriceable requirement was ranked anyway"
assert out["unrankable"], out
assert "can't be priced" in out["unrankable"][0]["reason"], out["unrankable"][0]
print(f"   {out['unrankable'][0]['reason']}")


print("=" * 72)
print("4. A cold shared snapshot falls back to live prices, it does not give up")
print("=" * 72)
# station_trading._STATION_HUB_CACHE is a module-level dict, so it lives
# in whichever PROCESS built it. The --lp diagnostic is a separate
# process and therefore always sees it empty, however many hub scans the
# running app has completed. An earlier version returned
# {"cache_cold": True} and ranked nothing, which from a command line
# meant telling the user to go and warm a cache that the command could
# never see -- advice that could not work however often it was followed.
import market_browser

live_calls = []


def _fake_order_book(type_id, hub_name):
    live_calls.append(type_id)
    if type_id in (CHEAP_PRODUCT, RICH_PRODUCT):
        return {"sell_orders": [{"price": 20_000_000.0, "location_id": JITA,
                                 "volume_remain": 50}]}
    return {"sell_orders": [{"price": 1_000.0, "location_id": JITA,
                             "volume_remain": 10_000}]}


market_browser.get_item_order_book = _fake_order_book
st.peek_full_hub_caches = lambda: None

esi_client.fetch_loyalty_store_offers = lambda corporation_id: [
    {"offer_id": 1, "type_id": CHEAP_BP, "quantity": 1, "lp_cost": 1_000,
     "isk_cost": 0, "required_items": []},
]
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
assert out["cache_cold"] is True, "a cold snapshot should still be reported"
assert out["ranked"], (
    "nothing was ranked with the snapshot cold -- the live fallback isn't "
    "wired, so this feature can never work from a separate process")
assert CHEAP_PRODUCT in live_calls, (
    f"the product's price was never fetched live (calls: {live_calls})")
assert MATERIAL in live_calls, (
    f"the material's price was never fetched live (calls: {live_calls})")
print(f"   snapshot cold, {len(live_calls)} live fetch(es), "
      f"{len(out['ranked'])} ranked at {out['ranked'][0]['isk_per_lp']:,.0f} ISK/LP")
assert out["ranked"][0]["isk_per_lp"] > 0, out["ranked"][0]

print("=" * 72)
print("5. A live price that can't be fetched is a stated reason, never zero")
print("=" * 72)
# The fallback has its own failure mode, and it must land in the same
# place a missing snapshot price does: named and unranked.


def _dead_order_book(type_id, hub_name):
    raise RuntimeError("ESI timed out")


market_browser.get_item_order_book = _dead_order_book
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
assert not out["ranked"], "an offer was ranked despite no obtainable price"
assert out["unrankable"], out
reason = out["unrankable"][0]["reason"]
assert "price" in reason.lower() or "fetch" in reason.lower(), reason
print(f"   {reason}")

print("=" * 72)
print("6. A failed corporation-list fetch raises; it never blanks the list")
print("=" * 72)
# The list of corporations with LP stores comes from Fuzzwork, because
# ESI has no endpoint for it. That makes it the one third-party
# dependency in this feature, so the failure modes matter more than the
# happy path: "the fetch failed" and "there are no corporations" must
# not collapse into the same answer, or a bad afternoon at that site
# would quietly empty a working list.


class _Resp:
    def __init__(self, payload=None, error=None):
        self._payload, self._error = payload, error

    def raise_for_status(self):
        if self._error:
            raise RuntimeError(self._error)

    def json(self):
        return self._payload


GOOD = [{"corporationID": 1000120, "Corporation": "Federation Navy"},
        {"corporationID": 1000125, "Corporation": "Caldari Navy"}]

lp_store.requests.get = lambda url, **kwargs: _Resp(payload=GOOD)
assert lp_store.sync_corporations() == 2
stored = db.list_lp_corporations()
assert {c["name"] for c in stored} == {"Federation Navy", "Caldari Navy"}, stored
print(f"   stored {len(stored)}: {', '.join(c['name'] for c in stored)}")

# A dead site must raise, NOT return 0 -- 0 looks like success to a
# caller that only checks the count, and would overwrite the two rows
# above with nothing.
lp_store.requests.get = lambda url, **kwargs: _Resp(error="503 from the site")
try:
    lp_store.sync_corporations()
except Exception as exc:
    print(f"   fetch failure raised: {exc}")
else:
    raise AssertionError("a failed fetch returned normally -- the caller can't tell")
assert len(db.list_lp_corporations()) == 2, (
    "a failed fetch destroyed the list it was supposed to refresh")
print("   the previously stored list survived the failure")

# An empty or unreadable payload is the same hazard wearing a 200.
lp_store.requests.get = lambda url, **kwargs: _Resp(payload=[])
try:
    lp_store.sync_corporations()
except ValueError as exc:
    print(f"   empty payload raised: {exc}")
else:
    raise AssertionError("an empty list was accepted as a successful refresh")

# One malformed entry shouldn't cost the rest.
lp_store.requests.get = lambda url, **kwargs: _Resp(
    payload=[{"corporationID": "not a number", "Corporation": "Broken"},
             {"Corporation": "No id at all"},
             {"corporationID": 1000121, "Corporation": "Sisters of EVE"}])
assert lp_store.sync_corporations() == 1
names = {c["name"] for c in db.list_lp_corporations()}
assert "Sisters of EVE" in names, names
assert "Broken" not in names and "No id at all" not in names, names
print("   two malformed entries dropped, the readable one kept")

print("=" * 72)
print("7. Two offers for the SAME blueprint are costed on their own run counts")
print("=" * 72)
# THE BUG THIS STORAGE KEY EXISTS TO PREVENT. Federation Navy sells the
# Comet blueprint at 30,000 and at 50,000 LP, and the two grant
# different numbers of runs (the maintainer, 2026-11-26: "They would have
# different run counts, some require other items to be turn in as well
# as LP"). The first draft read runs from blueprint_acquisition_costs,
# which is keyed by blueprint TYPE -- so it would have applied one
# offer's run count to both and produced a confident, wrong ranking.
# A wrong ranking is worse than no ranking: it looks exactly like a
# right one.
st.peek_full_hub_caches = _warm_cache
esi_client.fetch_loyalty_store_offers = lambda corporation_id: [
    {"offer_id": 21, "type_id": CHEAP_BP, "quantity": 1, "lp_cost": 30_000,
     "isk_cost": 0, "required_items": []},
    {"offer_id": 22, "type_id": CHEAP_BP, "quantity": 1, "lp_cost": 50_000,
     "isk_cost": 0, "required_items": []},
]
db.set_lp_offer_runs(CORP, 21, CHEAP_BP, runs_per_copy=1, material_efficiency=0)
db.set_lp_offer_runs(CORP, 22, CHEAP_BP, runs_per_copy=10, material_efficiency=0)
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
by_offer = {r["offer_id"]: r for r in out["ranked"]}
assert set(by_offer) == {21, 22}, out
assert by_offer[21]["runs_per_copy"] == 1, by_offer[21]
assert by_offer[22]["runs_per_copy"] == 10, by_offer[22]
assert by_offer[22]["units"] == 10 * by_offer[21]["units"], (
    "the 10-run offer must yield ten times the product of the 1-run offer; "
    f"got {by_offer[22]['units']} vs {by_offer[21]['units']}")
print(f"   offer 21: {by_offer[21]['runs_per_copy']:>2} run  -> "
      f"{by_offer[21]['units']:>3} unit(s), {by_offer[21]['isk_per_lp']:>8,.0f} ISK/LP")
print(f"   offer 22: {by_offer[22]['runs_per_copy']:>2} runs -> "
      f"{by_offer[22]['units']:>3} unit(s), {by_offer[22]['isk_per_lp']:>8,.0f} ISK/LP")

# And an unrecorded offer must NOT borrow a number from anywhere:
# neither from its sibling offer, nor from blueprint_acquisition_costs.
#
# THAT SECOND ONE IS WHY THIS BLOCK IS SHAPED LIKE THIS. A revert test
# showed that re-adding a fallback to db.get_blueprint_acquisition_cost
# broke NOTHING, because the fixtures above had stopped creating such a
# row -- so the fallback could have been reintroduced, resumed borrowing
# run counts across offers in the live app, and left the suite green.
# The row below exists purely so that mistake cannot pass again, and it
# deliberately carries a DIFFERENT run count from either offer, so
# borrowing it would be visible rather than coincidentally right.
db.set_blueprint_acquisition_cost(CHEAP_BP, lp_cost=1, isk_cost=1,
                                  runs_per_copy=7, material_efficiency=0)
db.delete_lp_offer_runs(CORP, 22)
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
assert [r["offer_id"] for r in out["ranked"]] == [21], out["ranked"]
assert [u["offer_id"] for u in out["unrankable"]] == [22], out["unrankable"]
assert by_offer[21]["runs_per_copy"] == 1, (
    "offer 21 picked up the per-blueprint record's 7 runs instead of its own 1")
ranked_21 = next(r for r in out["ranked"] if r["offer_id"] == 21)
assert ranked_21["runs_per_copy"] == 1, (
    f"offer 21 was costed at {ranked_21['runs_per_copy']} runs -- it borrowed "
    "the per-blueprint acquisition record, which describes a copy the maintainer owns, "
    "not what this offer grants")
print("   with offer 22 unrecorded it goes unrankable -- it borrows neither "
      "offer 21's runs")
print("   nor the per-blueprint acquisition record's 7")
db.set_lp_offer_runs(CORP, 22, CHEAP_BP, runs_per_copy=10, material_efficiency=0)

print("=" * 72)
print("8. describe_blueprint_offers reports the offers without pricing anything")
print("=" * 72)
# A question about the store must not depend on a warm market cache or
# spend ESI calls on order books, so any pricing attempt here raises.
st.peek_full_hub_caches = _boom
esi_client.fetch_loyalty_store_offers = lambda corporation_id: [
    {"offer_id": 31, "type_id": CHEAP_BP, "quantity": 1, "lp_cost": 30_000,
     "isk_cost": 5_000_000, "required_items": []},
    {"offer_id": 32, "type_id": CHEAP_BP, "quantity": 1, "lp_cost": 50_000,
     "isk_cost": 9_000_000,
     "required_items": [{"type_id": MATERIAL, "quantity": 20}]},
    {"offer_id": 33, "type_id": NOT_A_BP, "quantity": 1, "lp_cost": 1_000,
     "isk_cost": 0, "required_items": []},
]
db.delete_lp_offer_runs(CORP, 32)
db.set_lp_offer_runs(CORP, 31, CHEAP_BP, runs_per_copy=1, material_efficiency=0)
rows = lp_store.describe_blueprint_offers(CORP)
assert len(rows) == 2, f"expected the 2 blueprint offers, got {len(rows)}: {rows}"
assert all(r["type_id"] == CHEAP_BP for r in rows), rows
assert [r["lp_cost"] for r in rows] == [30_000, 50_000], (
    "offers for one blueprint must come back adjacent and in LP order, or the "
    "difference between them isn't readable")
assert rows[1]["required_items"][0]["name"] == "Tritanium", rows[1]
assert rows[0]["recorded_runs"] == 1, rows[0]
assert rows[1]["recorded_runs"] is None, (
    "an offer with no runs recorded must report None, never a borrowed or "
    "defaulted figure")
assert not any("isk_per_lp" in r or "profit" in r for r in rows), (
    "describe_blueprint_offers priced something -- it must not")
print(f"   2 offers for {rows[0]['name']}: "
      f"{rows[0]['lp_cost']:,} LP and {rows[1]['lp_cost']:,} LP")
print(f"   the dearer one also demands "
      f"{rows[1]['required_items'][0]['quantity']} x "
      f"{rows[1]['required_items'][0]['name']}")
print(f"   runs recorded: offer 31 -> {rows[0]['recorded_runs']}, "
      f"offer 32 -> {rows[1]['recorded_runs']}")
print("   the implant was left out, and nothing was priced")

print("=" * 72)
print("9. The breakdown reconciles exactly to the ranked figure")
print("=" * 72)
# --lp-why exists because the first live run returned a loss on every
# offer, and one number per row cannot distinguish a bad deal from a
# pricing bug. An explanation that doesn't add up to the figure it
# explains is worse than none: it would make a wrong ranking look
# audited. So the components are asserted to reconcile, not merely to
# be present.
st.peek_full_hub_caches = _warm_cache
esi_client.fetch_loyalty_store_offers = lambda corporation_id: [
    {"offer_id": 41, "type_id": CHEAP_BP, "quantity": 1, "lp_cost": 10_000,
     "isk_cost": 250_000,
     "required_items": [{"type_id": MATERIAL, "quantity": 40}]},
]
db.set_lp_offer_runs(CORP, 41, CHEAP_BP, runs_per_copy=2, material_efficiency=0)
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
assert len(out["ranked"]) == 1, out
row = out["ranked"][0]
b = row["breakdown"]

parts = (b["material_cost"] + b["install_cost"] + b["isk_cost"]
         + b["required_cost"])
assert abs(parts - b["total_cost"]) < 0.01, (
    f"the cost components sum to {parts:,.2f} but total_cost says "
    f"{b['total_cost']:,.2f} -- the breakdown is missing a cost the ranking "
    "charged, so --lp-why would understate why an offer looks bad")
print(f"   costs: materials {b['material_cost']:,.2f} + install "
      f"{b['install_cost']:,.2f} + store ISK {b['isk_cost']:,.2f} + turn-ins "
      f"{b['required_cost']:,.2f}")
print(f"          = {b['total_cost']:,.2f}")

assert abs(b["revenue"] - b["sell_price"] * b["units"]) < 0.01, b
assert abs(b["net_revenue"] - b["revenue"] * (1 - b["sell_fee_rate"])) < 0.01, b
assert abs((b["net_revenue"] - b["total_cost"]) - row["profit"]) < 0.01, (
    f"net revenue {b['net_revenue']:,.2f} less cost {b['total_cost']:,.2f} is "
    f"{b['net_revenue'] - b['total_cost']:,.2f}, but profit is reported as "
    f"{row['profit']:,.2f}")
assert abs(row["profit"] / row["lp_cost"] - row["isk_per_lp"]) < 0.000001, row
print(f"   revenue {b['net_revenue']:,.2f} - cost {b['total_cost']:,.2f} "
      f"= profit {row['profit']:,.2f}")
print(f"   profit / {row['lp_cost']:,} LP = {row['isk_per_lp']:,.2f} ISK/LP")

# The turn-in cost must be a real charge, not a decorative field: this
# offer demands 40 units of a material priced at 5.00 in the fixture.
assert b["required_cost"] > 0, (
    "the 40 units this offer demands were costed at nothing")
assert abs(b["required_cost"] - 40 * 5.0) < 0.01, b["required_cost"]
print(f"   the 40 turned-in units cost {b['required_cost']:,.2f}, "
      "charged against the offer")

# Runs must scale the output, so the breakdown's units follow them.
assert b["units"] == 2, (
    f"a 2-run copy should yield 2 units here, breakdown says {b['units']}")
print(f"   2 runs -> {b['units']} units at {b['sell_price']:,.2f} each")

# A MULTI-COPY OFFER. The maintainer's real store has offers at qty 5 (the
# railgun and smartbomb blueprints) and one at qty 50 (the clone
# mapper), so quantity is not a corner case here -- it is most of the
# list. A revert test showed that dropping the "* copies" from the
# breakdown's material cost broke nothing, because every fixture above
# used quantity 1. An offer granting 5 copies would then have reported
# one copy's materials against five copies' revenue, which overstates
# profit -- the dangerous direction.
esi_client.fetch_loyalty_store_offers = lambda corporation_id: [
    {"offer_id": 42, "type_id": CHEAP_BP, "quantity": 5, "lp_cost": 10_000,
     "isk_cost": 0, "required_items": []},
]
db.set_lp_offer_runs(CORP, 42, CHEAP_BP, runs_per_copy=2, material_efficiency=0)
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
multi = out["ranked"][0]
mb = multi["breakdown"]
assert mb["units"] == 2 * 5, (
    f"5 copies of a 2-run blueprint is 10 units, breakdown says {mb['units']}")
# One copy's materials were 1,000.00 in the single-copy case above, so
# five copies must be five times that -- asserted as a ratio against
# this same fixture rather than a hardcoded number, so a fixture price
# change can't quietly turn this into a tautology.
assert abs(mb["material_cost"] - b["material_cost"] * 5) < 0.01, (
    f"5 copies cost {mb['material_cost']:,.2f} in materials but one copy "
    f"costs {b['material_cost']:,.2f} -- the breakdown isn't scaling by "
    "copies, so a qty-5 offer reports one copy's cost against five "
    "copies' revenue")
assert abs(mb["install_cost"] - b["install_cost"] * 5) < 0.01, mb
parts = (mb["material_cost"] + mb["install_cost"] + mb["isk_cost"]
         + mb["required_cost"])
assert abs(parts - mb["total_cost"]) < 0.01, (parts, mb["total_cost"])
assert abs((mb["net_revenue"] - mb["total_cost"]) - multi["profit"]) < 0.01, mb
print(f"   qty 5 x 2 runs -> {mb['units']} units, materials "
      f"{mb['material_cost']:,.2f} (5x the single-copy {b['material_cost']:,.2f})")

print("=" * 72)
print("10. An offer is ranked on the BETTER of building and reselling")
print("=" * 72)
# The maintainer, 2026-11-26: "If these are not profitable to build, they are
# profitable to sell. They can only be sold with contracts though."
# A copy that loses money through the furnace may still be worth more
# than it cost, because a buyer with better rigs and skills clears a
# margin this account cannot. So the offer's value is the better of the
# two exits, and the chosen one has to be NAMED -- an ISK/LP figure that
# silently switched basis between rows would be unreadable.
import public_contracts

# A deliberately miserable build: the product barely sells for more than
# the store charges in ISK, so building is a loss.
esi_client.fetch_loyalty_store_offers = lambda corporation_id: [
    {"offer_id": 51, "type_id": CHEAP_BP, "quantity": 1, "lp_cost": 10_000,
     "isk_cost": 1_900_000, "required_items": []},
]
db.set_lp_offer_runs(CORP, 51, CHEAP_BP, runs_per_copy=1, material_efficiency=0)

# No contract observations yet.
public_contracts.estimate_copy_price = lambda type_id, runs, region_id=None: None
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
row = out["ranked"][0]
assert row["route"] == "build it", row["route"]
assert row["resale_price"] is None, row
assert row["resale_isk_per_lp"] is None, (
    "with nothing observed, resale must stay None -- a zero would read as "
    "'the copy is worthless' when the truth is 'nobody has looked'")
build_only = row["isk_per_lp"]
print(f"   nothing observed: route '{row['route']}', "
      f"{build_only:,.2f} ISK/LP from building")

# Now a copy is seen on contract for well above the build margin.
public_contracts.estimate_copy_price = lambda type_id, runs, region_id=None: {
    "price": 5_000_000.0, "observations": 3, "low": 5_000_000.0,
    "high": 6_500_000.0, "median": 5_500_000.0, "runs": runs,
    "broker_fee_excluded": True, "contract_ids": [1, 2, 3]}
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
row = out["ranked"][0]
assert row["route"] == "sell the copy", (
    f"route stayed '{row['route']}' even though reselling pays more")
# 5,000,000 proceeds less the 1,900,000 the store charges = 3,100,000.
assert abs(row["resale_profit"] - 3_100_000.0) < 0.01, row["resale_profit"]
assert abs(row["isk_per_lp"] - 310.0) < 0.01, row["isk_per_lp"]
assert row["isk_per_lp"] > build_only, row
assert row["build_isk_per_lp"] == build_only, (
    "the build figure must survive alongside the resale one, or there is no "
    "way to see what reselling is being compared against")
print(f"   copy seen at {row['resale_price']:,.0f} "
      f"({row['resale_observations']} asks, spread "
      f"{row['resale_spread'][0]:,.0f}-{row['resale_spread'][1]:,.0f})")
print(f"   route '{row['route']}': {row['isk_per_lp']:,.2f} ISK/LP, "
      f"against {row['build_isk_per_lp']:,.2f} from building")

# And the reverse: a cheap copy must NOT drag a good build down.
public_contracts.estimate_copy_price = lambda type_id, runs, region_id=None: {
    "price": 1.0, "observations": 1, "low": 1.0, "high": 1.0, "median": 1.0,
    "runs": runs, "broker_fee_excluded": True, "contract_ids": [9]}
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
row = out["ranked"][0]
assert row["route"] == "build it", (
    "a 1 ISK contract observation overrode a better build -- the ranking "
    "must take the BETTER route, not the most recently computed one")
assert abs(row["isk_per_lp"] - build_only) < 0.01, row["isk_per_lp"]
print(f"   a 1 ISK ask does not override the build: route '{row['route']}'")

# A MULTI-COPY RESALE. The maintainer's store has offers at qty 5 and one at qty
# 50, so this is the common case, not the edge. A revert test showed
# that dropping "* copies" from the resale proceeds broke nothing,
# because this case's offer grants one copy -- which would have valued
# fifty saleable copies as one and buried the best offer in the list.
public_contracts.estimate_copy_price = lambda type_id, runs, region_id=None: {
    "price": 5_000_000.0, "observations": 3, "low": 5_000_000.0,
    "high": 6_500_000.0, "median": 5_500_000.0, "runs": runs,
    "broker_fee_excluded": True, "contract_ids": [1, 2, 3]}
esi_client.fetch_loyalty_store_offers = lambda corporation_id: [
    {"offer_id": 52, "type_id": CHEAP_BP, "quantity": 5, "lp_cost": 10_000,
     "isk_cost": 1_900_000, "required_items": []},
]
db.set_lp_offer_runs(CORP, 52, CHEAP_BP, runs_per_copy=1, material_efficiency=0)
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
multi = out["ranked"][0]
# 5 copies x 5,000,000 = 25,000,000, less the 1,900,000 the store charges.
assert abs(multi["resale_profit"] - 23_100_000.0) < 0.01, (
    f"5 copies at 5,000,000 each less 1,900,000 is 23,100,000, got "
    f"{multi['resale_profit']:,.2f} -- the resale side isn't scaling by the "
    "number of copies the offer grants")
assert multi["route"] == "sell the copy", multi["route"]
print(f"   qty 5 resale: {multi['resale_profit']:,.0f} profit "
      f"({multi['isk_per_lp']:,.2f} ISK/LP), 5x a single copy's proceeds")

# The broker fee omission has to be declared, not assumed away.
assert multi["breakdown"]["resale_broker_fee_excluded"] is True, multi["breakdown"]
print("   the unmodelled contract broker fee is flagged on the breakdown")

print("=" * 72)
print("11. Every offer is judged against the configured LP value")
print("=" * 72)
# WHY THIS EXISTS. The first live run of --lp put a Vexor Navy Issue
# offer at the top on 39 ISK/LP, positive and best-of-five, and that
# read as a win. The maintainer, 2026-11-26: "Treat 1LP as 1000isk for
# conversion" -- so 39 ISK/LP is about 4% of what he says a point is
# worth, and the top of the list was in fact a bad buy.
#
# Ranking answers "which of these is least bad". Only a benchmark
# answers "is any of them worth doing", and that is the actual
# question. Without it a sorted list quietly implies its own first row
# is worth buying.
db.set_lp_isk_rate(1000.0)
public_contracts.estimate_copy_price = lambda type_id, runs, region_id=None: None
st.peek_full_hub_caches = _warm_cache

# 2,000,000 revenue on a 1-run copy for 1,000 LP: comfortably over the
# 1,000 ISK/LP bar.
esi_client.fetch_loyalty_store_offers = lambda corporation_id: [
    {"offer_id": 61, "type_id": CHEAP_BP, "quantity": 1, "lp_cost": 1_000,
     "isk_cost": 0, "required_items": []},
]
db.set_lp_offer_runs(CORP, 61, CHEAP_BP, runs_per_copy=1, material_efficiency=0)
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
good = out["ranked"][0]
assert out["lp_isk_rate"] == 1000.0, out["lp_isk_rate"]
assert good["beats_unit_rate"] is True, (
    f"{good['isk_per_lp']:,.0f} ISK/LP should clear the 1,000 bar")
assert out["any_beats_rate"] is True, out
print(f"   {good['isk_per_lp']:,.0f} ISK/LP against a 1,000 bar -> "
      f"beats_unit_rate {good['beats_unit_rate']}")

# The same offer at 100x the LP cost: still profitable, still top of its
# own list, and now a bad buy.
esi_client.fetch_loyalty_store_offers = lambda corporation_id: [
    {"offer_id": 62, "type_id": CHEAP_BP, "quantity": 1, "lp_cost": 100_000,
     "isk_cost": 0, "required_items": []},
]
db.set_lp_offer_runs(CORP, 62, CHEAP_BP, runs_per_copy=1, material_efficiency=0)
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
bad = out["ranked"][0]
assert bad["profit"] > 0, "fixture is wrong: this offer should still be ISK-positive"
assert bad["beats_unit_rate"] is False, (
    f"{bad['isk_per_lp']:,.2f} ISK/LP must NOT clear a 1,000 bar -- this is "
    "exactly the row that looked like a win on the live run")
assert out["any_beats_rate"] is False, out
assert bad["isk_per_unit_vs_rate"] < 0, bad
print(f"   same build at 100x the LP cost: {bad['isk_per_lp']:,.2f} ISK/LP, "
      f"profit {bad['profit']:,.0f} but beats_unit_rate {bad['beats_unit_rate']}")
print("   profitable in ISK and still a bad use of points -- which is the "
      "whole point of the bar")

# Changing the rate re-judges without re-pricing: the bar is a setting,
# not a property of the offer.
db.set_lp_isk_rate(10.0)
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
assert out["ranked"][0]["beats_unit_rate"] is True, (
    "lowering the bar to 10 ISK/LP must change the verdict -- if it doesn't, "
    "the comparison is hardcoded rather than read from the setting")
print(f"   bar lowered to 10 -> beats_unit_rate "
      f"{out['ranked'][0]['beats_unit_rate']}")
db.set_lp_isk_rate(1000.0)

# The bar applies to the RESALE route too, or an offer could clear it on
# a basis that was never compared.
public_contracts.estimate_copy_price = lambda type_id, runs, region_id=None: {
    "price": 500_000_000.0, "observations": 2, "low": 500_000_000.0,
    "high": 600_000_000.0, "median": 550_000_000.0, "runs": runs,
    "broker_fee_excluded": True, "contract_ids": [1]}
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
row = out["ranked"][0]
assert row["route"] == "sell the copy", row["route"]
assert row["beats_unit_rate"] is True, (
    f"a 500M resale over 100,000 LP is 5,000 ISK/LP and must clear the bar; "
    f"got {row['isk_per_lp']:,.0f} with beats_unit_rate {row['beats_unit_rate']}")
print(f"   resale route judged on the same bar: {row['isk_per_lp']:,.0f} "
      f"ISK/LP, beats_unit_rate {row['beats_unit_rate']}")

print("=" * 72)
print("12. The scan reports candidates left, not contracts in the region")
print("=" * 72)
# "35,285 contracts, 797 read" reads as 34,000 still to go, when almost
# all of them are ships and minerals this scan will never open. The
# number that decides whether to run it again is how many CANDIDATES
# remain.
import public_contracts as _pc

status = db.public_contract_scan_status(
    9999, volume_ceiling=_pc.BLUEPRINT_VOLUME_CEILING)
assert status["candidates_remaining"] == 0, status
assert status["contracts"] == 0, status
print(f"   an unscanned region reports {status['candidates_remaining']} "
      "candidates remaining")

db.store_public_contracts([
    {"contract_id": 9001, "type": "item_exchange", "price": 1_000_000.0,
     "volume": 0.01, "date_issued": "2026-11-20T00:00:00Z",
     "date_expired": "2026-12-20T00:00:00Z", "start_location_id": JITA},
    {"contract_id": 9002, "type": "item_exchange", "price": 1_000_000.0,
     "volume": 5_000.0, "date_issued": "2026-11-20T00:00:00Z",
     "date_expired": "2026-12-20T00:00:00Z", "start_location_id": JITA},
], 9999)
status = db.public_contract_scan_status(
    9999, volume_ceiling=_pc.BLUEPRINT_VOLUME_CEILING)
assert status["contracts"] == 2, status
assert status["candidates_remaining"] == 1, (
    f"two contracts stored, one of them a 5,000 m3 ship -- candidates should "
    f"be 1, got {status['candidates_remaining']}")
print(f"   2 contracts stored, 1 of them blueprint-sized -> "
      f"{status['candidates_remaining']} candidate remaining")
print(f"   (the total of {status['contracts']} is still reported, just not as "
      "the work left)")

print("=" * 72)
print("15. A non-blueprint offer is bought and sold on -- the third route")
print("=" * 72)
# THE MOST IMPORTANT OMISSION THIS FEATURE HAD. 300 of Federation Navy's
# ~320 offers are not blueprints, and in a loyalty store those are
# usually where the good ISK per LP is, because nothing has to be built.
# Ranking only the blueprints meant ranking the worst corner of the
# store and presenting the winner as the store's best offer.
AMMO = 500
conn = db.get_connection()
conn.execute("INSERT OR REPLACE INTO items (type_id, name) VALUES (?, ?)",
             (AMMO, "Federation Navy Antimatter Charge M"))
conn.commit()
conn.close()

AMMO_CACHE = {"Jita": dict(WARM_CACHE["Jita"])}
AMMO_CACHE["Jita"][AMMO] = {
    "liquid": True,
    "sell": [{"price": 1_000.0, "location_id": JITA, "volume_remain": 500_000}],
    "buy": []}
st.peek_full_hub_caches = lambda: AMMO_CACHE

esi_client.fetch_loyalty_store_offers = lambda corporation_id: [
    {"offer_id": 81, "type_id": AMMO, "quantity": 5_000, "lp_cost": 1_000,
     "isk_cost": 500_000, "required_items": []},
]
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
assert len(out["ranked"]) == 1, out
row = out["ranked"][0]
assert row["route"] == "sell it on", row["route"]
assert row["units"] == 5_000, (
    f"the offer grants 5,000 units; the row says {row['units']} -- quantity "
    "matters more here than anywhere else, because stores sell charges in lots")
b = row["breakdown"]
assert abs(b["revenue"] - 5_000 * 1_000.0) < 0.01, b["revenue"]
# No build: a bought-and-resold item has no materials and no job fee,
# and reporting a figure there would be inventing a cost.
assert b["material_cost"] == 0.0 and b["install_cost"] == 0.0, b
assert row["build_cost"] is None and row["runs_per_copy"] is None, (
    "a non-blueprint has no build cost and no run count; reporting 0 for "
    "those would read as 'free to build' rather than 'does not apply'")
expected = 5_000 * 1_000.0 * (1 - b["sell_fee_rate"]) - 500_000
assert abs(row["profit"] - expected) < 0.01, (row["profit"], expected)
assert abs(row["isk_per_lp"] - row["profit"] / 1_000) < 0.01, row
print(f"   5,000 units at 1,000 each, less fees and the 500,000 ISK cost")
print(f"   -> profit {row['profit']:,.0f} over 1,000 LP "
      f"= {row['isk_per_lp']:,.0f} ISK/LP, route {row['route']!r}")
assert row["beats_unit_rate"] is True, (
    f"{row['isk_per_lp']:,.0f} ISK/LP must clear the 1,000 bar")
print(f"   and it clears the 1,000 ISK/LP bar: {row['beats_unit_rate']}")

print("=" * 72)
print("16. How long the lot would take to sell is reported, not guessed at")
print("=" * 72)
# Pricing 5,000 rounds at the single cheapest ask is arithmetic nobody
# can act on. The traded volume comes back beside the figure so the lot
# can be judged -- but the profit is NOT silently discounted for
# slippage, because a guess at slippage is a worse number than an
# honest one with a caveat attached.
# daily_volume_DETAIL is what lp_store calls, because it preserves the
# difference between "measured at zero" and "never measured". Stubbing
# the older daily_volume left this case silently reading the module-wide
# stub instead of its own figure.
standing_orders.daily_volume_detail = (
    lambda region_id, type_id, **kw: {"volume": 2_500.0, "checked": True,
                                      "days": 30})
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
row = out["ranked"][0]
assert row["daily_volume"] == 2_500.0, row
assert abs(row["days_of_volume"] - 2.0) < 0.001, (
    f"5,000 units against 2,500/day is 2 days; got {row['days_of_volume']}")
print(f"   5,000 units against {row['daily_volume']:,.0f}/day "
      f"-> {row['days_of_volume']:.1f} days of volume")

# No history is "unknown", never a flattering default.
standing_orders.daily_volume_detail = (
    lambda region_id, type_id, **kw: {"volume": None, "checked": False,
                                      "days": 0})
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
row = out["ranked"][0]
assert row["daily_volume"] is None and row["days_of_volume"] is None, (
    "an item with no traded history reported a volume anyway -- which is "
    "exactly the case where assuming one flatters it most")
print("   no history -> days_of_volume None, not a guess")
# Put the trading stub back: the cases after this one predate the
# liquidity grouping and assume demand is not what decides their
# outcome.
standing_orders.daily_volume_detail = (
    lambda region_id, type_id, **kw: {"volume": 1_000.0, "checked": True,
                                      "days": 30})

print("=" * 72)
print("17. All three routes rank against each other on one scale")
print("=" * 72)
# An ISK/LP column that silently changed basis between rows would be
# unreadable, so the three routes have to be comparable and the chosen
# one named on every row.
public_contracts.estimate_copy_price = lambda type_id, runs, region_id=None: {
    "price": 40_000_000.0, "observations": 4, "low": 40_000_000.0,
    "high": 44_000_000.0, "median": 41_000_000.0, "runs": runs,
    "broker_fee_excluded": True, "contract_ids": [1]}
standing_orders.daily_volume_detail = (
    lambda region_id, type_id, **kw: {"volume": 10_000.0, "checked": True,
                                      "days": 30})
esi_client.fetch_loyalty_store_offers = lambda corporation_id: [
    {"offer_id": 91, "type_id": AMMO, "quantity": 5_000, "lp_cost": 1_000,
     "isk_cost": 500_000, "required_items": []},
    {"offer_id": 92, "type_id": CHEAP_BP, "quantity": 1, "lp_cost": 1_000,
     "isk_cost": 0, "required_items": []},
]
db.set_lp_offer_runs(CORP, 92, CHEAP_BP, runs_per_copy=1, material_efficiency=0)
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
assert len(out["ranked"]) == 2, out
routes = {r["offer_id"]: r["route"] for r in out["ranked"]}
assert routes[91] == "sell it on", routes
assert routes[92] in ("build it", "sell the copy"), routes
# Sorted by the single ISK/LP scale, best first, whatever route produced it.
values = [r["isk_per_lp"] for r in out["ranked"]]
assert values == sorted(values, reverse=True), values
print(f"   offer 91 ({routes[91]}): "
      f"{next(r for r in out['ranked'] if r['offer_id'] == 91)['isk_per_lp']:,.0f} ISK/LP")
print(f"   offer 92 ({routes[92]}): "
      f"{next(r for r in out['ranked'] if r['offer_id'] == 92)['isk_per_lp']:,.0f} ISK/LP")
print("   both on one ISK/LP scale, sorted best first, each naming its route")

# The benchmark must be PRESENT on every row, not merely consistent.
# Comparing key sets alone passed when the stamp was removed entirely,
# because then neither row had it -- equality is satisfied by two rows
# that are both wrong.
for r in out["ranked"]:
    assert "lp_isk_rate" in r, (
        f"offer {r['offer_id']} ({r['route']}) carries no lp_isk_rate, so "
        "nothing can tell what its ISK/LP was judged against")
    assert r["lp_isk_rate"] == db.get_lp_isk_rate(), (
        f"offer {r['offer_id']} was judged against {r['lp_isk_rate']}, not "
        f"the configured {db.get_lp_isk_rate()}")
print(f"   every row states the bar it was judged against "
      f"({out['ranked'][0]['lp_isk_rate']:,.0f} ISK/LP)")

# Every row carries the same keys, whichever route made it.
keys = [set(r) for r in out["ranked"]]
assert keys[0] == keys[1], (
    "rows from different routes have different shapes -- a caller would have "
    "to know which route produced a row before it could read it:\n"
    f"only in one: {keys[0] ^ keys[1]}")
print("   and every row has the same shape regardless of route")

print("=" * 72)
print("18. An unpriceable turn-in blocks the direct route too")
print("=" * 72)
# The blueprint routes already refused to rank an offer whose turn-in
# items could not be priced. The direct route needed the same rule and
# had no test for it: a revert that deleted the check broke nothing,
# because no direct-route fixture demanded anything. An offer whose true
# cost is partly unknown must not be ranked as if that part were free --
# and on this route the unknown part is pure cost, so ignoring it
# OVERSTATES profit.
esi_client.fetch_loyalty_store_offers = lambda corporation_id: [
    {"offer_id": 101, "type_id": AMMO, "quantity": 5_000, "lp_cost": 1_000,
     "isk_cost": 0,
     "required_items": [{"type_id": 888888, "quantity": 3}]},
]
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
assert not out["ranked"], (
    "an offer demanding an unpriceable item was ranked anyway -- its profit "
    "is overstated by whatever those items are worth")
assert out["unrankable"], out
reason = out["unrankable"][0]["reason"]
assert "can't be priced" in reason, reason
print(f"   {reason}")

# And a turn-in that CAN be priced is charged, not waved through.
esi_client.fetch_loyalty_store_offers = lambda corporation_id: [
    {"offer_id": 102, "type_id": AMMO, "quantity": 5_000, "lp_cost": 1_000,
     "isk_cost": 0,
     "required_items": [{"type_id": MATERIAL, "quantity": 1_000}]},
]
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
row = out["ranked"][0]
# MATERIAL is 5.00 in the fixture cache, so 1,000 of them cost 5,000.
assert abs(row["breakdown"]["required_cost"] - 5_000.0) < 0.01, (
    f"the 1,000 turned-in units were costed at "
    f"{row['breakdown']['required_cost']:,.2f}, not 5,000")
assert abs(row["profit"] - (row["breakdown"]["net_revenue"] - 5_000.0)) < 0.01, row
print(f"   a priceable turn-in of 1,000 units cost "
      f"{row['breakdown']['required_cost']:,.0f} and was charged against it")

print("=" * 72)
print("19. Offers nobody buys sink, and ignorance is not evidence")
print("=" * 72)
# The maintainer, 2026-11-29: "A lot of these are ranked high, but they have
# virtually no sales history, I'm guessing they are mostly not used
# often and so they don't sell."
#
# He is right, and flagging was not enough. ISK per LP comes from the
# cheapest SELL ORDER, which exists whether or not anybody ever buys at
# it -- so the offers that look best are disproportionately the ones
# nobody wants, and a note beside such a row does not stop it occupying
# the top of a list read downwards.
#
# NOTHING IS HIDDEN AND NOTHING IS RE-SCORED. Only the grouping changes,
# and the group is stated.
TRADED, DEAD, UNCHECKED = 600, 610, 620
conn = db.get_connection()
for tid, name in [(TRADED, "Busy Charge"), (DEAD, "Unwanted Charge"),
                  (UNCHECKED, "Unmeasured Charge")]:
    conn.execute("INSERT OR REPLACE INTO items (type_id, name) VALUES (?, ?)",
                 (tid, name))
conn.commit()
conn.close()

LIQ_CACHE = {"Jita": dict(WARM_CACHE["Jita"])}
for tid in (TRADED, DEAD, UNCHECKED):
    LIQ_CACHE["Jita"][tid] = {
        "liquid": True,
        "sell": [{"price": 1_000.0, "location_id": JITA,
                  "volume_remain": 500_000}], "buy": []}
st.peek_full_hub_caches = lambda: LIQ_CACHE

VOLUMES = {
    # Recorded sales. Worth acting on.
    TRADED: {"volume": 400.0, "checked": True, "days": 30},
    # Measured, and nothing moved. This is a FINDING: don't.
    DEAD: {"volume": None, "checked": True, "days": 0},
    # Never synced. The app has never asked, so this is ignorance.
    UNCHECKED: {"volume": None, "checked": False, "days": 0},
}
standing_orders.daily_volume_detail = (
    lambda region_id, type_id, **kw: VOLUMES.get(
        type_id, {"volume": 1_000.0, "checked": True, "days": 30}))

# The dead and unchecked offers are given the BEST ISK/LP of the three,
# so a ranking that ignored demand would put them on top. That is the
# whole point: if they ranked badly anyway, this case would pass without
# the grouping doing anything.
esi_client.fetch_loyalty_store_offers = lambda corporation_id: [
    {"offer_id": 111, "type_id": TRADED, "quantity": 1_000, "lp_cost": 10_000,
     "isk_cost": 0, "required_items": []},
    {"offer_id": 112, "type_id": DEAD, "quantity": 5_000, "lp_cost": 10_000,
     "isk_cost": 0, "required_items": []},
    {"offer_id": 113, "type_id": UNCHECKED, "quantity": 3_000, "lp_cost": 10_000,
     "isk_cost": 0, "required_items": []},
]
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
by_id = {r["offer_id"]: r for r in out["ranked"]}
assert set(by_id) == {111, 112, 113}, (
    f"all three must still be listed -- nothing is hidden: {sorted(by_id)}")

assert by_id[112]["isk_per_lp"] > by_id[111]["isk_per_lp"], (
    "fixture is wrong: the unsellable offer must score HIGHER on ISK/LP, or "
    "this case passes whether or not the grouping works")
print(f"   on raw ISK/LP the unsellable offer wins: "
      f"{by_id[112]['isk_per_lp']:,.0f} vs {by_id[111]['isk_per_lp']:,.0f}")

assert by_id[111]["liquidity"] == "trades", by_id[111]["liquidity"]
assert by_id[112]["liquidity"] == "no recorded sales", by_id[112]["liquidity"]
assert by_id[113]["liquidity"] == "not checked", by_id[113]["liquidity"]

order = [r["offer_id"] for r in out["ranked"]]
assert order == [111, 113, 112], (
    f"expected trades, then not-checked, then no-recorded-sales; got {order}. "
    "Ignorance ranks above a measurement that says no, because it is worth "
    "investigating and the other is not")
print(f"   grouped order: {order} "
      "(trades -> not checked -> no recorded sales)")

# The ISK/LP figures themselves are untouched: this is a regrouping, not
# a re-scoring, and a silently adjusted number would be far worse than a
# reordered list.
assert by_id[112]["isk_per_lp"] > by_id[111]["isk_per_lp"], (
    "the unsellable offer's ISK/LP changed -- the grouping must not re-score "
    "anything, or the column stops meaning what it says")
print("   and the ISK/LP figures are unchanged -- regrouped, not re-scored")

print("=" * 72)
print("20. 'Something beats your LP rate' means something that SELLS")
print("=" * 72)
db.set_lp_isk_rate(1.0)   # everything clears a 1 ISK/LP bar
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
assert out["any_beats_rate"] is True, (
    "the traded offer clears the bar, so this is a plain yes")
print(f"   with a traded offer clearing it: any_beats_rate="
      f"{out['any_beats_rate']}")

# Now ONLY the unchecked offer exists. "Yes" would overstate what is
# known; "no" would overstate it the other way, since nobody has looked.
esi_client.fetch_loyalty_store_offers = lambda corporation_id: [
    {"offer_id": 113, "type_id": UNCHECKED, "quantity": 3_000, "lp_cost": 10_000,
     "isk_cost": 0, "required_items": []},
]
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
assert out["any_beats_rate"] is False, (
    "an offer whose item has never been checked must not count as a "
    "confirmed yes")
assert out["any_beats_rate_unverified"] is True, (
    "it clears the bar on paper, and saying nothing at all about that would "
    "overstate the negative -- nobody has looked")
print(f"   with only an unchecked offer: any_beats_rate="
      f"{out['any_beats_rate']}, unverified={out['any_beats_rate_unverified']}")

# And an offer measured as not selling is a plain no on both counts.
esi_client.fetch_loyalty_store_offers = lambda corporation_id: [
    {"offer_id": 112, "type_id": DEAD, "quantity": 5_000, "lp_cost": 10_000,
     "isk_cost": 0, "required_items": []},
]
out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
assert out["any_beats_rate"] is False and out["any_beats_rate_unverified"] is False, (
    f"a measured-dead offer is a no on both counts: {out['any_beats_rate']}, "
    f"{out['any_beats_rate_unverified']}")
print("   with only a measured-dead offer: both verdicts are no")
db.set_lp_isk_rate(1000.0)

print("=" * 72)
print("21. daily_volume still answers what it always did")
print("=" * 72)
# daily_volume_detail was added BENEATH daily_volume rather than beside
# it, so there is one implementation and the older callers -- the
# standing-order fill-time estimates -- cannot drift from it.
import market_history

standing_orders.daily_volume = _REAL_DAILY_VOLUME
standing_orders.daily_volume_detail = _REAL_DAILY_VOLUME_DETAIL

market_history.peek_history = lambda region_id, type_id, days=None: [
    {"volume": 1200}, {"volume": 1800}]
assert standing_orders.daily_volume(10000002, 1) == 100.0, (
    "3,000 units in a 30-day window is 100 a day. It traded on two of the "
    "days, and dividing by those two instead says 1,500")
detail = standing_orders.daily_volume_detail(10000002, 1)
assert detail == {"volume": 100.0, "checked": True, "days": 2}, detail
print(f"   daily_volume -> {standing_orders.daily_volume(10000002, 1)}, "
      f"detail -> {detail}")

market_history.peek_history = lambda region_id, type_id, days=None: None
assert standing_orders.daily_volume(10000002, 1) is None
assert standing_orders.daily_volume_detail(10000002, 1)["checked"] is False, (
    "never-synced must report checked=False; collapsing it to None is the "
    "distinction this whole change restores")
print("   never synced -> daily_volume None, checked False")

market_history.peek_history = lambda region_id, type_id, days=None: []
assert standing_orders.daily_volume(10000002, 1) is None
assert standing_orders.daily_volume_detail(10000002, 1)["checked"] is True, (
    "synced-but-empty must report checked=True -- 'we looked and it trades "
    "nothing' is a different fact from 'we never looked'")
print("   synced but empty -> daily_volume None, checked True")

print("")
print("ALL LP STORE CASES PASSED")
