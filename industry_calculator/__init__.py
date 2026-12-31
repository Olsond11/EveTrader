"""
industry_calculator -- build-vs-buy calculator: given one of your owned
blueprints, how much would it actually cost to build the product, and is
that cheaper than just buying it? This is INDUSTRY_PLAN.md's phase 3.

Four activities are supported (per the maintainer, 2026-08-21): plain T1
manufacturing, Material Efficiency research, Time Efficiency research,
and Invention. Reactions are explicitly OUT of scope (the maintainer: "We don't
need to worry about reaction as I can't do that right now") -- copying
is also not built (never requested).

Each activity has different real EVE mechanics, confirmed via
wiki.eveuniversity.org and support.eveonline.com while building this:

- Manufacturing: any owned BPO or BPC. "Runs" scales materials (ME-
  reduced) and product output.
- ME/TE research: BPOs ONLY -- "Material Efficiency Research can only be
  performed on blueprint originals" (support.eveonline.com). No "runs" --
  each job advances the blueprint by exactly ONE level
  (wiki.eveuniversity.org/Research), and (per that same source) job COST
  is the same for every level -- only job DURATION scales per level,
  which this app doesn't estimate (no base blueprint time imported from
  the SDE). See get_research_job/estimate_research_job_cost.
- Invention: BPCs ONLY -- "requires a Tech 1 blueprint copy (BPC) of the
  T2 item you wish to create" (wiki.eveuniversity.org/Invention).
  Probabilistic (not every attempt succeeds), so framed as expected-value
  cost rather than a single deterministic number. Success chance is
  adjusted using this character's REAL trained skill levels when
  resolvable -- see get_invention_probability. An optional decryptor
  (see DECRYPTORS, all 8 in the game) can be selected -- it shifts
  success chance and the resulting BPC's runs/ME/TE, and its own
  purchase cost is priced in as a material line. No decryptor selected
  means the plain no-decryptor chance/BPC, same as before this was added.

Three things get priced/estimated for manufacturing/invention, each
independently approximate to a different degree -- see each function's
own docstring for specifics:

1. Material cost -- cost-basis-first, market-fallback-second (see
   price_materials). This is the most solid number: it's built directly
   on real transaction history (report._get_reconciled_holdings_by_type,
   the same numbers already shown on the Holdings table) or a live order
   book, not an estimate.
2. Install (job) cost -- CCP's real EIV-based formula, but using
   documented DEFAULT rates for facility tax and the SCC surcharge
   (see estimate_install_cost's docstring) rather than your actual
   station's real tax, which this app has no way to know -- confirmed
   while adding get_build_vs_buy's install_cost_override: ESI has no
   endpoint that exposes a structure's real manufacturing tax rate, not
   even for structures your own corp owns. The roughest number of the
   three, but usually the smallest -- and get_build_vs_buy accepts a
   manual install_cost_override for when you actually know the real
   number (checked in-game).
3. Product sell price -- live best-sell at your chosen hub, same as
   every other "what would I get for this" number elsewhere in the app.

Requires sde_import.py to have been run at least once (materials/products
come from sde_blueprint_materials/sde_blueprint_products) and
character_blueprints to be synced (already automatic, see
app._refresh_character_data) for there to be anything to pick from.

--- Package structure (2026-09 split -- see PACKAGING_PLAN.md) ---------
This used to be one flat ~3,200-line industry_calculator.py file. It's
now a package of submodules grouped by concern (constants, pricing,
blueprints, skills, costing, opportunities), purely a physical
reorganization -- every name that used to be reachable as
`industry_calculator.name` (or `import industry_calculator as ic;
ic.name`) still is, re-exported below, and no behavior changed.

The one subtlety worth understanding if you're editing these files: this
codebase's entire regression-test suite monkeypatches functions/constants
directly on this package (e.g. `ic.price_materials = fake_fn`,
`ic.market_browser.get_item_order_book = fake_fn`) to fake out
network/DB calls in tests. That only works because patching
`industry_calculator.X` rewrites THIS __init__.py's copy of X -- it does
NOT reach a submodule's own module-global, so a submodule calling one of
those patched names (even one it defines itself) has to go through
`import industry_calculator as _ic; _ic.X(...)` rather than a bare
`X(...)` call, or the patch would silently have no effect. Each
submodule's own docstring explains this and lists which names it
qualifies this way. The `ic.market_browser.X = fake_fn` style of patch
(swapping a function on a whole dependency module, not on
industry_calculator itself) needs no special handling here -- it works
because every submodule shares the exact same `market_browser`/
`esi_client`/`report` module singletons imported below and in each
submodule.
"""
# Shared dependency modules/functions -- imported here (not just inside
# the submodules) so `industry_calculator.esi_client`,
# `industry_calculator.market_browser`, `industry_calculator.report`,
# etc. keep working exactly as they did when this was one flat file
# (regression tests patch functions directly on these, e.g.
# `ic.market_browser.get_item_order_book = fake_fn`).
import json
import math
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

from db import get_connection, get_primary_character_id, get_setting, set_setting
import esi_client
import hauler_config
import market_browser
import report

from .constants import (
    MANUFACTURING_ACTIVITY_ID,
    TIME_EFFICIENCY_ACTIVITY_ID,
    MATERIAL_EFFICIENCY_ACTIVITY_ID,
    INVENTION_ACTIVITY_ID,
    ACTIVITY_COST_INDEX_NAMES,
    BASE_INVENTED_ME,
    BASE_INVENTED_TE,
    DECRYPTORS,
    HUB_SYSTEM_IDS,
    DEFAULT_FACILITY_TAX_RATE,
    DEFAULT_SCC_SURCHARGE_RATE,
    FACILITY_TAX_RATE_SETTING_KEY,
    SCC_SURCHARGE_RATE_SETTING_KEY,
    get_facility_tax_rate,
    set_facility_tax_rate,
    get_scc_surcharge_rate,
    set_scc_surcharge_rate,
    MARKET_PRICES_CACHE_PATH,
    MARKET_PRICES_CACHE_TTL_SECONDS,
    COST_INDEX_MAX_AGE_SECONDS,
)
from .pricing import (
    _load_adjusted_prices_cache,
    _save_adjusted_prices_cache,
    get_adjusted_prices,
    sync_industry_cost_indices,
    get_cost_index,
    _get_blueprint_system_id,
    _sell_orders_at_hub_station,
    _fill_sell_orders,
    price_materials,
    price_materials_cheapest_hub,
    sale_price,
    at_normal_price,
    short_parts,
    unpriced,
    as_orders,
    cheapest_original,
    price_materials_at_hubs,
    price_ore_option,
    estimate_install_cost,
    estimate_research_job_cost,
    get_sell_fee_rate,
    apply_sell_fees,
)
from .blueprints import (
    list_owned_manufacturing_blueprints,
    ABYSSAL_TRIGLAVIAN_T1_SHIP_HULLS,
    ABYSSAL_BLUEPRINT_NAME_KEYWORDS,
    is_abyssal_blueprint,
    list_owned_blueprints_for_activity,
    _get_character_holdings_at_location,
    _max_runs_for_material,
    get_buildable_now,
    list_owned_bpos_with_invention_potential,
    invention_target_type_ids,
    buildable_products,
    materials_within_reach,
    blueprints_without_times,
)
from .skills import (
    MASS_PRODUCTION_SKILL_ID,
    ADVANCED_MASS_PRODUCTION_SKILL_ID,
    LABORATORY_OPERATION_SKILL_ID,
    ADVANCED_LABORATORY_OPERATION_SKILL_ID,
    SCIENCE_SLOT_ACTIVITY_IDS,
    STILL_OCCUPYING_SLOT_STATUSES,
    _trained_skill_level,
    get_job_slot_status,
    check_activity_skills,
    get_active_jobs_by_product_type,
    get_material_requirements,
    get_material_requirements_for_jobs,
    material_for_job,
    get_invention_materials,
    get_invention_probability,
)
from .job_time import job_seconds
from . import decryptors
from .costing import (
    cost_build_from_type,
    get_build_vs_buy,
    get_research_job,
    get_invention_job,
    _find_inventor_blueprint_type_id,
    get_invention_amortization,
)
from .opportunities import (
    selling,
    first_with_a_price,
    scan_manufacturing_opportunities,
    build_together,
    cost_of_runs,
    combine_opportunities_by_blueprint,
    scan_potential_inventions,
    get_shopping_list,
    get_invention_shopping_list,
)
