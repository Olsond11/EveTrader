import sys
import types
import tempfile
import time

# --- stub external deps not installed in this sandbox ---

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import industry_calculator as ic

# Seed one BPO blueprint instance + its manufacturing product row, but NO
# sde_blueprint_materials rows and NO industry_cost_indices rows -- this
# guarantees estimate_install_cost() hits its "cost_index is None" ->
# return None path deterministically (real, not mocked).
conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (100, 'Test Blueprint')")
conn.execute("INSERT INTO items (type_id, name) VALUES (200, 'Test Product')")
conn.execute("INSERT INTO stations (location_id, name, system_id) VALUES (60003760, 'Jita IV - Moon 4', 30000142)")
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))
conn.execute("""
    INSERT INTO character_blueprints
    (item_id, character_id, type_id, location_id, quantity, runs, material_efficiency, time_efficiency)
    VALUES (1, 1001, 100, 60003760, -1, -1, 10, 20)
""")
conn.execute("""
    INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity)
    VALUES (100, 1, 200, 1)
""")
conn.commit()
conn.close()

# Stub out everything downstream of the install-cost logic so this test
# isolates exactly the None-collapsing bug this task is about, without
# needing a live market/ESI/skills stack.
ic.price_materials = lambda requirements, hub_name, hub_caches=None, character_id=None: ([], 500.0)
ic.get_material_requirements = lambda blueprint_type_id, runs, me: []
ic._get_blueprint_system_id = lambda location_id: 30000142
ic.check_activity_skills = lambda *a, **k: {"has_all_skills": True, "skills": []}
ic.market_browser.get_item_order_book = lambda type_id, hub_name: {"best_sell": 1000.0, "best_buy": 900.0}
ic.HUB_SYSTEM_IDS = {"Jita": 30000142}
# No network in this sandbox -- get_cost_index() lazily syncs from ESI when
# the industry_cost_indices table is empty/stale; stub that fetch to return
# nothing so cost_index stays genuinely unresolved (None), same real-world
# outcome as ESI being unreachable or this system just not being covered.
ic.esi_client.fetch_industry_cost_indices = lambda: []

# estimate_install_cost is exercised FOR REAL against the empty-materials
# scratch DB above -- confirm it actually returns None (sanity check that
# this test is really hitting the None path, not a mocked shortcut).
assert ic.estimate_install_cost(100, 1, 30000142) is None, "expected real None from empty materials/cost-index data"
print("Sanity check OK: estimate_install_cost() genuinely returns None for this scratch DB")

# --- get_build_vs_buy ---
result = ic.get_build_vs_buy(1, 1, "Jita")
assert result is not None
assert result["install_cost"] == 0.0, f"expected install_cost 0.0 fallback, got {result['install_cost']}"
assert result["install_cost_is_unknown"] is True, "install_cost_is_unknown should be True when breakdown is None"
print("get_build_vs_buy OK: install_cost_is_unknown=True when estimate is unavailable")

# Override case: install_cost_is_unknown must be False even though the
# underlying estimate is still None, since the override replaces it.
result_override = ic.get_build_vs_buy(1, 1, "Jita", install_cost_override=12345.0)
assert result_override["install_cost"] == 12345.0
assert result_override["install_cost_is_unknown"] is False, "override should suppress the unknown flag"
print("get_build_vs_buy OK: install_cost_is_unknown=False when overridden")

# --- get_research_job ---
research = ic.get_research_job(1, 5, ic.MATERIAL_EFFICIENCY_ACTIVITY_ID, "Jita")
assert research is not None
assert research["cost_per_job"] == 0.0
assert research["job_cost_is_unknown"] is True
print("get_research_job OK: job_cost_is_unknown=True when estimate is unavailable")

# --- get_invention_job ---
ic.get_invention_materials = lambda blueprint_type_id, attempts, decryptor_key=None: [{"type_id": 300, "quantity": 1}]
ic.get_invention_probability = lambda blueprint_type_id, character_id, decryptor_key=None: {"chance": 0.5, "decryptor": None}
invention = ic.get_invention_job(1, 1, "Jita")
assert invention is not None
assert invention["install_cost"] == 0.0
assert invention["install_cost_is_unknown"] is True
print("get_invention_job OK: install_cost_is_unknown=True when estimate is unavailable")

# --- scan_manufacturing_opportunities: must SKIP the blueprint entirely
# when install cost is unknown, rather than ranking it at a fake 0 cost. ---
station_trading_stub = types.ModuleType("station_trading")
station_trading_stub.peek_full_hub_caches = lambda: {
    "Jita": {200: {"liquid": True, "sell": [{"price": 1000.0}], "buy": []}}
}
sys.modules["station_trading"] = station_trading_stub

ic.list_owned_blueprints_for_activity = lambda activity_id, exclude_abyssal=False, character_id=None: [{
    "item_id": 1, "type_id": 100, "blueprint_name": "Test Blueprint",
    "product_type_id": 200, "product_name": "Test Product",
    "is_bpo": True, "runs": -1, "material_efficiency": 10,
    "location_id": 60003760, "location_name": "Jita IV - Moon 4",
    "character_id": 1001, "character_name": "the maintainer Prime",
}]

opportunities = ic.scan_manufacturing_opportunities("Jita")
assert opportunities == [], f"expected the blueprint to be SKIPPED (unknown install cost), got {opportunities}"
print("scan_manufacturing_opportunities OK: blueprint with unknown install cost is skipped, not fake-ranked at 0 cost")

print("ALL CASES PASSED")
