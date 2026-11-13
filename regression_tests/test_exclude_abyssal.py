import sys, types, tempfile, json, time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA_STATION = 60003760
JITA_SYSTEM = 30000142

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, ?, 0)",
             (JITA_STATION, "Jita IV - Moon 4", JITA_SYSTEM))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))

# A normal (non-abyssal) T1 blueprint + product, owned as a BPO.
for type_id, name in [(100, "Widget I Blueprint"), (400, "Widget Parts"), (300, "Widget")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 400, 10)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 1, 300, 1, NULL)")
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (9001, 1001, 100, ?, -1, 0, 0, -1)
""", (JITA_STATION,))

# A Triglavian ship BPC (Vedmak) -- no BPO exists in real EVE, only BPCs.
for type_id, name in [(200, "Vedmak Blueprint"), (401, "Ship Parts"), (301, "Vedmak")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (200, 1, 401, 10)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (200, 1, 301, 1, NULL)")
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (9002, 1001, 200, ?, -2, 0, 0, 5)
""", (JITA_STATION,))

# An Entropic Disintegrator weapon BPC (a different Abyssal family, keyword match not hull match).
for type_id, name in [(210, "Veles Heavy Entropic Disintegrator Blueprint"), (402, "Ship Parts 2"), (302, "Veles Heavy Entropic Disintegrator")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (210, 1, 402, 10)")
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (210, 1, 302, 1, NULL)")
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (9003, 1001, 210, ?, -2, 0, 0, 3)
""", (JITA_STATION,))

now = time.time()
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, 'manufacturing', 0.05, ?)", (JITA_SYSTEM, now))
conn.commit()
conn.close()

import industry_calculator as ic

tmp_prices = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
tmp_prices.close()
with open(tmp_prices.name, "w") as f:
    json.dump({"built_at": now, "adjusted_price_by_type_id": {
        "400": 100.0, "401": 100.0, "402": 100.0,
    }}, f)
ic.MARKET_PRICES_CACHE_PATH = tmp_prices.name

print("=" * 70)
print("is_abyssal_blueprint -- unit checks")
print("=" * 70)
assert ic.is_abyssal_blueprint("Vedmak Blueprint") is True
assert ic.is_abyssal_blueprint("Kikimora Blueprint") is True
assert ic.is_abyssal_blueprint("Damavik Blueprint") is True
assert ic.is_abyssal_blueprint("Veles Heavy Entropic Disintegrator Blueprint") is True
assert ic.is_abyssal_blueprint("Baryon Exotic Plasma M Blueprint") is True
assert ic.is_abyssal_blueprint("Perun Heavy Mutadaptive Remote Armor Repairer Blueprint") is True
assert ic.is_abyssal_blueprint("Glorified Gravid Damage Control Mutaplasmid Blueprint") is True
# Must NOT false-positive on ordinary blueprints, including ones that
# merely share a substring with a hull name (e.g. "Vedmakalypse" shouldn't
# match "Vedmak" since we require a following space, i.e. an exact word).
assert ic.is_abyssal_blueprint("Widget I Blueprint") is False
assert ic.is_abyssal_blueprint("Rifter Blueprint") is False
assert ic.is_abyssal_blueprint("Vedmakalypse Blueprint") is False
assert ic.is_abyssal_blueprint(None) is False
print("OK: is_abyssal_blueprint matches the researched families and nothing else")

print("=" * 70)
print("list_owned_blueprints_for_activity -- exclude_abyssal filtering")
print("=" * 70)
all_bps = ic.list_owned_blueprints_for_activity(ic.MANUFACTURING_ACTIVITY_ID)
names_all = {bp["blueprint_name"] for bp in all_bps}
assert names_all == {"Widget I Blueprint", "Vedmak Blueprint", "Veles Heavy Entropic Disintegrator Blueprint"}, names_all
print("OK (no filter):", names_all)

filtered_bps = ic.list_owned_blueprints_for_activity(ic.MANUFACTURING_ACTIVITY_ID, exclude_abyssal=True)
names_filtered = {bp["blueprint_name"] for bp in filtered_bps}
assert names_filtered == {"Widget I Blueprint"}, names_filtered
print("OK (excluded):", names_filtered)

print("=" * 70)
print("scan_manufacturing_opportunities -- exclude_abyssal filtering")
print("=" * 70)
import station_trading as st
# 2026-08-30: industry_calculator now filters sell orders down to just
# the hub's own trade-hub station (location_id) and walks volume_remain
# to fill the needed quantity -- both fields need to be present and
# correct (JITA_STATION) for these synthetic orders to still price.
st.peek_full_hub_caches = lambda: {
    "Jita": {
        300: {"liquid": True, "sell": [{"price": 5000.0, "location_id": JITA_STATION, "volume_remain": 99999}], "buy": []},
        301: {"liquid": True, "sell": [{"price": 500000.0, "location_id": JITA_STATION, "volume_remain": 99999}], "buy": []},
        302: {"liquid": True, "sell": [{"price": 50000.0, "location_id": JITA_STATION, "volume_remain": 99999}], "buy": []},
        400: {"liquid": True, "sell": [{"price": 100.0, "location_id": JITA_STATION, "volume_remain": 99999}], "buy": []},
        401: {"liquid": True, "sell": [{"price": 100.0, "location_id": JITA_STATION, "volume_remain": 99999}], "buy": []},
        402: {"liquid": True, "sell": [{"price": 100.0, "location_id": JITA_STATION, "volume_remain": 99999}], "buy": []},
    }
}

opps_all = ic.scan_manufacturing_opportunities("Jita")
opp_names_all = {o["blueprint_name"] for o in opps_all}
assert opp_names_all == {"Widget I Blueprint", "Vedmak Blueprint", "Veles Heavy Entropic Disintegrator Blueprint"}, opp_names_all
print("OK (no filter):", opp_names_all)

opps_filtered = ic.scan_manufacturing_opportunities("Jita", exclude_abyssal=True)
opp_names_filtered = {o["blueprint_name"] for o in opps_filtered}
assert opp_names_filtered == {"Widget I Blueprint"}, opp_names_filtered
print("OK (excluded):", opp_names_filtered)

print()
print("ALL CASES PASSED")
