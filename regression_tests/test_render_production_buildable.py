import tempfile

import test_support  # puts the project root on sys.path (used just below)
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

# The app's own environment, for its filters. Nothing is requested from it:
# every value the page needs is passed in below.
import app as flaskapp
template = flaskapp.app.jinja_env.get_template("production.html")

common_kwargs = dict(
    # Every production.html render in production_routes passes this (see
    # _sell_fee_context there) -- the margin notes and the opportunities
    # table's data-sell-fee-rate attribute both read it.
    sell_fees={"rate": 0.105, "tax": 0.075, "broker": 0.03, "source": "default"},
    hub_names=["Jita", "Amarr"],
    selected_hub="Jita",
    job_slots=[],
    owned_blueprints=[],
    selected_blueprint_item_id=None,
    runs=1,
    attempts=1,
    target_level=10,
    decryptors={},
    selected_decryptor_key=None,
    actual_install_cost=None,
    result=None,
    potential_inventions=None,
    pi_sort="margin_pct",
    pi_limit="10",
    install_cost_overrides={},
    opportunities=None,
    cache_cold=False,
    opp_sort="margin_pct",
    opp_limit="10",
    hub_cache_status={"has_data": False, "seconds_remaining": 0, "ttl_seconds": 300},
    opportunities_warm_status={"status": "idle", "message": "", "updated_at": None},
    shopping_list=None,
    compare_hub=None,
    exclude_abyssal_blueprints=False,
    error=None,
    production_characters=[{"character_id": 1001, "name": "the maintainer Prime", "is_primary": True}],
    selected_production_character_id=1001,
    selected_production_character_name="the maintainer Prime",
)

# --- Case 1: buildable tab, station not yet resolved (character has no blueprints) ---
html = template.render(
    **common_kwargs,
    activity="buildable",
    buildable_locations=[],
    selected_buildable_location_id=None,
    selected_buildable_location_name=None,
    buildable_results=[],
)
assert "no blueprints synced anywhere" in html
print("Case 1 (buildable, character selected but no blueprints) OK")

# --- Case 2: buildable tab, station selected, with results incl. a combined row ---
html = template.render(
    **common_kwargs,
    activity="buildable",
    buildable_locations=[{"location_id": 60003760, "location_name": "Jita IV - Moon 4"}],
    selected_buildable_location_id=60003760,
    selected_buildable_location_name="Jita IV - Moon 4",
    buildable_results=[
        {
            "item_ids": [1, 2], "type_id": 100, "blueprint_name": "Test Blueprint",
            "product_type_id": 200, "product_name": "Test Product",
            "is_bpo": False, "material_efficiency": 10,
            "max_runs": 5, "limited_by": "materials",
            "blueprint_runs_remaining": 7, "combined_copies": 2,
            "materials_per_run": [{"type_id": 300, "name": "Tritanium", "need_per_run": 10, "have_qty": 55}],
            "shortfall_for_next_run": [{"type_id": 300, "name": "Tritanium", "short_qty": 2}],
        },
        {
            "item_ids": [3], "type_id": 101, "blueprint_name": "Test BPC",
            "product_type_id": 201, "product_name": "Test Product 2",
            "is_bpo": False, "material_efficiency": 5,
            "max_runs": 2, "limited_by": "blueprint_runs",
            "blueprint_runs_remaining": 2, "combined_copies": 1,
            "materials_per_run": [{"type_id": 301, "name": "Pyerite", "need_per_run": 5, "have_qty": 500}],
            "shortfall_for_next_run": [],
        },
    ],
)
assert "Test Blueprint" in html and "Test BPC" in html
assert "2 copies combined" in html
assert "Copies' 7 runs left" not in html  # limited_by is materials for this row, not blueprint_runs
assert "Copy's 2 runs left" in html or "runs left" in html
print("Case 2 (buildable, combined + single-copy rows) OK")

# --- Case 3: opportunities tab with a combined row ---
case3_kwargs = dict(common_kwargs)
case3_kwargs.pop("opportunities")
html = template.render(
    **case3_kwargs,
    activity="opportunities",
    opportunities=[
        {
            "item_id": 2, "blueprint_type_id": 100, "blueprint_name": "Widget Blueprint",
            "product_type_id": 200, "product_name": "Widget", "is_bpo": False,
            "runs_available": 7, "material_efficiency": 5,
            "location_name": "Amarr VIII", "location_names": ["Jita IV - Moon 4", "Amarr VIII"],
            "location_names_display": "Jita IV - Moon 4, Amarr VIII",
            "combined_copies": 2,
            "character_id": 1001, "character_name": "the maintainer Prime",
            "material_cost": 100.0, "install_cost": 10.0, "is_invented": False, "invention_cost": 0.0,
            "build_cost": 115.0, "sell_price": 500.0, "margin": 385.0, "margin_pct": 334.7,
            # Net of the 10.5% sell fee stamped in sell_fees above:
            # 500 * (1 - 0.105) - 115 = 332.50.
            "net_margin": 332.5, "net_margin_pct": 289.1,
            "skill_gate": {"meets_requirements": True, "missing": []},
        },
    ],
    buildable_locations=[], selected_buildable_location_id=None, selected_buildable_location_name=None,
    buildable_results=[],
)
assert "Widget Blueprint" in html
assert "BPC &times;2, ME 5" in html
assert "Jita IV - Moon 4, Amarr VIII" in html
assert "<th>Character</th>" not in html
print("Case 3 (opportunities, combined row, no redundant Character column) OK")

# --- Case 4: all other tabs still render with the new production_* fields, no crash ---
case4_kwargs = dict(common_kwargs)
case4_kwargs.pop("opportunities")
for act in ["manufacturing", "me", "te", "invention", "opportunities", "potential_inventions", "buildable"]:
    html = template.render(
        **case4_kwargs,
        activity=act,
        opportunities=None if act != "opportunities" else [],
        buildable_locations=[],
        selected_buildable_location_id=None,
        selected_buildable_location_name=None,
        buildable_results=[],
    )
print("Case 4 (all tabs render with page-wide character context, no crash) OK")

# --- Case 5: no characters synced at all -- page-wide selector's empty-state ---
html = template.render(
    **{**common_kwargs, "production_characters": [], "selected_production_character_id": None, "selected_production_character_name": None},
    activity="manufacturing",
)
assert "No characters synced yet" in html
print("Case 5 (no characters synced -- empty state shown, no crash) OK")

print()
print("ALL CASES PASSED")
