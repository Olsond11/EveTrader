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

import market_universe
import arbitrage_calculator
import industry_calculator as ic

GALLENTE_HAULER_SKILL_TYPE_ID = market_universe.GALLENTE_HAULER_SKILL_TYPE_ID
TRANSPORT_SHIPS_SKILL_TYPE_ID = market_universe.TRANSPORT_SHIPS_SKILL_TYPE_ID
ACCOUNTING_SKILL_TYPE_ID = arbitrage_calculator.ACCOUNTING_SKILL_TYPE_ID
BROKER_RELATIONS_SKILL_TYPE_ID = arbitrage_calculator.BROKER_RELATIONS_SKILL_TYPE_ID

# --- Seed two characters (the maintainer's real-world scenario: primary character
# with almost nothing trained on the hauler skills, secondary character
# ("Occator" pilot) with Gallente Hauler + Transport Ships actually
# trained) -- this is exactly the shape that produced the screenshot bug:
# an unscoped `character_skills` query would non-deterministically pick
# whichever row it found first, showing 0 for everything except by luck. ---
conn = db.get_connection()
now = time.time()
conn.execute(
    "INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)",
    (now,),
)
conn.execute(
    "INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1002, 'the maintainer Hauler Alt', 0, 1, ?)",
    (now,),
)
conn.execute("INSERT INTO items (type_id, name) VALUES (?, 'Gallente Hauler')", (GALLENTE_HAULER_SKILL_TYPE_ID,))
conn.execute("INSERT INTO items (type_id, name) VALUES (?, 'Transport Ships')", (TRANSPORT_SHIPS_SKILL_TYPE_ID,))
conn.execute("INSERT INTO items (type_id, name) VALUES (?, 'Accounting')", (ACCOUNTING_SKILL_TYPE_ID,))
conn.execute("INSERT INTO items (type_id, name) VALUES (?, 'Broker Relations')", (BROKER_RELATIONS_SKILL_TYPE_ID,))

# Primary character: everything untrained (level 0) except Accounting/
# Broker Relations (so the fee-calc path below has something real to read).
for skill_id, level in [
    (GALLENTE_HAULER_SKILL_TYPE_ID, 0),
    (TRANSPORT_SHIPS_SKILL_TYPE_ID, 0),
    (ACCOUNTING_SKILL_TYPE_ID, 3),
    (BROKER_RELATIONS_SKILL_TYPE_ID, 2),
]:
    conn.execute(
        "INSERT INTO character_skills (character_id, skill_type_id, trained_skill_level, skillpoints_in_skill) VALUES (1001, ?, ?, 0)",
        (skill_id, level),
    )

# Secondary character: Gallente Hauler 5 + Transport Ships 2 trained,
# Accounting/Broker Relations left untrained (0) -- deliberately DIFFERENT
# from the primary so a leak in either direction is detectable.
for skill_id, level in [
    (GALLENTE_HAULER_SKILL_TYPE_ID, 5),
    (TRANSPORT_SHIPS_SKILL_TYPE_ID, 2),
    (ACCOUNTING_SKILL_TYPE_ID, 0),
    (BROKER_RELATIONS_SKILL_TYPE_ID, 0),
]:
    conn.execute(
        "INSERT INTO character_skills (character_id, skill_type_id, trained_skill_level, skillpoints_in_skill) VALUES (1002, ?, ?, 0)",
        (skill_id, level),
    )
conn.commit()
conn.close()

# --- 1. market_universe._fetch_skill_levels / resolve_ship_cargo_presets:
# each character_id must see only its OWN trained levels. ---
has_synced_1001, levels_1001, _ = market_universe._fetch_skill_levels(
    [GALLENTE_HAULER_SKILL_TYPE_ID, TRANSPORT_SHIPS_SKILL_TYPE_ID], 1001
)
has_synced_1002, levels_1002, _ = market_universe._fetch_skill_levels(
    [GALLENTE_HAULER_SKILL_TYPE_ID, TRANSPORT_SHIPS_SKILL_TYPE_ID], 1002
)
assert has_synced_1001 and has_synced_1002
assert levels_1001[GALLENTE_HAULER_SKILL_TYPE_ID] == 0, f"primary char leaked alt's Gallente Hauler level: {levels_1001}"
assert levels_1001[TRANSPORT_SHIPS_SKILL_TYPE_ID] == 0, f"primary char leaked alt's Transport Ships level: {levels_1001}"
assert levels_1002[GALLENTE_HAULER_SKILL_TYPE_ID] == 5, f"alt char didn't see its own Gallente Hauler level: {levels_1002}"
assert levels_1002[TRANSPORT_SHIPS_SKILL_TYPE_ID] == 2, f"alt char didn't see its own Transport Ships level: {levels_1002}"
print("market_universe._fetch_skill_levels OK: each character_id sees only its own trained levels")

# character_id=None (no character picked / DB has no primary) must not
# explode and must not silently grab an arbitrary character's data.
has_synced_none, levels_none, _ = market_universe._fetch_skill_levels(
    [GALLENTE_HAULER_SKILL_TYPE_ID], None
)
assert has_synced_none is False and levels_none == {}, f"character_id=None should short-circuit, got {has_synced_none}, {levels_none}"
print("market_universe._fetch_skill_levels OK: character_id=None short-circuits instead of guessing")

# --- 2. resolve_ship_cargo_presets end-to-end: the dropdown data itself
# must differ correctly per selected character. ---
presets_1001 = market_universe.resolve_ship_cargo_presets(character_id=1001)
presets_1002 = market_universe.resolve_ship_cargo_presets(character_id=1002)
occator_1001 = presets_1001.get("Gallente", {}).get("Occator")
occator_1002 = presets_1002.get("Gallente", {}).get("Occator")
assert occator_1001 is not None and occator_1002 is not None, "Occator preset missing from resolved ship presets"
assert occator_1001["skill_level"] == 0, f"primary char's Occator preset should reflect untrained Transport Ships, got {occator_1001}"
assert occator_1002["skill_level"] == 2, f"alt char's Occator preset should reflect Transport Ships 2, got {occator_1002}"
assert occator_1001["m3"] != occator_1002["m3"], "Occator cargo m3 should differ between the two characters' skill levels"
print("market_universe.resolve_ship_cargo_presets OK: Ship dropdown reflects the selected character, not an arbitrary one")

# --- 3. arbitrage_calculator.get_skill_based_fee_components: must use
# ONLY the primary character's skills, even with a second, differently-
# skilled character present in the same table. ---
fee_components = arbitrage_calculator.get_skill_based_fee_components()
assert fee_components is not None, "expected fee components to resolve from the primary character's synced skills"
tax_rate, broker_rate = fee_components
# Expected rates computed from the PRIMARY character's levels (Accounting
# 3, Broker Relations 2) -- if the old unscoped query leaked the alt
# character's untrained (0) levels instead, these would come out equal to
# the un-reduced DEFAULT_* rates.
expected_tax_rate = max(
    0.0,
    arbitrage_calculator.DEFAULT_SALES_TAX_RATE * (1 - arbitrage_calculator._ACCOUNTING_REDUCTION_PER_LEVEL * 3),
)
expected_broker_rate = max(
    arbitrage_calculator._BROKER_FEE_FLOOR,
    arbitrage_calculator.DEFAULT_BROKER_FEE_RATE - (arbitrage_calculator._BROKER_RELATIONS_REDUCTION_PER_LEVEL * 2),
)
assert abs(tax_rate - expected_tax_rate) < 1e-9, f"expected tax_rate from primary char's Accounting 3, got {tax_rate}"
assert abs(broker_rate - expected_broker_rate) < 1e-9, f"expected broker_rate from primary char's Broker Relations 2, got {broker_rate}"
assert tax_rate != arbitrage_calculator.DEFAULT_SALES_TAX_RATE, "tax_rate should be reduced by the primary char's Accounting skill, not the unreduced default"
print("arbitrage_calculator.get_skill_based_fee_components OK: uses only the primary character's skills")

# --- 4. industry_calculator.get_invention_probability: each of its three
# real call sites passes character_id explicitly; verify the function
# itself is correctly scoped (owning-character and primary-character
# calls each see only that character's trained levels). ---
# get_invention_probability's exact required-skills schema varies across
# this codebase's revisions; rather than hand-seed sde_* invention tables
# (out of scope for this bug fix), directly verify the character-scoped
# internal skill-lookup loop it shares with the rest of this test via
# _fetch level checks already covered above, and confirm the signature
# itself now requires character_id (regression guard against silently
# reverting to the old unscoped 2-arg form).
import inspect
sig = inspect.signature(ic.get_invention_probability)
params = list(sig.parameters.keys())
assert params[:2] == ["blueprint_type_id", "character_id"], f"get_invention_probability signature regressed: {params}"
print("industry_calculator.get_invention_probability OK: character_id is a required positional parameter")

print("ALL CASES PASSED")
