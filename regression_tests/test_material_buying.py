"""
Which components a buy order would save most on -- 2026-11-03.

The maintainer: "which manufacturing components I buy at the highest cost. My
plan is to set those as buy orders to try and get the cost down some."

THE RANKING IS THE FEATURE, and "highest cost" is the wrong one. What a
buy order saves is the spread, and what it saves over a month is the
spread times how much you actually get through. So the fixture is built
so the three plausible rankings disagree, and only one of them is
right:

  Pricey Part   expensive, wide spread, bought rarely
  Tight Part    the biggest spend by far, but almost no spread
  Bulk Part     middling price, decent spread, bought constantly <- answer
  Slow Part     wide spread, but fills slower than he consumes it

Rank by unit price and Pricey wins. Rank by total spend and Tight wins
-- a billion ISK of something with a ten-ISK spread. Rank by what a buy
order would actually save and Bulk wins, which is the only one of the
three that answers the question. Slow Part looks second best on saving
alone and is flagged, because an order that cannot keep up starves the
build it feeds.
"""
import tempfile
import time
from datetime import datetime, timedelta, timezone

import test_support
test_support.install_stubs()
test_support.block_location_lookups()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA, FORGE = 60003760, 10000002
BP, PRODUCT = 5001, 5002
PRICEY, BULK, SLOW, CHEAPSKATE, TIGHT, NOT_A_MATERIAL = (
    5101, 5102, 5103, 5104, 5106, 5105)

NAMES = {BP: "Widget Blueprint", PRODUCT: "Widget",
         PRICEY: "Pricey Part", BULK: "Bulk Part", SLOW: "Slow Part",
         CHEAPSKATE: "Well Bought Part", TIGHT: "Tight Part",
         NOT_A_MATERIAL: "Ship Hull"}

now = datetime.now(timezone.utc)
conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
for type_id, name in NAMES.items():
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
             "product_type_id, quantity) VALUES (?, 1, ?, 1)", (BP, PRODUCT))
# He OWNS this blueprint. Materials are scoped to blueprints he owns or
# has run jobs with -- a game-wide material list let a Kronos through.
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, "
             "added_at) VALUES (1001, 'Pilot Alpha', 1, 1, ?)", (time.time(),))
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
             "location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (8800, 1001, ?, ?, -1, 0, 0, -1)", (BP, JITA))
# Only these four are manufacturing inputs. The ship hull is not, and
# must not appear however much he spends on it.
for mat in (PRICEY, BULK, SLOW, CHEAPSKATE, TIGHT):
    conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, "
                 "activity_id, material_type_id, quantity) VALUES (?, 1, ?, 1)",
                 (BP, mat))

_txn = [0]


def bought(type_id, quantity, unit_price, days_ago=5):
    _txn[0] += 1
    conn.execute(
        "INSERT INTO transactions (transaction_id, date, type_id, quantity, "
        "unit_price, is_buy, location_id) VALUES (?,?,?,?,?,1,?)",
        (_txn[0], (now - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ"),
         type_id, quantity, unit_price, JITA))


#                  qty       paid     spend      bid     save/unit    SAVING
bought(PRICEY,      100, 1_000_000.0)  # 100M     900,000   99,999.99   10,000,000
bought(BULK,     300_000,     1_100.0) # 330M       1,000       99.99   29,997,000
bought(SLOW,       5_000,    10_000.0) #  50M       8,000    1,999.99    9,999,950
bought(TIGHT,    200_000,     5_000.0) #   1B       4,990        9.99    1,998,000
bought(CHEAPSKATE, 1_000,     1_000.0) #   1M       1,100  already good
bought(NOT_A_MATERIAL, 5, 500_000_000.0)   # 2.5B spend, not an input

# Daily history: BULK and PRICEY turn over fast, SLOW barely trades --
# which is what makes its tempting spread unreachable.
for day in range(30):
    date = (now - timedelta(days=day + 1)).strftime("%Y-%m-%d")
    for type_id, volume in ((PRICEY, 500), (BULK, 400_000), (SLOW, 20),
                            (CHEAPSKATE, 5_000)):
        conn.execute(
            "INSERT INTO market_history (region_id, type_id, date, average_price, "
            "highest_price, lowest_price, order_count, volume) VALUES (?,?,?,?,?,?,?,?)",
            (FORGE, type_id, date, 100.0, 110.0, 90.0, 20, volume))
for type_id in (PRICEY, BULK, SLOW, CHEAPSKATE, TIGHT):
    conn.execute("INSERT INTO market_history_sync (region_id, type_id, fetched_at) "
                 "VALUES (?,?,?)", (FORGE, type_id, time.time()))
conn.commit()
conn.close()

import station_trading
station_trading._verify_hub_station = lambda hub_name: None
station_trading.HUB_STATIONS = dict(station_trading.HUB_STATIONS, Jita=JITA)
BIDS = {PRICEY: 900_000.0, BULK: 1_000.0, SLOW: 8_000.0,
        CHEAPSKATE: 1_100.0, TIGHT: 4_990.0}
station_trading.get_or_build_full_hub_caches = lambda force_refresh=False: {"Jita": None}
station_trading._station_orders = lambda hub_cache, location_id: {
    type_id: {"buy": [{"price": price, "location_id": JITA}],
              "sell": [{"price": price * 1.2, "location_id": JITA}]}
    for type_id, price in BIDS.items()}

import material_buying

print("=" * 72)
print("1. Ranked by what it SAVES, not by what it costs")
print("=" * 72)

out = material_buying.buy_order_opportunities(
    "Jita", window_days=30, share=0.2, sync_history=False)
rows = {r["name"]: r for r in out["results"]}
order = [r["name"] for r in out["results"]]

assert "Ship Hull" not in rows, (
    "500M of ship hulls is not a manufacturing input and must not appear, "
    "however much it cost", order)
print("   the 500M of ship hulls is excluded -- not a manufacturing input")

# The three rankings disagree, which is the point of the fixture.
by_unit_price = max(rows.values(), key=lambda r: r["avg_unit_price"])["name"]
by_spend = max(rows.values(), key=lambda r: r["spend"])["name"]
assert by_unit_price == "Pricey Part", by_unit_price
assert by_spend == "Tight Part", by_spend
assert order[0] == "Bulk Part", (
    "all three rankings disagree here, and only the saving answers the "
    "question that was asked", order)
assert rows["Bulk Part"]["window_saving"] > rows["Tight Part"]["window_saving"] * 10, (
    "Tight Part is three times the spend and a fifteenth of the saving -- "
    "that gap is why spend is the wrong key",
    rows["Bulk Part"]["window_saving"], rows["Tight Part"]["window_saving"])
print(f"   by unit price : {by_unit_price}")
print(f"   by total spend: {by_spend}")
print(f"   by SAVING     : {order[0]} ({rows[order[0]]['window_saving']:,.0f} ISK)")

print("=" * 72)
print("2. The saving is paid price less the bid plus one tick")
print("=" * 72)

bulk = rows["Bulk Part"]
expected_target = 1_001.0       # the next price up that EVE accepts
assert abs(bulk["target_price"] - expected_target) < 1e-9, bulk
assert abs(bulk["saving_per_unit"] - (1_100.0 - expected_target)) < 1e-9, bulk
assert abs(bulk["window_saving"] - bulk["saving_per_unit"] * 300_000) < 0.01, bulk
print(f"   paid {bulk['avg_unit_price']:,.2f}, bid {bulk['best_bid']:,.2f}, "
      f"target {bulk['target_price']:,.2f} -> {bulk['window_saving']:,.0f} ISK")

print("=" * 72)
print("3. A saving you cannot reach in time is flagged, not sold to you")
print("=" * 72)

slow = rows["Slow Part"]
assert slow["window_saving"] > 9_000_000, (
    "the fixture is pointless unless this looks tempting", slow)
assert slow["stockout_risk"] is True, (
    "5,000 units at 20 traded a day, 20% of which is yours, is over a YEAR "
    "to fill -- against a material he gets through in 30 days. A buy order "
    "that slow starves the build it was meant to feed", slow)
print(f"   {slow['window_saving']:,.0f} ISK on paper, but fills in "
      f"{slow['fill_days']:,.0f}d against a 30d window -> flagged")

assert rows["Bulk Part"]["stockout_risk"] is False, rows["Bulk Part"]
print(f"   Bulk Part fills in {rows['Bulk Part']['fill_days']:.1f}d -> fine")

print("=" * 72)
print("4. Already buying well is SAID, not silently dropped")
print("=" * 72)

good = rows["Well Bought Part"]
assert good["saving_per_unit"] < 0, good
assert "already buying at or below" in good["reason"], (
    "an item with nothing to gain has to say so -- dropping it makes it "
    "indistinguishable from one that could not be measured", good)
print(f"   \"{good['reason']}\"")

print("=" * 72)
print("4b. A one-off purchase is not a buying pattern")
print("=" * 72)

# The maintainer's first live run put a single Kronos -- one unit, one purchase,
# 992,900,000 ISK -- third from the top on a 102M "saving". That is a
# ship he bought once, not a habit to put a standing order on.
once = db.get_connection()
once.execute("INSERT INTO items (type_id, name) VALUES (5107, 'Kronos')")
# Consumed by SOME blueprint in the game, but not one he owns -- which
# is exactly the Kronos case. The maintainer, 2026-11-03: "Kronos also isn't a
# build material, that is a finished product." It is a material to
# somebody; the game-wide rule could not tell the difference.
once.execute("INSERT INTO items (type_id, name) VALUES (5199, 'Someone Else BP')")
once.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
             "material_type_id, quantity) VALUES (5199, 1, 5107, 1)")
once.execute(
    "INSERT INTO transactions (transaction_id, date, type_id, quantity, "
    "unit_price, is_buy, location_id) VALUES (9500, ?, 5107, 1, 992900000.0, 1, ?)",
    ((now - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ"), JITA))
once.commit()
once.close()

out = material_buying.buy_order_opportunities(
    "Jita", window_days=30, share=0.2, sync_history=False)
rows = {r["name"]: r for r in out["results"]}
assert out["material_scope"] == "owned", out["material_scope"]
assert "Kronos" not in rows, (
    "a finished ship he bought to fly is a material to SOMEBODY's blueprint, "
    "which is why a game-wide material list cannot tell the difference. "
    "Scoping to blueprints he owns or has run can", sorted(rows))
print("   Kronos excluded: no blueprint he owns consumes one")

# ...and the one-off flag still works on something that IS his material.
solo = db.get_connection()
solo.execute("INSERT INTO items (type_id, name) VALUES (5108, 'Rare Part')")
solo.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
             "material_type_id, quantity) VALUES (?, 1, 5108, 1)", (BP,))
solo.execute(
    "INSERT INTO transactions (transaction_id, date, type_id, quantity, "
    "unit_price, is_buy, location_id) VALUES (9502, ?, 5108, 1, 900000000.0, 1, ?)",
    ((now - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ"), JITA))
solo.commit()
solo.close()
BIDS[5108] = 800_000_000.0
out = material_buying.buy_order_opportunities(
    "Jita", window_days=30, share=0.2, sync_history=False)
rows = {r["name"]: r for r in out["results"]}
rare = rows["Rare Part"]
assert rare["one_off"] is True and "bought once" in rare["reason"], (
    "a single purchase of a real material still ranks on saving and still "
    "must not be acted on", rare)
print(f"   Rare Part: {rare['window_saving']:,.0f} ISK on paper, flagged "
      f"\"{rare['reason']}\"")

# Bulk Part was bought once too in this fixture, so prove the flag
# tracks the COUNT rather than being set for everything.
more = db.get_connection()
more.execute(
    "INSERT INTO transactions (transaction_id, date, type_id, quantity, "
    "unit_price, is_buy, location_id) VALUES (9501, ?, ?, 1000, 1100.0, 1, ?)",
    ((now - timedelta(days=4)).strftime("%Y-%m-%dT%H:%M:%SZ"), BULK, JITA))
more.commit()
more.close()
out = material_buying.buy_order_opportunities(
    "Jita", window_days=30, share=0.2, sync_history=False)
rows = {r["name"]: r for r in out["results"]}
assert rows["Bulk Part"]["one_off"] is False, (
    "two purchases is a pattern", rows["Bulk Part"])
print("   Bulk Part, bought twice, is not flagged")

print("=" * 72)
print("5. Missing data is reported, never treated as zero opportunity")
print("=" * 72)


station_trading._station_orders = lambda hub_cache, location_id: {}
blind = material_buying.buy_order_opportunities(
    "Jita", window_days=30, share=0.2, sync_history=False)
assert blind["results"], "the materials are still there even with no order book"
assert all(r["reason"] and "nobody is bidding" in r["reason"]
           for r in blind["results"]), (
    "with no bids there is no target price and no saving -- that is an "
    "absence of information, not an absence of opportunity",
    [(r["name"], r["reason"]) for r in blind["results"]])
assert all(r["window_saving"] is None for r in blind["results"]), blind["results"]
print("   no order book -> every row says why, none of them claims 0 saving")

print("=" * 72)
print("6. With no blueprints at all, it falls back and SAYS it fell back")
print("=" * 72)

# A fresh database has no blueprints and no job history, so scoping to
# "what he builds with" would return nothing and the report would read
# "no opportunities" when it means "nothing is known yet". The fallback
# is the game-wide list -- which is the loose rule that let a Kronos
# through, so it has to announce itself rather than quietly apply.
import importlib

bare = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
bare.close()
real_path = db.DB_PATH
db.DB_PATH = bare.name
db.run_schema_migrations()
fresh = db.get_connection()
fresh.execute("INSERT INTO items (type_id, name) VALUES (?, 'Bulk Part')", (BULK,))
fresh.execute("INSERT INTO items (type_id, name) VALUES (?, 'Widget Blueprint')", (BP,))
fresh.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
              "material_type_id, quantity) VALUES (?, 1, ?, 1)", (BP, BULK))
fresh.execute(
    "INSERT INTO transactions (transaction_id, date, type_id, quantity, "
    "unit_price, is_buy, location_id) VALUES (1, ?, ?, 100000, 1100.0, 1, ?)",
    ((now - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ"), BULK, JITA))
fresh.commit()
fresh.close()

out = material_buying.buy_order_opportunities(
    "Jita", window_days=30, share=0.2, sync_history=False)
assert out["material_scope"] == "sde", (
    "with nothing owned and nothing built, the scope has to report that it "
    "widened -- otherwise the report silently uses the rule that produced "
    "the Kronos row", out["material_scope"])
assert out["results"], (
    "and it must still return something: an empty report reads as 'nothing "
    "to save' when it means 'nothing is known yet'")
print(f"   no blueprints -> scope '{out['material_scope']}', "
      f"{len(out['results'])} row(s), flagged for the caller to disclose")

db.DB_PATH = real_path

print("=" * 72)
print("7. Build it instead -- the case the shopping list cannot raise")
print("=" * 72)

# The maintainer, 2026-11-03, on a 250mm Railgun I he pays 160,112 for against an
# 11,250 bid: "Would this be an instance where it would be better to
# build those T1 modules myself? I know the shopping list is supposed
# to factor that into build cost."
#
# It does -- but industry_calculator.substitution only swaps a material
# for its ingredients when he ALREADY OWNS the blueprint. So the app
# could never say the thing this situation calls for: buy the
# blueprint, it repays itself in a week.
db.DB_PATH = real_path

import industry_calculator as ic

RAILGUN, RAILGUN_BP, MINERAL = 5201, 5202, 5203
bld = db.get_connection()
for type_id, name in ((RAILGUN, "250mm Railgun I"),
                      (RAILGUN_BP, "250mm Railgun I Blueprint"),
                      (MINERAL, "Tritanium")):
    bld.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
# A blueprint he does NOT own, producing the module from one mineral.
bld.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
            "product_type_id, quantity) VALUES (?, 1, ?, 1)", (RAILGUN_BP, RAILGUN))
bld.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
            "material_type_id, quantity) VALUES (?, 1, ?, 1000)", (RAILGUN_BP, MINERAL))
# ...and it IS one of his materials, consumed by the blueprint he owns.
bld.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
            "material_type_id, quantity) VALUES (?, 1, ?, 1)", (BP, RAILGUN))
bld.execute(
    "INSERT INTO transactions (transaction_id, date, type_id, quantity, "
    "unit_price, is_buy, location_id) VALUES (9600, ?, ?, 100, 160112.0, 1, ?)",
    ((now - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ"), RAILGUN, JITA))
bld.execute(
    "INSERT INTO transactions (transaction_id, date, type_id, quantity, "
    "unit_price, is_buy, location_id) VALUES (9601, ?, ?, 100, 160112.0, 1, ?)",
    ((now - timedelta(days=4)).strftime("%Y-%m-%dT%H:%M:%SZ"), RAILGUN, JITA))
bld.commit()
bld.close()

# 1,000 Tritanium at 12 ISK = 12,000 to build, against 160,112 paid.
ic.get_material_requirements = lambda bp_id, runs, me, **kw: (
    [{"type_id": MINERAL, "quantity": 1000 * runs}] if bp_id == RAILGUN_BP else [])
# The stub RECORDS its kwargs. Pricing the build from stock he already
# holds would call building from owned minerals a saving, when it is
# just spending the minerals -- and a lambda swallowing **kw cannot
# tell you that flag was dropped.
_price_calls = []


def _recording_price_materials(requirements, hub_name, **kw):
    _price_calls.append(kw)
    return [], sum(r["quantity"] * 12.0 for r in requirements)


ic.price_materials = _recording_price_materials
ic.get_adjusted_prices = lambda force_refresh=False: {RAILGUN_BP: 2_000_000.0}

rows = [{"type_id": RAILGUN, "name": "250mm Railgun I", "quantity": 200,
         "avg_unit_price": 160112.0}]
material_buying.build_instead_of_buy("Jita", rows, window_days=30)
r = rows[0]

assert r["buildable"] is True and r["owns_blueprint"] is False, r
assert abs(r["build_cost_per_unit"] - 12_000.0) < 0.01, r
assert abs(r["build_saving_per_unit"] - (160112.0 - 12000.0)) < 0.01, r
# 200 units x 148,112 saved = 29,622,400 over 30 days -> 987,413/day.
# A 2,000,000 blueprint repays in about 2 days.
assert _price_calls and _price_calls[0].get("ignore_holdings") is True, (
    "the build has to be costed at REPLACEMENT price. Building from minerals "
    "he happens to own is not a saving, it is spending the minerals -- and "
    "it would overstate every row here", _price_calls)
assert r["payback_days"] is not None and r["payback_days"] < 5, (
    "the whole point is the blueprint paying for itself -- at this spread it "
    "is days, and that is the sentence the shopping list cannot say", r)
print(f"   pays {r['avg_unit_price']:,.0f}, builds for "
      f"{r['build_cost_per_unit']:,.0f} -> saves "
      f"{r['build_window_saving']:,.0f} over 30d")
print(f"   blueprint {r['blueprint_price']:,.0f} pays back in "
      f"{r['payback_days']:.1f}d")

# An owned blueprint is the shopping list's job, not this one's.
owned_row = [{"type_id": RAILGUN, "name": "250mm Railgun I", "quantity": 200,
              "avg_unit_price": 160112.0}]
own = db.get_connection()
own.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
            "location_id, quantity, material_efficiency, time_efficiency, runs) "
            "VALUES (8801, 1001, ?, ?, -1, 0, 0, -1)", (RAILGUN_BP, JITA))
own.commit()
own.close()
material_buying.build_instead_of_buy("Jita", owned_row, window_days=30)
assert owned_row[0]["owns_blueprint"] is True, owned_row
assert owned_row[0]["build_reason"] and "already own" in owned_row[0]["build_reason"], (
    "once he owns it, substitution handles it and this must step aside "
    "rather than telling him to buy a second copy", owned_row)
print(f"   once owned: \"{owned_row[0]['build_reason']}\"")

# No recipe at all is a different answer from "not worth building".
none_row = [{"type_id": MINERAL, "name": "Tritanium", "quantity": 100,
             "avg_unit_price": 12.0}]
material_buying.build_instead_of_buy("Jita", none_row, window_days=30)
assert none_row[0]["buildable"] is False, none_row
assert none_row[0]["build_reason"] and "no manufacturing recipe" in none_row[0]["build_reason"], none_row
print(f"   a raw mineral: \"{none_row[0]['build_reason']}\"")

print()
print("ALL CASES PASSED")
