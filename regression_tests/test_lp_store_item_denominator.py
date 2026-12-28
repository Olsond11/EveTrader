"""
A store that costs no loyalty points at all.

The maintainer, 2026-12-16: "Can you add 2026 Nexust FreeNet LP Store to the LP
tab?" -- Nexus FreeNet, corporation 1000513, the Winter Nexus event store
(8 Dec 2026 - 7 Jan 2027). Its offers cost ZERO LP: they are paid in ISK
and turn-in items, mostly Cryonic Components.

WHY THAT ISN'T A SMALL DETAIL. This tab's whole premise is that ISK is
not the scarce resource, so offers are ranked per point rather than by
margin. Zero LP broke that premise two ways at once: dividing by the LP
cost is a division by zero, and ranking by margin instead answers the
question the module docstring explicitly refuses to answer. Before this
change every one of the store's ~57 offers landed in the unrankable list
saying "the offer costs no LP, so ISK per LP is meaningless" -- true, and
useless.

The resolution is the original argument with a different scarce thing:
the Cryonic Component. So the denominator is NAMED (cost_unit) rather
than assumed to be LP, and travels on the row beside the figure it
produced.

TWO MISTAKES THIS FILE EXISTS TO CATCH, both of which produce numbers
that look perfectly reasonable:

1. CHARGING THE DENOMINATOR TWICE. If the component is subtracted as a
   cost AND divided by, the offer is penalised once for spending it and
   again for having spent it. Nothing subtracts the ISK value of loyalty
   points either -- that is what the benchmark is for.
2. FILLING IN isk_per_lp ANYWAY. A field named isk_per_lp holding ISK per
   Cryonic Component is a lie that every later reader inherits, and the
   number is plausible, so nothing would ever flag it.
"""
import sys
import tempfile
import time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA = 60003760
SYS = 30000142
CHAR = 1001
CORP = 1000513          # Nexus FreeNet

# Type ids: the two event components, a module the store sells, and a
# cheap extra turn-in that must stay a COST rather than become the
# denominator.
COMPONENT, RARE_COMPONENT = 98839, 98840
MODULE, SECOND_MODULE, THIRD_MODULE = 500, 501, 502
PRICELESS_TOKEN = 503
EXTRA = 504

NAMES = {COMPONENT: "Cryonic Component", RARE_COMPONENT: "True Cryonic Component",
         MODULE: "Nexus Module", SECOND_MODULE: "Nexus Module II",
         THIRD_MODULE: "Nexus Module III", PRICELESS_TOKEN: "Unlisted Token",
         EXTRA: "Scrap Plate"}

conn = db.get_connection()
for tid, name in NAMES.items():
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (tid, name))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', ?, 0)", (JITA, SYS))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (?, 'Main', 1, 1, ?)", (CHAR, time.time()))
conn.commit()
conn.close()

COMPONENT_PRICE = 5_000_000.0
EXTRA_PRICE = 1_000.0
MODULE_PRICE = 40_000_000.0

test_support.block_market_prices({COMPONENT: COMPONENT_PRICE,
                                  RARE_COMPONENT: COMPONENT_PRICE * 4,
                                  EXTRA: EXTRA_PRICE,
                                  MODULE: MODULE_PRICE})


def _book(price):
    return {"liquid": True, "volume_remain": 999,
            "sell": [{"price": price, "location_id": JITA, "volume_remain": 999}],
            "buy": []}


import station_trading as st
WARM_CACHE = {"Jita": {
    COMPONENT: _book(COMPONENT_PRICE),
    RARE_COMPONENT: _book(COMPONENT_PRICE * 4),
    EXTRA: _book(EXTRA_PRICE),
    MODULE: _book(MODULE_PRICE),
    SECOND_MODULE: _book(MODULE_PRICE),
    THIRD_MODULE: _book(MODULE_PRICE),
    # PRICELESS_TOKEN is deliberately absent: an event item with no
    # market yet, which is the normal state of a brand-new store.
}}
st.peek_full_hub_caches = lambda: WARM_CACHE

import standing_orders
standing_orders.daily_volume_detail = (
    lambda region_id, type_id, **kw: {"volume": 1_000.0, "checked": True,
                                      "days": 30})

import esi_client

# offer 1 -- the plain case: ISK + 3 components, nothing else.
# offer 2 -- two different turn-ins; the components dominate by value and
#            must be the denominator, with the scrap left as a cost.
# offer 3 -- ISK only. No scarce resource at all.
# offer 4 -- paid in an item with no market price.
# offer 5 -- an ordinary LP offer, to prove the LP path is untouched and
#            that two denominators never interleave in one ranking.
OFFERS = [
    {"offer_id": 1, "type_id": MODULE, "quantity": 1, "lp_cost": 0,
     "isk_cost": 1_000_000,
     "required_items": [{"type_id": COMPONENT, "quantity": 3}]},
    {"offer_id": 2, "type_id": SECOND_MODULE, "quantity": 1, "lp_cost": 0,
     "isk_cost": 0,
     "required_items": [{"type_id": COMPONENT, "quantity": 2},
                        {"type_id": EXTRA, "quantity": 10}]},
    {"offer_id": 3, "type_id": THIRD_MODULE, "quantity": 1, "lp_cost": 0,
     "isk_cost": 5_000_000, "required_items": []},
    {"offer_id": 4, "type_id": MODULE, "quantity": 1, "lp_cost": 0,
     "isk_cost": 0,
     "required_items": [{"type_id": PRICELESS_TOKEN, "quantity": 4}]},
    {"offer_id": 5, "type_id": MODULE, "quantity": 1, "lp_cost": 2_000,
     "isk_cost": 0,
     "required_items": [{"type_id": COMPONENT, "quantity": 1}]},
]
esi_client.fetch_loyalty_store_offers = lambda corporation_id: OFFERS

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


# TWO ITEMS THE LOCAL TABLE HAS NEVER HEARD OF, because that is what a
# brand-new event store is. The maintainer's first real run, 2026-12-17: "I am
# seeing type_id for a lot of items, which is not helpful" -- the top six
# rows read `type_id 98247`. Every other name in this app arrives as a
# side effect of OWNING something (the asset, order and blueprint syncs
# all name what they fetch); a store is the one place it reads about
# items it has never held.
UNNAMED_MODULE, UNNAMED_COMPONENT = 98247, 98841
OFFERS.append(
    {"offer_id": 6, "type_id": UNNAMED_MODULE, "quantity": 1, "lp_cost": 0,
     "isk_cost": 0,
     "required_items": [{"type_id": UNNAMED_COMPONENT, "quantity": 5}]})
WARM_CACHE["Jita"][UNNAMED_MODULE] = _book(MODULE_PRICE)
WARM_CACHE["Jita"][UNNAMED_COMPONENT] = _book(COMPONENT_PRICE)

import esi_client as _esi
named = {}


def _fake_names(type_ids):
    requested = sorted(int(t) for t in type_ids)
    named["requested"] = named.get("requested", []) + [requested]
    return [{"id": t, "category": "inventory_type",
             "name": {UNNAMED_MODULE: "Wightstorm Booster IV",
                      UNNAMED_COMPONENT: "Frigid Cryonic Component"}.get(t, f"item {t}")}
            for t in requested]


_esi.fetch_item_names = _fake_names
test_support.block_market_prices({COMPONENT: COMPONENT_PRICE,
                                  RARE_COMPONENT: COMPONENT_PRICE * 4,
                                  EXTRA: EXTRA_PRICE,
                                  MODULE: MODULE_PRICE,
                                  UNNAMED_MODULE: MODULE_PRICE,
                                  UNNAMED_COMPONENT: COMPONENT_PRICE})

out = lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
ranked = {r["offer_id"]: r for r in out["ranked"]}
unrankable = {u["offer_id"]: u for u in out["unrankable"]}

print("=" * 72)
print("1. A zero-LP offer is RANKED, by what it actually spends")
print("=" * 72)

check("the component offer is ranked, not discarded",
      1 in ranked,
      f"ranked={sorted(ranked)} unrankable={ {k: v['reason'] for k, v in unrankable.items()} }")

if 1 in ranked:
    row = ranked[1]
    unit = row["cost_unit"]
    check("its denominator is the Cryonic Component, named",
          unit["kind"] == lp_store.COST_UNIT_ITEM
          and unit["name"] == "Cryonic Component"
          and unit["type_id"] == COMPONENT,
          f"got {unit!r}")
    check("and its quantity is what the offer demands",
          unit["quantity"] == 3, f"got {unit!r}")
    check("isk_per_unit is profit divided by that quantity",
          abs(row["isk_per_unit"] - row["best_profit"] / 3) < 0.000001,
          f"{row['isk_per_unit']} vs {row['best_profit']}/3")
    print(f"      {row['best_profit']:,.0f} ISK over 3 components "
          f"= {row['isk_per_unit']:,.0f} per component")

print("=" * 72)
print("2. The denominator is NOT also charged as a cost")
print("=" * 72)

if 1 in ranked:
    row = ranked[1]
    breakdown = row["breakdown"]
    # The decisive arithmetic: profit is revenue net of fees, less the
    # ISK the store asks for, and NOTHING for the components.
    expected = breakdown["net_revenue"] - breakdown["isk_cost"]
    check("profit charges the ISK but not the components",
          abs(row["best_profit"] - expected) < 0.01,
          f"profit {row['best_profit']:,.2f} vs {expected:,.2f} -- a gap of "
          f"{row['best_profit'] - expected:,.2f} means the component was "
          "subtracted as well as divided by")
    check("required_cost excludes the denominator",
          abs(breakdown["required_cost"]) < 0.01,
          f"required_cost {breakdown['required_cost']:,.2f} -- the only "
          "required item here IS the denominator")
    # And the test has to be capable of failing: if the component were
    # worthless the check above would pass either way.
    check("the component is worth enough for that to be a real check",
          COMPONENT_PRICE * 3 > abs(expected) * 0.1,
          f"3 components are {COMPONENT_PRICE * 3:,.0f} against a profit of "
          f"{expected:,.0f} -- too small to discriminate")

print("=" * 72)
print("3. isk_per_lp stays EMPTY on a store that costs no points")
print("=" * 72)

if 1 in ranked:
    row = ranked[1]
    check("isk_per_lp is None, not the per-component figure",
          row["isk_per_lp"] is None,
          f"got {row['isk_per_lp']!r} -- a field named isk_per_lp holding ISK "
          "per Cryonic Component is a lie every later reader inherits")
    check("lp_cost is zero and says so",
          row["lp_cost"] == 0, f"got {row['lp_cost']!r}")
    check("the figure is still available, under its own name",
          row["isk_per_unit"] is not None, f"got {row!r}")

print("=" * 72)
print("4. With several turn-ins, the dominant one is the denominator")
print("=" * 72)

if 2 in ranked:
    row = ranked[2]
    unit = row["cost_unit"]
    check("the components are the denominator, not the scrap",
          unit["type_id"] == COMPONENT and unit["quantity"] == 2,
          f"got {unit!r} -- 2 components at {COMPONENT_PRICE:,.0f} outweigh "
          f"10 scrap at {EXTRA_PRICE:,.0f}")
    check("and the scrap is still charged as a cost",
          abs(row["breakdown"]["required_cost"] - EXTRA_PRICE * 10) < 1.0,
          f"required_cost {row['breakdown']['required_cost']:,.2f}, expected "
          f"{EXTRA_PRICE * 10:,.2f} -- an item that is not the denominator is "
          "an ordinary material")
else:
    check("offer 2 ranked", False, f"unrankable: {unrankable.get(2, {}).get('reason')}")

print("=" * 72)
print("5. An offer that spends nothing scarce is not ranked beside them")
print("=" * 72)

check("the ISK-only offer is unrankable",
      3 in unrankable and 3 not in ranked,
      f"ranked={sorted(ranked)}")
if 3 in unrankable:
    reason = unrankable[3]["reason"]
    check("and the reason says what it is",
          "ordinary market trade" in reason and "scarce" in reason,
          f"got {reason!r}")
    print(f"      {reason}")

print("=" * 72)
print("6. An unpriced turn-in blocks the BAR, not the ranking")
print("=" * 72)

# The whole point of an event store is that its items are new. Refusing
# to rank an offer because its component has no market yet would refuse
# exactly the store this was built for -- and an LP offer is ranked
# without knowing what an LP is worth, which is the same situation.
if 4 in ranked:
    row = ranked[4]
    check("it is ranked despite the unpriced token",
          row["cost_unit"]["type_id"] == PRICELESS_TOKEN
          and row["isk_per_unit"] is not None,
          f"got {row['cost_unit']!r}")
    check("but there is no benchmark to compare it against",
          row["unit_benchmark"] is None, f"got {row['unit_benchmark']!r}")
    check("and beats_unit_rate is None, not False",
          row["beats_unit_rate"] is None,
          f"got {row['beats_unit_rate']!r} -- False would say the offer failed "
          "a comparison that was never made")
else:
    check("offer 4 ranked", False,
          f"unrankable: {unrankable.get(4, {}).get('reason')}")

# Sold out is another matter (2026-12-27): what people have lately paid for one.
import datetime
import db as _db
import market_universe as _mu
_need = [{"type_id": PRICELESS_TOKEN, "quantity": 4}]
check("nobody has ever sold one, so it is named",
      lp_store._price_required_items(_need, "Jita", WARM_CACHE, None)[1:] == (0.0, [f"type_id {PRICELESS_TOKEN}"]))
_conn = _db.get_connection()
_yesterday = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)).date().isoformat()
_conn.execute("INSERT INTO market_history (region_id, type_id, date, average_price, highest_price, lowest_price, order_count, volume) "
              "VALUES (?, ?, ?, 1.0, 250.0, 1.0, 5, 50)", (_mu.HUBS["Jita"], PRICELESS_TOKEN, _yesterday))
_conn.commit()
check("sold out, it costs what it went for",
      lp_store._price_required_items(_need, "Jita", WARM_CACHE, None)[1:] == (1000.0, []))
_conn.execute("DELETE FROM market_history")
_conn.commit()
_conn.close()

print("=" * 72)
print("7. The bar for an item is what selling the item would fetch")
print("=" * 72)

if 1 in ranked:
    row = ranked[1]
    fee = row["breakdown"]["sell_fee_rate"]
    expected_bar = COMPONENT_PRICE * (1 - fee)
    check("the benchmark is the component's own net sale value",
          row["unit_benchmark"] is not None
          and abs(row["unit_benchmark"] - expected_bar) < 1.0,
          f"got {row['unit_benchmark']!r}, expected {expected_bar:,.2f}")
    check("beats_unit_rate compares against that, not the LP rate",
          row["beats_unit_rate"] is (row["isk_per_unit"] >= expected_bar),
          f"isk_per_unit {row['isk_per_unit']:,.0f} vs bar {expected_bar:,.0f}, "
          f"flag {row['beats_unit_rate']!r}")
    print(f"      spend a component here for {row['isk_per_unit']:,.0f}, "
          f"or sell it for {expected_bar:,.0f}")

print("=" * 72)
print("8. The LP path is untouched, and the two never interleave")
print("=" * 72)

if 5 in ranked:
    row = ranked[5]
    unit = row["cost_unit"]
    check("an LP offer still spends LP",
          unit["kind"] == lp_store.COST_UNIT_LP and unit["quantity"] == 2_000,
          f"got {unit!r}")
    check("its isk_per_lp is populated and equals isk_per_unit",
          row["isk_per_lp"] is not None
          and abs(row["isk_per_lp"] - row["isk_per_unit"]) < 0.000001,
          f"isk_per_lp={row['isk_per_lp']!r} isk_per_unit={row['isk_per_unit']!r}")
    check("its benchmark is the configured LP rate",
          row["unit_benchmark"] == out["lp_isk_rate"],
          f"got {row['unit_benchmark']!r} vs {out['lp_isk_rate']!r}")
    # THE REGRESSION THAT MATTERS: a turn-in item on an LP offer is a
    # cost, exactly as it always was. Promoting it to the denominator
    # would silently re-rank every ordinary store that asks for tags.
    check("a turn-in on an LP offer is a COST, not the denominator",
          abs(row["breakdown"]["required_cost"] - COMPONENT_PRICE) < 1.0,
          f"required_cost {row['breakdown']['required_cost']:,.2f}, expected "
          f"{COMPONENT_PRICE:,.2f} -- the component must stay a material when "
          "the offer also costs points")
else:
    check("offer 5 ranked", False,
          f"unrankable: {unrankable.get(5, {}).get('reason')}")

units_in_order = [r["cost_unit"]["name"] for r in out["ranked"]]
check("rows are grouped by what they spend",
      units_in_order == sorted(units_in_order, key=lambda n: (n,)),
      f"got {units_in_order} -- two offers paid in different resources are not "
      "comparable, and interleaving them claims they are")
check("the store reports every resource it is paid in",
      out["cost_units"] == sorted(set(units_in_order)),
      f"got {out.get('cost_units')!r} from rows {units_in_order}")
print(f"      cost_units: {out['cost_units']}")

print("=" * 72)
print("9. Items the app has never seen are NAMED, not printed as type ids")
print("=" * 72)

if 6 in ranked:
    row = ranked[6]
    check("the offered item got a real name",
          row["name"] == "Wightstorm Booster IV",
          f"got {row['name']!r} -- a ranked table reading 'type_id 98247' is "
          "right and unreadable, which is its own kind of wrong")
    check("and so did the turn-in it is ranked per",
          row["cost_unit"]["name"] == "Frigid Cryonic Component",
          f"got {row['cost_unit']!r} -- this one ends up in a column header "
          "and in the sentence about what the offer is worth per unit")
else:
    check("offer 6 ranked", False,
          f"unrankable: {unrankable.get(6, {}).get('reason')}")

# ONLY the missing ones, and only once. Ranking a 57-offer store should
# not re-post 57 ids to ESI every time somebody presses the button.
requested = named.get("requested", [])
check("exactly one names call was made",
      len(requested) == 1, f"calls: {requested!r}")
if requested:
    check("and it asked only for the ids the table lacked",
          set(requested[0]) == {UNNAMED_MODULE, UNNAMED_COMPONENT},
          f"asked for {requested[0]!r} -- the other items were already named, "
          "so including them is wasted error budget on every rank")

lp_store.evaluate_offers(CORP, "Jita", character_id=CHAR)
check("ranking the same store again asks for nothing",
      len(named.get("requested", [])) == 1,
      f"calls: {named.get('requested')!r} -- the names were stored the first "
      "time; asking again means they were not")

print()
if failures:
    print(f"{len(failures)} CASE(S) FAILED: {failures}")
    sys.exit(1)
print("ALL CASES PASSED")
