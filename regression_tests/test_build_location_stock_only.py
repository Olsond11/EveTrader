"""
"Already owned" has to mean "at the station the job runs from".

The maintainer, 2026-10-13: "Can you check for bugs in the shopping list. I have
been short on some items when I go to build." He was.

THE BUG. The shopping list credits stock you already own against what it
tells you to buy. That credit was location-blind for PERSONAL stock: ore
in a hauler's cargo hold at Dodixie counted toward a job in Aufay, and
the list quietly told him to buy the difference. The 2026-10-03 fix for
his 1.2M "missing" Tritanium added a build-station filter, but only to
the CORP branch of _get_untracked_asset_qty_by_type -- his own stock,
tracked (lots) and untracked alike, still counted from anywhere. On his
real database, 111 material types were being credited somewhere he
wasn't building; 60,771 Tritanium among them, none of it at the station
his blueprints were sitting in.

Three distinct ways stock can be real, owned, and still unusable:
  1. it is at ANOTHER STATION;
  2. it is at the right station but inside a SHIP OR CONTAINER -- an
     industry job pulls from the hangar itself and nothing else;
  3. it is at the right station, loose, but in DELIVERIES or asset
     safety rather than the hangar.

And one trap that makes the naive fix wrong: ESI reports an asset in an
Upwell STRUCTURE with location_type "item" too, exactly like one inside
a container. Filtering on location_type alone throws away everything in
a citadel. The two are told apart by whether location_id is itself one
of your own asset rows.

Covers all four, plus the toggle (the maintainer asked for this as an option), the
invention shopping list -- which had no build location AT ALL, so even
the corp fix couldn't apply to it -- and the page saying where the
excluded stock actually is rather than silently dropping it.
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

AUFAY = 60011929          # where the blueprint is -- the build station
DODIXIE = 60011866        # another station entirely
CITADEL = 1049014180236   # an Upwell structure: location_type "item", NOT a container
HAULER = 9000001          # a ship, parked at AUFAY
CAN = 9000002             # a station container, in the AUFAY hangar

CHAR = 1001
TRIT = 34                 # at another station
PYER = 35                 # in a ship's cargo, at the build station
MEX = 36                  # in a container, at the build station
ISO = 37                  # loose in a CITADEL hangar -- must still count
NOCX = 38                 # at the build station, but in Deliveries
ZYD = 39                  # at another station, and NEVER BOUGHT -- no lot, so only
                          # the untracked-asset path can credit it
BP_TYPE = 100
PRODUCT = 300
BP_ITEM = 8001
BP_IN_CITADEL = 8002

conn = db.get_connection()
cur = conn.cursor()
for type_id, name in [(TRIT, "Tritanium"), (PYER, "Pyerite"), (MEX, "Mexallon"),
                      (ISO, "Isogen"), (NOCX, "Nocxium"), (ZYD, "Zydrine"),
                      (BP_TYPE, "Widget Blueprint"), (PRODUCT, "Widget"),
                      (9100, "Badger"), (9101, "Station Container")]:
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
for loc, nm, struct in [(AUFAY, "Aufay V - Moon 1", 0), (DODIXIE, "Dodixie IX - Moon 20", 0),
                        (CITADEL, "Agrallarier - 22 Acacia Avenue", 1)]:
    cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, ?, ?)",
                (loc, nm, 30000001, struct))
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
            "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))

# One blueprint, at AUFAY. 1 run needs 100 of each of the five materials.
cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, "
            "material_efficiency, time_efficiency, runs) VALUES (?, ?, ?, ?, -1, 0, 0, -1)",
            (BP_ITEM, CHAR, BP_TYPE, AUFAY))
# A second copy of the same blueprint, sitting in the CITADEL instead --
# so the structure case can be tested as a build that really does run
# there, which is the only way the "is a structure a container?" trap
# shows up.
cur.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, "
            "material_efficiency, time_efficiency, runs) VALUES (?, ?, ?, ?, -1, 0, 0, -1)",
            (BP_IN_CITADEL, CHAR, BP_TYPE, CITADEL))
cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) "
            "VALUES (?, 1, ?, 1, NULL)", (BP_TYPE, PRODUCT))
for mat in (TRIT, PYER, MEX, ISO, NOCX, ZYD):
    cur.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) "
                "VALUES (?, 1, ?, 100)", (BP_TYPE, mat))

# The ship and the container are themselves assets, at AUFAY.
cur.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, "
            "location_type, quantity) VALUES (?, ?, 9100, ?, 'Hangar', 'station', 1)", (HAULER, CHAR, AUFAY))
cur.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, "
            "location_type, quantity) VALUES (?, ?, 9101, ?, 'Hangar', 'station', 1)", (CAN, CHAR, AUFAY))

# 500 of each material -- more than the 100 needed -- every one of them
# somewhere a job at AUFAY cannot reach, except Isogen.
stock = [
    (1, TRIT,  DODIXIE, "Hangar",     "station"),   # another station
    (2, PYER,  HAULER,  "Cargo",      "item"),      # in the ship, AT Aufay
    (3, MEX,   CAN,     "Unlocked",   "item"),      # in the container, AT Aufay
    (4, ISO,   CITADEL, "Hangar",     "item"),      # structure hangar -- USABLE
    (5, NOCX,  AUFAY,   "Deliveries", "station"),   # right station, wrong flag
]
for item_id, type_id, loc, flag, ltype in stock:
    cur.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, "
                "location_type, quantity) VALUES (?, ?, ?, ?, ?, ?, 500)",
                (item_id, CHAR, type_id, loc, flag, ltype))
    # A buy transaction + lot for each, so this exercises the COST-BASIS
    # path too, not just the untracked one. Both were location-blind.
    cur.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
                "VALUES (?, '2026-10-01T00:00:00Z', ?, 500, 5.0, 1, ?)", (item_id, type_id, DODIXIE))
    cur.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) "
                "VALUES (?, ?, 500, 5.0, '2026-10-01T00:00:00Z')", (type_id, item_id))
# Zydrine deliberately gets NO transaction and NO lot: pure loot, at the
# wrong station. Cost-basis can't explain it, so it is credited only by
# the untracked-asset path -- which is the half of this bug that the
# 2026-10-03 corp fix touched for corp stock and left alone for personal.
cur.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, "
            "location_type, quantity) VALUES (6, ?, ?, ?, 'Hangar', 'station', 500)", (CHAR, ZYD, DODIXIE))
conn.commit()
conn.close()

import station_trading as st
st.peek_full_hub_caches = lambda: {}
import market_browser
market_browser.get_item_order_book = lambda type_id, hub_name: {"sell_orders": [], "buy_orders": []}

import industry_calculator as ic
from industry_calculator import opportunities

NAMES = {TRIT: "Tritanium", PYER: "Pyerite", MEX: "Mexallon", ISO: "Isogen",
         NOCX: "Nocxium", ZYD: "Zydrine"}


def buy_quantities(item_id=BP_ITEM):
    sl = opportunities.get_shopping_list([item_id], "Jita", character_id=CHAR)
    assert sl is not None, "the shopping list didn't resolve the blueprint at all"
    return sl, {li["type_id"]: li["qty_from_market"] for li in sl["line_items"]}


print("=" * 72)
print("1. With the option ON, only stock a job at Aufay can reach counts")
print("=" * 72)

db.set_build_location_stock_only(True)
sl, buy = buy_quantities()
for type_id, why in [(TRIT, "it is at Dodixie"),
                     (PYER, "it is in a ship's cargo hold"),
                     (MEX, "it is inside a station container"),
                     (NOCX, "it is in Deliveries, not the hangar"),
                     (ZYD, "it is loot at Dodixie with no lot behind it")]:
    assert buy[type_id] == 100, (
        f"{NAMES[type_id]}: told to buy {buy[type_id]} of the 100 needed. The other "
        f"{100 - buy[type_id]} was credited from stock the job cannot consume, because {why}. "
        f"This is exactly how the maintainer ended up short at the build station."
    )
    print(f"   {NAMES[type_id]:<11} buy all 100 -- {why}")

assert buy[ISO] == 100, f"Isogen is at the citadel, not Aufay, so this build still needs all 100"
print(f"   {'Isogen':<11} buy all 100 -- it is in a different structure")

print("=" * 72)
print("1b. A build IN that structure does count what's in its hangar")
print("=" * 72)

# The trap: ESI reports an asset in an Upwell structure with
# location_type "item", exactly like one inside a container. Told apart
# only by whether location_id is itself one of your own asset rows.
sl_citadel, buy_citadel = buy_quantities(BP_IN_CITADEL)
assert buy_citadel[ISO] == 0, (
    f"Isogen: told to buy {buy_citadel[ISO]} for a job running in the structure its 500 units are "
    f"loose in. ESI reports structure-held assets with location_type 'item', the same as a container "
    f"-- filtering on that alone throws away everything in a citadel."
)
print(f"   Isogen buy 0 -- loose in the hangar of the structure the job runs in")
assert buy_citadel[PYER] == 100 and buy_citadel[MEX] == 100, (
    "the ship and container at Aufay must not count toward a build in the citadel either"
)
print("   and the Aufay ship/container stock still doesn't count toward it")

print("=" * 72)
print("2. The page says where the excluded stock actually is")
print("=" * 72)

elsewhere = {e["name"]: e for e in sl["owned_elsewhere"]}
assert "Tritanium" in elsewhere, (
    f"the Tritanium at Dodixie was excluded but not reported. Silently dropping it is as unhelpful "
    f"as silently counting it -- he can haul it in instead of buying. Got: {sl['owned_elsewhere']}"
)
assert elsewhere["Tritanium"]["total"] == 500
assert "Dodixie" in elsewhere["Tritanium"]["locations"][0]["station"], elsewhere["Tritanium"]
print(f"   'You own some of this, but not here': {elsewhere['Tritanium']['total']:,} Tritanium at "
      f"{elsewhere['Tritanium']['locations'][0]['station']}")

stuck = {a["name"]: a["qty"] for a in sl["owned_stuck_in_ships"]}
for name in ("Pyerite", "Mexallon", "Nocxium"):
    assert stuck.get(name) == 500, (
        f"{name} is at the build station but unusable, and wasn't reported as such. The remedy is "
        f"different from hauling -- drag it into the hangar. Got: {sl['owned_stuck_in_ships']}"
    )
print(f"   'Owned, at hand, and still not usable': {', '.join(sorted(stuck))}")
# Isogen IS elsewhere for this build (it's in the citadel), so it belongs
# in that box -- but it is loose in a hangar, so it must not be reported
# as stuck in a ship.
assert "Isogen" in elsewhere and "Isogen" not in stuck, (
    f"Isogen is loose in a structure hangar at another location: it belongs under 'not here', "
    f"not under 'stuck in a ship'. elsewhere={sorted(elsewhere)} stuck={sorted(stuck)}"
)

print("=" * 72)
print("3. With the option OFF, the old count-it-anywhere behaviour is back")
print("=" * 72)

db.set_build_location_stock_only(False)
_sl_off, buy_off = buy_quantities()
for type_id in (TRIT, PYER, MEX, ISO, NOCX, ZYD):
    assert buy_off[type_id] == 0, (
        f"{NAMES[type_id]}: with the option off every unit owned anywhere should count again "
        f"(the maintainer asked for this as a toggle, for when he intends to haul it all in first), "
        f"but it still wants {buy_off[type_id]}."
    )
print("   all six materials count again -- nothing to buy")

db.set_build_location_stock_only(True)

print("=" * 72)
print("4. The invention shopping list gets the same rule")
print("=" * 72)

# It had NO build location at all before this, so datacores in another
# region counted as datacores in hand.
conn = db.get_connection()
cur = conn.cursor()
cur.execute("INSERT INTO items (type_id, name) VALUES (500, 'Datacore - Mechanical Engineering')")
cur.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) "
            "VALUES (?, 8, 500, 10)", (BP_TYPE,))
cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) "
            "VALUES (?, 8, ?, 1, 0.3)", (BP_TYPE, PRODUCT))
cur.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, "
            "location_type, quantity) VALUES (99, ?, 500, ?, 'Hangar', 'station', 50)", (CHAR, DODIXIE))
conn.commit()
conn.close()

inv = opportunities.get_invention_shopping_list([BP_ITEM], "Jita", character_id=CHAR)
assert inv is not None, "the invention shopping list didn't resolve the BPO"
inv_buy = {li["type_id"]: li["qty_from_market"] for li in inv["line_items"]}
assert inv_buy.get(500) == 10, (
    f"datacores: told to buy {inv_buy.get(500)} of the 10 needed. The 50 sitting at Dodixie were "
    f"counted as in hand -- this tab never had a build location to check against at all."
)
assert inv["build_location_id"] == AUFAY, inv["build_location_id"]
assert any(e["name"].startswith("Datacore") for e in inv["owned_elsewhere"]), inv["owned_elsewhere"]
print("   invention list buys all 10 datacores and says the other 50 are at Dodixie")

print()
print("ALL CASES PASSED")
