import sys, types, tempfile

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import hauler_config
import industry_calculator
import arbitrage_calculator

# --- hauler_config: falls back to HAULER_RATES until set, then reflects new value ---
rates = hauler_config.get_hauler_rates()
assert rates == hauler_config.HAULER_RATES, rates
print("OK: get_hauler_rates() falls back to HAULER_RATES on a fresh install")

# COURIER FEE REMOVED (2026-12-01). hauler_config now carries only
# max_cargo_m3 -- a fact about ships, not a service -- after the maintainer
# dropped the third-party-hauling model he wasn't using. These
# assertions covered base_fee/collateral_pct and have been rewritten
# rather than deleted: what survived still needs testing.
hauler_config.set_hauler_rates(max_cargo_m3=100000)
rates2 = hauler_config.get_hauler_rates()
assert rates2 == {"max_cargo_m3": 100000}, rates2
print("OK: set_hauler_rates(max_cargo_m3=...) is stored and read back")

# The removal itself, asserted. A fee quietly reappearing would put a cost
# into every build estimate for a service that is not bought.
import inspect
params = inspect.signature(hauler_config.set_hauler_rates).parameters
assert set(params) == {"max_cargo_m3"}, (
    f"set_hauler_rates takes {sorted(params)}; the courier fee model was removed, so "
    "cargo capacity is the only hauler setting left")
assert not hasattr(hauler_config, "estimate_hauler_fee"), (
    "estimate_hauler_fee is back -- it priced a third-party service that isn't used")
print("OK: no fee parameters remain on the hauler config")

# (estimate_hauler_fee was tested here. It is gone with the courier fee
# model; its absence is asserted just above, which is the only thing left
# worth checking about it.)

# --- industry_calculator: facility tax / SCC surcharge ---
assert industry_calculator.get_facility_tax_rate() == industry_calculator.DEFAULT_FACILITY_TAX_RATE
assert industry_calculator.get_scc_surcharge_rate() == industry_calculator.DEFAULT_SCC_SURCHARGE_RATE
print("OK: facility tax / SCC surcharge fall back to their shipped defaults on a fresh install")

industry_calculator.set_facility_tax_rate(0.05)
industry_calculator.set_scc_surcharge_rate(0.02)
assert industry_calculator.get_facility_tax_rate() == 0.05
assert industry_calculator.get_scc_surcharge_rate() == 0.02
print("OK: set_facility_tax_rate/set_scc_surcharge_rate persist and are read back live")

# estimate_install_cost/estimate_research_job_cost should pick up the live
# rate when called with no explicit override (the default-argument-binding
# fix) -- exercised indirectly here since both need real SDE/cost-index
# data to run end to end; instead confirm the resolution logic directly by
# checking the functions' own defaults are None (not a stale literal).
import inspect
install_sig = inspect.signature(industry_calculator.estimate_install_cost)
assert install_sig.parameters["facility_tax_rate"].default is None
assert install_sig.parameters["scc_surcharge_rate"].default is None
research_sig = inspect.signature(industry_calculator.estimate_research_job_cost)
assert research_sig.parameters["facility_tax_rate"].default is None
assert research_sig.parameters["scc_surcharge_rate"].default is None
print("OK: estimate_install_cost/estimate_research_job_cost default to None, not a stale literal, so they resolve the live rate at call time")

# --- arbitrage_calculator: fallback sales tax / broker fee ---
assert arbitrage_calculator.get_default_sales_tax_rate() == arbitrage_calculator.DEFAULT_SALES_TAX_RATE
assert arbitrage_calculator.get_default_broker_fee_rate() == arbitrage_calculator.DEFAULT_BROKER_FEE_RATE
print("OK: fallback sales tax / broker fee fall back to their shipped defaults on a fresh install")

arbitrage_calculator.set_default_sales_tax_rate(0.05)
arbitrage_calculator.set_default_broker_fee_rate(0.02)
assert arbitrage_calculator.get_default_sales_tax_rate() == 0.05
assert arbitrage_calculator.get_default_broker_fee_rate() == 0.02
print("OK: set_default_sales_tax_rate/set_default_broker_fee_rate persist and are read back live")

# get_effective_fee_components() should fall through to the LIVE default
# (no skills synced, no journal history on this fresh scratch db).
tax_rate, broker_rate, source = arbitrage_calculator.get_effective_fee_components()
assert source == "default", source
assert tax_rate == 0.05, tax_rate
assert broker_rate == 0.02, broker_rate
print("OK: get_effective_fee_components()'s last-resort fallback reflects the live Settings value, not the shipped constant")

# --- app.get_default_hub/set_default_hub: falls back, then validates against TRADE_HUBS ---
import app as flaskapp
assert flaskapp.get_default_hub() == flaskapp.DEFAULT_HUB
print("OK: get_default_hub() falls back to DEFAULT_HUB on a fresh install")

flaskapp.set_default_hub("Jita")
assert flaskapp.get_default_hub() == "Jita"
print("OK: set_default_hub() persists and is read back live")

# A stale/tampered value that's no longer a real hub falls back to the
# shipped default rather than propagating garbage -- same pattern as
# get_selected_character_id's "saved value falls back to a sane default".
db.set_setting(flaskapp.DEFAULT_HUB_SETTING_KEY, "Not A Real Hub")
assert flaskapp.get_default_hub() == flaskapp.DEFAULT_HUB
print("OK: get_default_hub() falls back to DEFAULT_HUB when the saved value isn't a real hub anymore")

print()
print("ALL SETTINGS GETTER/SETTER CASES PASSED")
