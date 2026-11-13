import sys
import types
import tempfile

import test_support
test_support.install_stubs()

# hauler_config.get_hauler_rates() now reads app_settings (the maintainer, 2026-09-03
# Settings-page work) instead of being pure computation over the HAULER_RATES
# dict literal -- needs a real (scratch) schema behind it, same as every
# other test in this suite that touches db.
import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import arbitrage_calculator as ac
import hauler_config

TYPE_ID = 34  # Tritanium
VOLUME_PER_UNIT = 0.01  # small so 60000 m3 cap = 6,000,000 units, easy to exceed via a deep book
ac.get_item_volume = lambda type_id: VOLUME_PER_UNIT

# A deep order book: far more units available than the courier cap allows,
# and far more than a normal ship's cargo_m3 would allow either -- lets us
# tell apart "capped by ship hold", "capped by courier contract", and
# "uncapped" (the bug).
DEEP_QTY = 50_000_000
sell_orders = [{"price": 5.0, "volume_remain": DEEP_QTY, "location_id": 60003760}]
buy_orders = [{"price": 6.0, "volume_remain": DEEP_QTY, "location_id": 60008494}]

courier_cap_units = int(hauler_config.HAULER_RATES["max_cargo_m3"] // VOLUME_PER_UNIT)
print(f"Courier max_cargo_m3={hauler_config.HAULER_RATES['max_cargo_m3']} -> cap of {courier_cap_units:.0f} units at {VOLUME_PER_UNIT} m3/unit")

# --- Freight mode: must be capped at the courier's max_cargo_m3, NOT
# uncapped (the bug) and NOT capped at some arbitrary ship cargo_m3 passed
# in (cargo_m3 is supposed to be ignored entirely in freight mode).
result = ac.calculate_arbitrage_from_cache(
    TYPE_ID, sell_orders, buy_orders, cargo_m3=500, fee_rate=0.02,
    min_profit_margin=0.0, min_fill_value_isk=0.0, freight_mode=True,
)
assert result is not None, "expected a result for a deep, profitable book"
assert result["max_units"] <= courier_cap_units, (
    f"freight-mode max_units ({result['max_units']}) exceeds the courier's "
    f"max_cargo_m3 cap ({courier_cap_units}) -- the bug is still present"
)
assert result["max_units"] == courier_cap_units, (
    f"expected freight-mode to size up to EXACTLY the courier cap ({courier_cap_units}) "
    f"given this deep a book, got {result['max_units']}"
)
print(f"OK: freight-mode result capped at {result['max_units']} units (== courier's max_cargo_m3 cap), not uncapped")

# Confirm cargo_m3=500 (a tiny ship hold) was genuinely IGNORED in freight
# mode -- 500 m3 / 0.01 m3 per unit = only 50,000 units, way below what we
# got above.
ship_cap_units = 500 / VOLUME_PER_UNIT
assert result["max_units"] > ship_cap_units, (
    "freight-mode result looks capped by the ship's cargo_m3 instead of ignoring it"
)
print(f"OK: freight-mode correctly ignored the ship's cargo_m3=500 (would have capped at {ship_cap_units:.0f} units)")

# --- Non-freight mode: unchanged behavior -- still capped by the ship's
# own cargo_m3, not the courier cap.
result_normal = ac.calculate_arbitrage_from_cache(
    TYPE_ID, sell_orders, buy_orders, cargo_m3=500, fee_rate=0.02,
    min_profit_margin=0.0, min_fill_value_isk=0.0, freight_mode=False,
)
assert result_normal is not None
assert result_normal["max_units"] == int(500 // VOLUME_PER_UNIT), (
    f"expected non-freight mode capped at ship cargo_m3, got {result_normal['max_units']}"
)
print(f"OK: non-freight mode still capped at ship cargo_m3=500 -> {result_normal['max_units']} units (unchanged)")

print("ALL CASES PASSED")
