"""
Material Buying on the Production page -- 2026-11-03.

The maintainer asked twice where to find this in the app. It was a terminal
diagnostic, which was the right place to start -- every threshold I
guessed this session was wrong until real data corrected it -- but two
runs settled the shape, so it belongs on a page.

It sits beside the shopping list because that is where the decision
gets made. Two panels, and the second is the one the app could not
previously produce at all: industry_calculator.substitution only swaps
a material for its ingredients when the blueprint is ALREADY OWNED, so
"buy the blueprint, it repays in days" was unsayable.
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

JITA, CHAR = 60003760, 1001
BP, PRODUCT, RAILGUN, RAILGUN_BP, MINERAL = 6201, 6202, 6203, 6204, 6205
now = datetime.now(timezone.utc)

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, "
             "added_at) VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
for type_id, name in ((BP, "Widget II Blueprint"), (PRODUCT, "Widget II"),
                      (RAILGUN, "250mm Railgun I"),
                      (RAILGUN_BP, "250mm Railgun I Blueprint"),
                      (MINERAL, "Tritanium")):
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
             "product_type_id, quantity) VALUES (?, 1, ?, 1)", (BP, PRODUCT))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
             "product_type_id, quantity) VALUES (?, 1, ?, 1)", (RAILGUN_BP, RAILGUN))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
             "material_type_id, quantity) VALUES (?, 1, ?, 1)", (BP, RAILGUN))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
             "material_type_id, quantity) VALUES (?, 1, ?, 1000)", (RAILGUN_BP, MINERAL))
# He owns the Widget blueprint (so the railgun counts as HIS material)
# but not the railgun's own blueprint -- which is the whole case.
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
             "location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (8900, ?, ?, ?, -1, 0, 0, -1)", (CHAR, BP, JITA))
for txn_id, days in ((1, 5), (2, 4)):
    conn.execute(
        "INSERT INTO transactions (transaction_id, date, type_id, quantity, "
        "unit_price, is_buy, location_id) VALUES (?,?,?,100,160112.0,1,?)",
        (txn_id, (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ"),
         RAILGUN, JITA))
conn.commit()
conn.close()

import station_trading
station_trading._verify_hub_station = lambda hub_name: None
station_trading.HUB_STATIONS = dict(station_trading.HUB_STATIONS, Jita=JITA)
market_scans = []
station_trading.get_or_build_full_hub_caches = lambda force_refresh=False: market_scans.append(1) or {"Jita": None}
station_trading._station_orders = lambda hub_cache, location_id: {
    RAILGUN: {"buy": [{"price": 11250.0, "location_id": JITA}],
              "sell": [{"price": 160112.0, "location_id": JITA}]}}
station_trading.peek_full_hub_caches = lambda: None
station_trading.get_hub_cache_status = lambda: {"has_data": False,
                                                "seconds_remaining": 0,
                                                "ttl_seconds": 300}

import industry_calculator as ic
ic.get_material_requirements = lambda bp_id, runs, me, **kw: (
    [{"type_id": MINERAL, "quantity": 1000 * runs}] if bp_id == RAILGUN_BP else [])
ic.price_materials = lambda requirements, hub_name, **kw: (
    [], sum(r["quantity"] * 12.0 for r in requirements))
ic.get_adjusted_prices = lambda force_refresh=False: {RAILGUN_BP: 2_000_000.0}

import material_buying

# THE SUITE MUST NOT TOUCH THE NETWORK. buy_order_opportunities syncs
# market history for its candidates by default (sync_history=True, added
# when the maintainer's first Jita materials run came back "no market history" on
# almost every row), and rendering the page is what calls it -- so this
# test was making real ESI history calls. Found by re-running the scan
# described in test_support.block_location_lookups: every test with
# requests.adapters.HTTPAdapter.send patched to raise.
#
# Stubbed rather than passed sync_history=False, because what the route
# does is exactly what is under test here; only the fetch is faked.
import market_history

market_history.ensure_history_synced = lambda region_id, type_id: None
material_buying.buy_order_opportunities.__defaults__  # noqa -- touched for clarity

import app as flaskapp
import app_routes.production_routes  # noqa: F401
import app_routes.character_data as cd
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
cd.get_or_refresh_character_data = lambda *a, **k: None
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()

print("=" * 72)
print("1. The tab exists and is reachable")
print("=" * 72)

page = client.get("/production?activity=opportunities")
assert page.status_code == 200, page.status_code
flat = " ".join(page.get_data(as_text=True).split())
assert 'href="/production?activity=material_buying' in flat, (
    "the tab has to be on every Production view, or it cannot be found -- "
    "which is the whole reason it moved off the command line", flat[:300])
print("   the Material buying tab is on the Production page")

print("=" * 72)
print("1b. Opening it doesn't load the whole market while he waits (2026-12-22)")
print("=" * 72)

page = client.get("/production?activity=material_buying&hub=Jita")
flat = " ".join(page.get_data(as_text=True).split())
assert not market_scans, "a link should not take a minute to show anything"
assert "Load market prices" in flat and "Nothing bought in the last" not in flat, (
    "'not loaded' and 'nothing to report' are different answers", flat[-600:])
print("   it says prices aren't loaded and offers to load them")
station_trading.peek_full_hub_caches = lambda: {"Jita": None}

# One he BUILT, stored as a purchase at cost. Not something he bought.
conn = db.get_connection()
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, "
             "location_id) VALUES (-77, ?, ?, 5000, 9000000.0, 1, ?)",
             ((now - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ"), RAILGUN, JITA))
conn.commit()
conn.close()
for days in (30, None):
    bought = material_buying.purchases_by_type(window_days=days)[0][RAILGUN]
    assert (bought["quantity"], bought["buys"], bought["avg_unit_price"]) == (200, 2, 160112.0), bought

print("=" * 72)
print("2. It shows what a buy order would save")
print("=" * 72)

page = client.get("/production?activity=material_buying&hub=Jita"
                  "&material_window_days=30")
assert page.status_code == 200, page.status_code
flat = " ".join(page.get_data(as_text=True).split())
assert "Buy orders could save up to" in flat and '<option value="Jita" selected>' in flat, flat[:400]
assert "250mm Railgun I" in flat, flat[:600]
assert "11,250" in flat, ("the bid has to be visible beside what he paid",
                          flat[flat.find("250mm"):][:400])
print("   the row renders with paid, bid and the saving")

print("=" * 72)
print("3. ...and the panel the shopping list could never produce")
print("=" * 72)

assert 'data-part="cheaper-built"' in flat and 'id="cheaper-built"' in flat, (
    "substitution only fires for blueprints he OWNS, so 'buy the blueprint, "
    "it repays in days' was unsayable anywhere in the app", flat[:400])
assert "250mm Railgun I Blueprint" in flat or "2,000,000" in flat, (
    "the blueprint's price is what makes the payback readable",
    flat[flat.find('id="cheaper-built"'):][:600])
# 200 units x (160,112 - 12,000) saved over 30 days repays 2,000,000 fast.
assert "Pays back" in flat, flat[flat.find('id="cheaper-built"'):][:600]
print("   build-instead panel renders with its payback column")

print("=" * 72)
print("4. A failed scan costs its own table, not the page")
print("=" * 72)

def boom(*a, **k):
    raise RuntimeError("ESI is down")
material_buying.buy_order_opportunities = boom

page = client.get("/production?activity=material_buying&hub=Jita")
assert page.status_code == 200, (
    "the other three tabs are the reason this page exists -- a new scan "
    "failing must not take it down", page.status_code)
flat = " ".join(page.get_data(as_text=True).split())
assert "Could not scan material buying" in flat and "ESI is down" in flat, (
    "and it has to name the failure rather than rendering an empty table, "
    "which reads as 'nothing to save'", flat[:500])
print("   the page still renders, and names the failure")

print()
print("ALL CASES PASSED")
