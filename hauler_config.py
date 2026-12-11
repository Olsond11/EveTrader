"""
CARGO CAPACITY ONLY, since 2026-12-01.

This module used to hold a third-party courier fee model as well -- a
flat base fee plus a percentage of cargo value, the shape a real freight
contract is priced by -- and estimate_hauler_fee() applied it in the
shopping list's cheapest-hub sourcing and in Arbitrage's freight mode.
The maintainer asked for it to go: he moves his own goods, so it priced a service
he never buys, and a fee that does not apply is worse than no fee
because it silently penalised sourcing that was actually fine.

What is left is max_cargo_m3, which is NOT a fee. It is how much fits in
the hold, and arbitrage_calculator's freight_mode uses it to cap trade
sizes at something physically possible. That cap survives the removal
because capacity is a fact about ships, not a service.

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
    # How much you can move in one trip. Enforced by
    # arbitrage_calculator.calculate_arbitrage_from_cache's freight_mode,
    # which has per-unit volume on hand and caps trade size with it.
    "max_cargo_m3": 60000,
}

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
        "max_cargo_m3": _read(HAULER_MAX_CARGO_M3_SETTING_KEY, HAULER_RATES["max_cargo_m3"]),
    }


def set_hauler_rates(max_cargo_m3=None):
    """Writes whichever of the three rates are given (not None); omitted
    ones are left at whatever they're currently set to (or the shipped
    default, if never set)."""
    if max_cargo_m3 is not None:
        set_setting(HAULER_MAX_CARGO_M3_SETTING_KEY, str(max_cargo_m3))
