import sys
import types

import test_support
test_support.install_stubs()

import industry_calculator as ic


def make_row(item_id, blueprint_type_id, me, runs_available, build_cost, location_name, is_bpo=False):
    return {
        "item_id": item_id, "blueprint_type_id": blueprint_type_id, "blueprint_name": "Widget Blueprint",
        "product_type_id": 200, "product_name": "Widget", "is_bpo": is_bpo,
        "runs_available": runs_available, "material_efficiency": me, "location_name": location_name,
        "character_id": 1001, "character_name": "the maintainer Prime",
        "material_cost": 100.0, "install_cost": 10.0, "is_invented": False, "invention_cost": 0.0,
        "build_cost": build_cost, "sell_price": 500.0,
        "margin": 500.0 - build_cost, "margin_pct": (500.0 - build_cost) / build_cost * 100,
        "skill_gate": {"meets_requirements": True, "missing": []},
    }


# --- 1. Two BPCs, same type+ME, different locations/costs -> one combined row ---
rows = [
    make_row(1, 100, 5, 3, 120.0, "Jita IV - Moon 4"),
    make_row(2, 100, 5, 4, 115.0, "Amarr VIII"),  # cheaper -- should be the representative
]
combined = ic.combine_opportunities_by_blueprint(rows)
assert len(combined) == 1, f"expected 1 combined row, got {len(combined)}"
row = combined[0]
assert row["runs_available"] == 7, f"expected summed runs 3+4=7, got {row['runs_available']}"
assert row["combined_copies"] == 2
assert row["item_id"] == 2, f"expected the CHEAPER copy (item_id 2) as representative, got {row['item_id']}"
assert row["build_cost"] == 115.0, f"expected cheapest copy's build_cost, got {row['build_cost']}"
assert set(row["location_names"]) == {"Jita IV - Moon 4", "Amarr VIII"}
print("OK: two same-type/same-ME copies combine into one row, priced from the cheaper copy, runs summed")

# --- 2. A BPO in the group makes the combined runs_available unlimited (None) ---
rows2 = [
    make_row(3, 101, 10, 2, 200.0, "Jita IV - Moon 4"),
    make_row(4, 101, 10, None, 190.0, "Jita IV - Moon 4", is_bpo=True),
]
combined2 = ic.combine_opportunities_by_blueprint(rows2)
assert len(combined2) == 1
assert combined2[0]["runs_available"] is None, "a BPO in the group should make the combined row unlimited"
assert combined2[0]["is_bpo"] is True
print("OK: a BPO anywhere in the group makes the combined row's runs_available unlimited (None)")

# --- 3. Different ME -> stays as two separate rows, never blended ---
rows3 = [
    make_row(5, 102, 5, 3, 120.0, "Jita IV - Moon 4"),
    make_row(6, 102, 8, 3, 100.0, "Jita IV - Moon 4"),
]
combined3 = ic.combine_opportunities_by_blueprint(rows3)
assert len(combined3) == 2, f"expected different-ME copies to stay separate, got {len(combined3)} rows"
print("OK: copies with different ME are never combined into one row")

# --- 4. Same location repeated in a group doesn't duplicate in location_names ---
rows4 = [
    make_row(7, 103, 5, 1, 50.0, "Jita IV - Moon 4"),
    make_row(8, 103, 5, 1, 55.0, "Jita IV - Moon 4"),
]
combined4 = ic.combine_opportunities_by_blueprint(rows4)
assert combined4[0]["location_names"] == ["Jita IV - Moon 4"], f"expected deduped single location, got {combined4[0]['location_names']}"
print("OK: repeated identical locations within a group don't duplicate in location_names")

# --- 5. Single-copy blueprint types pass through unchanged (combined_copies=1) ---
rows5 = [make_row(9, 104, 5, 5, 90.0, "Jita IV - Moon 4")]
combined5 = ic.combine_opportunities_by_blueprint(rows5)
assert combined5[0]["combined_copies"] == 1
assert combined5[0]["runs_available"] == 5
print("OK: a blueprint type with only one owned copy passes through as combined_copies=1")

# --- 6. location_names_display: the maintainer, 2026-09-14 "Can you shorten up how
# it looks" -- a combined row spanning multiple STILL-UNRESOLVED
# structures shouldn't repeat "(no access)" once per structure ---
import market_universe as mu

rows6 = [
    make_row(10, 105, 5, 1, 50.0, f"Structure #111{mu._STRUCTURE_NAME_UNRESOLVED_SUFFIX}"),
    make_row(11, 105, 5, 1, 60.0, f"Structure #222{mu._STRUCTURE_NAME_UNRESOLVED_SUFFIX}"),
]
combined6 = ic.combine_opportunities_by_blueprint(rows6)
assert combined6[0]["location_names_display"] == f"Structure #111, Structure #222{mu._STRUCTURE_NAME_UNRESOLVED_SUFFIX}", combined6[0]["location_names_display"]
print("OK: two all-unresolved structures condense to one shared '(no access)' suffix")

# A mix of a resolved name and an unresolved one is left as a plain join
# -- summarizing "no access" across the whole group would misrepresent
# the resolved one.
rows7 = [
    make_row(12, 106, 5, 1, 50.0, "Jita IV - Moon 4"),
    make_row(13, 106, 5, 1, 60.0, f"Structure #333{mu._STRUCTURE_NAME_UNRESOLVED_SUFFIX}"),
]
combined7 = ic.combine_opportunities_by_blueprint(rows7)
assert combined7[0]["location_names_display"] == f"Jita IV - Moon 4, Structure #333{mu._STRUCTURE_NAME_UNRESOLVED_SUFFIX}", combined7[0]["location_names_display"]
print("OK: a mix of resolved and unresolved locations is left as a plain join, not condensed")

print()
print("ALL CASES PASSED")
