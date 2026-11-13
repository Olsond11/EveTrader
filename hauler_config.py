"""
hauler_config.py -- manual courier/freight rate config for the
"cheapest hub per material, hauled in" sourcing option in
industry_calculator.price_materials_cheapest_hub (surfaced on the
Production page's shopping list, alongside the existing single-hub
option).

There's no public ESI endpoint for third-party freight pricing (Red Frog
Freight, Push Industries, or your own courier contract), so these rates
are NOT calculated -- they're a flat estimate you set from a real quote.
Stale rates quietly skew which sourcing option looks cheaper (a rate
that's too low makes hauling look better than it really is; too high
makes it look worse), so re-check against an actual contract calculator
periodically rather than treating this as set-once.

Last manually verified: <-- update this whenever you re-check rates

the maintainer, 2026-09-03: these three rates are now user-editable from the
Settings page (see app.py's /settings route) rather than requiring a
source edit -- get_hauler_rates()/set_hauler_rates() below back them
with the app_settings table, and HAULER_RATES stays as the shipped
fallback default for a fresh install that hasn't visited Settings yet.
"""

from db import get_setting, set_setting

HAULER_RATES = {
    "base_fee": 1_000_000,      # flat ISK per contract -- fallback default, overridden by app_settings once set via the Settings page
    "collateral_pct": 0.005,    # % of collateral value -- fallback default, overridden by app_settings once set via the Settings page
    "max_cargo_m3": 60000,      # contract size cap for the service tier you use -- enforced by arbitrage_calculator.calculate_arbitrage_from_cache's freight_mode (per-unit volume available there); NOT enforced by estimate_hauler_fee below (see its docstring)
}

HAULER_BASE_FEE_SETTING_KEY = "hauler_base_fee"
HAULER_COLLATERAL_PCT_SETTING_KEY = "hauler_collateral_pct"
HAULER_MAX_CARGO_M3_SETTING_KEY = "hauler_max_cargo_m3"


def get_hauler_rates():
    """
    Live hauler rates -- each of the three falls back independently to
    HAULER_RATES' shipped default when its app_settings key has never
    been set (or doesn't parse as a float), so a fresh install behaves
    exactly as before, and Settings can be used to override just one
    rate without needing to touch the others.
    """
    def _read(key, default):
        raw = get_setting(key)
        if raw is None:
            return default
        try:
            return float(raw)
        except (TypeError, ValueError):
            return default

    return {
        "base_fee": _read(HAULER_BASE_FEE_SETTING_KEY, HAULER_RATES["base_fee"]),
        "collateral_pct": _read(HAULER_COLLATERAL_PCT_SETTING_KEY, HAULER_RATES["collateral_pct"]),
        "max_cargo_m3": _read(HAULER_MAX_CARGO_M3_SETTING_KEY, HAULER_RATES["max_cargo_m3"]),
    }


def set_hauler_rates(base_fee=None, collateral_pct=None, max_cargo_m3=None):
    """Writes whichever of the three rates are given (not None); omitted
    ones are left at whatever they're currently set to (or the shipped
    default, if never set)."""
    if base_fee is not None:
        set_setting(HAULER_BASE_FEE_SETTING_KEY, str(base_fee))
    if collateral_pct is not None:
        set_setting(HAULER_COLLATERAL_PCT_SETTING_KEY, str(collateral_pct))
    if max_cargo_m3 is not None:
        set_setting(HAULER_MAX_CARGO_M3_SETTING_KEY, str(max_cargo_m3))


def estimate_hauler_fee(cargo_value_isk):
    """
    Flat base fee + a % of the cargo's ISK value, used as the collateral
    basis -- the same base_fee + collateral_pct shape a real courier
    contract is actually priced by.

    Charged PER MATERIAL sourced from a hub other than the build
    location (see price_materials_cheapest_hub), not once for the whole
    shopping list -- in reality you'd likely consolidate everything
    hauled from the same hub into one contract, so this is a
    conservative (upper-bound) per-material estimate rather than a
    precise one. HAULER_RATES["max_cargo_m3"] isn't enforced here (no
    per-item volume data threaded through this call) -- a known
    simplification, same spirit as this app's other documented
    approximations; large shopping lists should be spot-checked against
    a real contract calculator before committing. (Contrast with
    arbitrage_calculator's freight_mode, which DOES have per-unit volume
    on hand and enforces this same cap directly on trade size.)
    """
    rates = get_hauler_rates()
    return rates["base_fee"] + (cargo_value_isk * rates["collateral_pct"])
