"""
industry_calculator.constants -- activity IDs, decryptor/hub reference
data, facility-tax/SCC-surcharge settings, and the on-disk market-prices
cache path. Pulled out of the original flat industry_calculator.py during
the 2026-09 package split (see PACKAGING_PLAN.md) -- purely a physical
move, no behavior changed.

Note on MARKET_PRICES_CACHE_PATH below: it's anchored two directories up
from this file (industry_calculator/constants.py -> industry_calculator/
-> the app's top-level directory) specifically so it still resolves to
the exact same on-disk path it did before this file lived inside a
package -- getting this wrong would silently start a new, empty cache
file next to constants.py instead of reusing the real one.
"""
import os

from db import get_setting, set_setting, DATA_DIR

MANUFACTURING_ACTIVITY_ID = 1  # matches sde_import.ACTIVITY_NAME_TO_ID["manufacturing"]
TIME_EFFICIENCY_ACTIVITY_ID = 3
MATERIAL_EFFICIENCY_ACTIVITY_ID = 4
COPYING_ACTIVITY_ID = 5
INVENTION_ACTIVITY_ID = 8

# activity_id -> the string ESI's /industry/systems/ (and this app's own
# industry_cost_indices table) uses for that activity's cost index. Used
# by estimate_install_cost/estimate_research_job_cost so each activity
# looks up ITS OWN system cost index rather than always assuming
# manufacturing's (a real gap fixed while adding research/invention
# support -- estimate_install_cost used to hardcode "manufacturing" here
# regardless of which activity_id it was actually costing).
ACTIVITY_COST_INDEX_NAMES = {
    MANUFACTURING_ACTIVITY_ID: "manufacturing",
    TIME_EFFICIENCY_ACTIVITY_ID: "researching_time_efficiency",
    MATERIAL_EFFICIENCY_ACTIVITY_ID: "researching_material_efficiency",
    COPYING_ACTIVITY_ID: "copying",
    INVENTION_ACTIVITY_ID: "invention",
}


# A T2 BPC produced by invention with NO decryptor always comes out at
# exactly ME 2% / TE 4% -- confirmed via wiki.eveuniversity.org/Invention
# ("the result will have exactly ME 2% and TE 4%"). Decryptor ME/TE
# modifiers below are added on top of these base values.
BASE_INVENTED_ME = 2
BASE_INVENTED_TE = 4

# All 8 decryptors in the game, static/unchanging data (not something the
# imported SDE tables cover -- decryptor stats are item dogma attributes,
# not blueprint activity data, so this is hardcoded here the same way
# HUB_SYSTEM_IDS/DEFAULT_FACILITY_TAX_RATE above are). Cross-confirmed
# against two independent sources while adding this (wiki.eveuniversity.org
# /Invention and support.eveonline.com's Decryptors article -- both agree
# exactly) plus type_ids from everef.net/market/1873 (one, 34207
# "Optimized Attainment Decryptor", is independently corroborated by a
# real order already in this character's own order_change_log).
#
# probability_modifier is stored as a decimal (0.20 == +20%) to plug
# directly into get_invention_probability's
# "* (1 + decryptor_probability_modifier)" step. run_modifier/me_modifier/
# te_modifier are all ADDITIVE on top of the invention's base product_runs
# (from sde_blueprint_products) and BASE_INVENTED_ME/BASE_INVENTED_TE
# respectively -- confirmed additive via the same EVE University page
# ("Add the values from the decryptor to the base values").
DECRYPTORS = {
    "accelerant": {
        "name": "Accelerant Decryptor", "type_id": 34201,
        "probability_modifier": 0.20, "run_modifier": 1, "me_modifier": 2, "te_modifier": 10,
    },
    "attainment": {
        "name": "Attainment Decryptor", "type_id": 34202,
        "probability_modifier": 0.80, "run_modifier": 4, "me_modifier": -1, "te_modifier": 4,
    },
    "augmentation": {
        "name": "Augmentation Decryptor", "type_id": 34203,
        "probability_modifier": -0.40, "run_modifier": 9, "me_modifier": -2, "te_modifier": 2,
    },
    "parity": {
        "name": "Parity Decryptor", "type_id": 34204,
        "probability_modifier": 0.50, "run_modifier": 3, "me_modifier": 1, "te_modifier": -2,
    },
    "process": {
        "name": "Process Decryptor", "type_id": 34205,
        "probability_modifier": 0.10, "run_modifier": 0, "me_modifier": 3, "te_modifier": 6,
    },
    "symmetry": {
        "name": "Symmetry Decryptor", "type_id": 34206,
        "probability_modifier": 0.0, "run_modifier": 2, "me_modifier": 1, "te_modifier": 8,
    },
    "optimized_attainment": {
        "name": "Optimized Attainment Decryptor", "type_id": 34207,
        "probability_modifier": 0.90, "run_modifier": 2, "me_modifier": 1, "te_modifier": -2,
    },
    "optimized_augmentation": {
        "name": "Optimized Augmentation Decryptor", "type_id": 34208,
        "probability_modifier": -0.10, "run_modifier": 7, "me_modifier": 2, "te_modifier": 0,
    },
}

# /industry/systems/ cost indices are keyed by SOLAR SYSTEM, where market
# orders are per region -- so this map is needed in addition to
# market_universe.HUBS rather than instead of it.
#
# DERIVED from market_universe.TRADE_HUB_IDS, the single place a hub is
# defined. It used to be its own hardcoded list of the same five hubs,
# which is how a hub could end up present for market scans and absent
# for install-cost estimates, with nothing saying so.
import market_universe as _market_universe

HUB_SYSTEM_IDS = {name: ids["system"]
                  for name, ids in _market_universe.TRADE_HUB_IDS.items()}

# --- Install cost estimate assumptions --------------------------------------
# See INDUSTRY_PLAN.md's "How precise..." open question. Exact job cost
# also depends on structure rigs/bonuses and the specific facility's own
# tax rate, neither of which this app tracks (no scope for it). These are
# real, documented EVE values, not guesses -- but WILL be wrong for
# anyone building at a player structure with a non-default tax rate:
#   - facility tax: 0.25% is CCP's fixed NPC-station rate (confirmed via
#     support.eveonline.com's Material Efficiency Research article and
#     wiki.eveuniversity.org/Manufacturing). Player structures range
#     0%-10%, set by the owner.
#   - SCC surcharge: 4%, a flat game-wide addition on EIV added in CCP's
#     2023 industry rework (wiki.eveuniversity.org/Manufacturing).
#   - Alpha clone tax (0.25%, Alpha accounts only) is NOT included here --
#     assumes an Omega/subscribed character.
# Named constants specifically so they're easy to tune by hand if your
# actual station's tax differs from the NPC default.
#
# The maintainer, 2026-09-03: now user-editable from the Settings page rather than
# requiring a source edit -- get_facility_tax_rate()/set_facility_tax_rate()
# and get_scc_surcharge_rate()/set_scc_surcharge_rate() below back these
# with the app_settings table; the two constants stay as the shipped
# fallback defaults (CCP's real NPC-station numbers) for a fresh install
# that hasn't visited Settings yet, and as estimate_install_cost's/
# estimate_research_job_cost's own fallback when called with no explicit
# rate.
DEFAULT_FACILITY_TAX_RATE = 0.0025
DEFAULT_SCC_SURCHARGE_RATE = 0.04

FACILITY_TAX_RATE_SETTING_KEY = "facility_tax_rate"
SCC_SURCHARGE_RATE_SETTING_KEY = "scc_surcharge_rate"


def get_facility_tax_rate():
    """Live facility tax rate, falling back to DEFAULT_FACILITY_TAX_RATE
    when never set (or unparsable) -- see the constants' comment above."""
    raw = get_setting(FACILITY_TAX_RATE_SETTING_KEY)
    if raw is None:
        return DEFAULT_FACILITY_TAX_RATE
    try:
        return float(raw)
    except (TypeError, ValueError):
        return DEFAULT_FACILITY_TAX_RATE


def set_facility_tax_rate(rate):
    set_setting(FACILITY_TAX_RATE_SETTING_KEY, str(rate))


def get_scc_surcharge_rate():
    """Live SCC surcharge rate, falling back to DEFAULT_SCC_SURCHARGE_RATE
    when never set (or unparsable) -- see the constants' comment above."""
    raw = get_setting(SCC_SURCHARGE_RATE_SETTING_KEY)
    if raw is None:
        return DEFAULT_SCC_SURCHARGE_RATE
    try:
        return float(raw)
    except (TypeError, ValueError):
        return DEFAULT_SCC_SURCHARGE_RATE


def set_scc_surcharge_rate(rate):
    set_setting(SCC_SURCHARGE_RATE_SETTING_KEY, str(rate))

# Under DATA_DIR (%APPDATA%\EveTrader\), not up two levels in the project
# root -- see db.migrate_legacy_cache_files() for why, and for the
# one-time move of any cache still at the old path.
MARKET_PRICES_CACHE_PATH = os.path.join(DATA_DIR, "market_prices_cache.json")
MARKET_PRICES_CACHE_TTL_SECONDS = 24 * 60 * 60  # adjusted_price is a slow-moving, CCP-smoothed number

COST_INDEX_MAX_AGE_SECONDS = 7 * 24 * 60 * 60  # "changes slowly" -- see get_cost_index
