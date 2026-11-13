"""
Two bugs a QA pass turned up in the profitability work (2026-10-26).

The maintainer: "There has been extensive work done. Can you go through and do QA
and Testing for any bugs that got missed or outstanding?" These are what
that found. Neither was caught by the feature's own tests, because both
live at a seam BETWEEN things that each worked.

  1. ONE BAD PRODUCT TOOK THE WHOLE PAGE DOWN. economics_for_products
     loops every plan line and every suggestion. Any exception -- an odd
     recipe, a missing SDE row, a network blip mid-pass -- escaped the
     loop and 500'd the Build Plan, the page he opens most.

  2. ONE ROW, TWO HUBS. The page grew a hub selector for the margin
     figures, but the copy-to-buy materials beside them were still
     priced at the app's default hub. A line could read "makes 21,000
     ISK at Amarr" with a shopping list priced at Dodixie underneath it,
     and nothing on screen said either hub out loud.
"""
import tempfile
import time

import test_support
test_support.install_stubs()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA, CHAR, BP, ITEM, TRIT = 60003760, 1001, 4201, 4202, 34

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
for type_id, name in [(BP, "Widget Blueprint"), (ITEM, "Widget"), (TRIT, "Tritanium")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
             "product_type_id, quantity) VALUES (?, 1, ?, 1)", (BP, ITEM))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
             "material_type_id, quantity) VALUES (?, 1, ?, 100)", (BP, TRIT))
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
             "location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (9910, ?, ?, ?, -2, 10, 20, 50)", (CHAR, BP, JITA))
conn.execute("INSERT INTO build_plan_items (product_type_id, target_quantity, created_at) "
             "VALUES (?, 10, ?)", (ITEM, time.time()))
conn.commit()
conn.close()


AMARR = 60008494


def book(price, location_id=JITA):
    # The order's own station matters: prices are filtered to the hub's
    # OWN trade station, not its region, so an Amarr book full of Jita
    # orders prices as nothing at all. The first version of this fixture
    # did exactly that and case 3 read it as a bug in the cache.
    return {"liquid": True,
            "sell": [{"price": price, "location_id": location_id,
                      "volume_remain": 10 ** 9}],
            "buy": []}


import station_trading as st
st.peek_full_hub_caches = lambda: {
    "Jita": {TRIT: book(5.0), ITEM: book(3000.0)},
    "Amarr": {TRIT: book(6.0, AMARR), ITEM: book(3100.0, AMARR)},
}
import industry_calculator as ic
ic.esi_client.fetch_industry_cost_indices = lambda: []

from industry_calculator import build_economics, pricing


# Install cost and fees pinned, so case 3 compares two hubs' PRICES
# rather than two identical "can't price this" rows -- which is what
# this test did until the assertion caught it.
def _install(blueprint_type_id, runs, system_id, *a, **k):
    return {"total": 100.0 * runs}


pricing.estimate_install_cost = _install
build_economics.estimate_install_cost = _install
build_economics.get_invention_amortization = lambda *a, **k: None
pricing.get_sell_fee_rate = lambda location_id=None: (0.10, 0.075, 0.025, "test")

print("=" * 72)
print("1. A product that fails to price doesn't take the others with it")
print("=" * 72)

real_pricer = build_economics.product_build_economics


def exploding(cur, product_type_id, *a, **k):
    if product_type_id == ITEM:
        raise RuntimeError("simulated failure inside pricing")
    return real_pricer(cur, product_type_id, *a, **k)


build_economics.product_build_economics = exploding
out = build_economics.economics_for_products([ITEM], "Jita")
build_economics.product_build_economics = real_pricer

assert ITEM in out, (
    "the call has to come back with an answer for the product that failed, not "
    "propagate out and take the page with it", out)
assert out[ITEM]["priced"] is False, out[ITEM]
assert "simulated failure" in out[ITEM]["reason"], (
    "and the failure's own words have to survive into the reason. A catch-all "
    "that swallows the message is how a NameError hid inside _step_materials for "
    "a day -- this one has to announce itself on the page", out[ITEM]["reason"])
print(f"   \"{out[ITEM]['reason']}\"")

print("=" * 72)
print("2. ...and the page still renders, saying so")
print("=" * 72)

import app as flaskapp                # before app_routes: they import `app`
import app_routes.build_plan_routes   # noqa: F401
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()

build_economics.product_build_economics = exploding
conn = db.get_connection()
conn.execute("DELETE FROM build_economics_cache")
conn.commit()
conn.close()
response = client.get("/plan")
build_economics.product_build_economics = real_pricer
assert response.status_code == 200, (
    "a single unpriceable product must not 500 the Build Plan", response.status_code)
flat = " ".join(response.get_data(as_text=True).split())
assert "pricing failed" in flat, flat[flat.find("Widget"):][:300]
print("   /plan renders 200 and shows the failure on the line")

print("=" * 72)
print("3. One row, one hub: materials follow the hub the margin uses")
print("=" * 72)

import industry_calculator.substitution as substitution

priced_at = []
real_substitution = substitution.price_with_substitutions


def spy(requirements, hub, location_id, **kwargs):
    priced_at.append(hub)
    return real_substitution(requirements, hub, location_id, **kwargs)


substitution.price_with_substitutions = spy
try:
    for chosen in ("Amarr", "Jita"):
        db.set_build_plan_price_hub(chosen)
        priced_at.clear()
        client.get("/plan")
        assert priced_at, "the copy-to-buy list should have priced something"
        assert set(priced_at) == {chosen}, (
            "the materials under a line have to be priced where the margin above "
            "it says it is pricing. Two hubs on one row, with neither named in "
            "the visible text, is a shopping list for the wrong market",
            chosen, sorted(set(priced_at)))
        print(f"   selected {chosen:<6} -> materials priced at {sorted(set(priced_at))}")
finally:
    substitution.price_with_substitutions = real_substitution

# ...and the figure itself is cached per hub, so switching doesn't show
# one hub's margin under another hub's name.
db.set_build_plan_price_hub("Jita")
client.post("/plan/price", data={"price_hub": "Jita"})
jita = db.get_build_economics([ITEM], "Jita").get(ITEM)
client.post("/plan/price", data={"price_hub": "Amarr"})
amarr = db.get_build_economics([ITEM], "Amarr").get(ITEM)
assert jita and amarr, (jita, amarr)
assert jita["sell_price"] != amarr["sell_price"], (
    "the two hubs have different prices in this fixture, so a cache that ignored "
    "the hub would hand one hub's answer back under the other's name",
    jita["sell_price"], amarr["sell_price"])
print(f"   cached separately: Jita {jita['sell_price']:,.0f}, Amarr {amarr['sell_price']:,.0f}")

print()
print("ALL CASES PASSED")
