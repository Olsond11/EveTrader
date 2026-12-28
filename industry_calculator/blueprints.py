"""
industry_calculator.blueprints -- owned blueprints/material requirements,
"abyssal" blueprint identification, what's buildable right now from
current holdings, and owned BPOs with invention potential. Pulled out of
the original flat industry_calculator.py during the 2026-09 package split
(see PACKAGING_PLAN.md) -- purely a physical move, no behavior changed.

`import industry_calculator as _ic` below is NOT for reaching sibling
submodules (those are plain `from .other import name`) -- it exists so
calls to the small set of names regression tests monkeypatch directly on
the package (e.g. `ic.list_owned_blueprints_for_activity = fake_fn`) still
see the patched value, even for calls made from within this same file.
Patching `industry_calculator.X` only rewrites the `__init__.py`
re-export copy of X, not this submodule's own module-global. Only the
names confirmed via `grep -rn "ic\\.[A-Za-z_]* *=" regression_tests/` are
qualified this way; everything else is an ordinary unqualified call,
since nothing tests it via monkeypatching today.
"""
import math
import time

from db import get_connection
import report

import industry_calculator as _ic
from .constants import (
    MANUFACTURING_ACTIVITY_ID,
    TIME_EFFICIENCY_ACTIVITY_ID,
    MATERIAL_EFFICIENCY_ACTIVITY_ID,
    INVENTION_ACTIVITY_ID,
)
# skills.py imports nothing from this module, so this direction is safe.
from .skills import STILL_OCCUPYING_SLOT_STATUSES

# ---------------------------------------------------------------------------
# Owned blueprints + material requirements
# ---------------------------------------------------------------------------

def list_owned_manufacturing_blueprints():
    """Back-compat thin wrapper -- see list_owned_blueprints_for_activity."""
    return _ic.list_owned_blueprints_for_activity(MANUFACTURING_ACTIVITY_ID)


# ---------------------------------------------------------------------------
# "Abyssal" blueprint identification -- the maintainer, 2026-08-28: "add a checkbox
# under production tab, where I can exclude abyssal blueprint copies if I
# want."
#
# ESI's character_blueprints endpoint has no field marking a blueprint's
# origin at all -- there's nothing to auto-detect from the API. This has
# to be a NAME match instead, against the specific, real item families
# that are genuinely Abyssal-Deadspace-sourced blueprint copies (researched
# 2026-08-28 via wiki.eveuniversity.org, since the maintainer's own owned blueprints
# don't currently include any of these to test against directly):
#
#   - Triglavian Tech I ship hulls -- "There are no blueprint originals
#     for Triglavian items, nor are there Loyalty Point stores that sell
#     them. Instead, blueprint copies for Tech I ships, weapons, and
#     munitions must be acquired in Abyssal Deadspace."
#     (wiki.eveuniversity.org/Triglavian_Collective) -- Damavik, Kikimora,
#     Vedmak, Rodiva, Drekavac, Leshak. (T2 Triglavian ships are produced
#     via INVENTION from these T1 BPCs rather than looted directly, but
#     the invention INPUT is still one of these blueprints, so excluding
#     the T1 BPC here also keeps it out of the Invention tab's dropdown --
#     nothing extra needed to cover the T2 side.)
#   - Entropic Disintegrators (their weapons, every size/meta/faction
#     variant -- "Entropic Disintegrator" appears in every variant's
#     name, e.g. "Veles Heavy Entropic Disintegrator").
#   - Exotic Plasma (their ammunition, every damage type/size -- "Exotic
#     Plasma" appears in every variant's name, e.g. "Baryon Exotic
#     Plasma M").
#   - Mutadaptive Remote Armor Repairer / Perun Heavy Mutadaptive Remote
#     Armor Repairer (their logi modules -- "Mutadaptive" is unique to
#     this family).
#   - "Glorified" mutaplasmid blueprints -- the only mutaplasmid tier
#     that's craftable at all (every other tier is pure loot, no
#     blueprint exists); every one is named "Glorified <effect>
#     Mutaplasmid Blueprint" (e.g. "Glorified Gravid Damage Control
#     Mutaplasmid Blueprint").
#
# A name match means this can only catch what's on this list -- it won't
# flag something genuinely Abyssal-sourced that isn't covered above, but
# it also can't false-positive on an unrelated blueprint that merely
# shares a word with one of these.
ABYSSAL_TRIGLAVIAN_T1_SHIP_HULLS = ["Damavik", "Kikimora", "Vedmak", "Rodiva", "Drekavac", "Leshak"]
ABYSSAL_BLUEPRINT_NAME_KEYWORDS = ["Entropic Disintegrator", "Exotic Plasma", "Mutadaptive", "Mutaplasmid"]


def is_abyssal_blueprint(blueprint_name):
    """
    True if `blueprint_name` (an owned blueprint's item name, e.g.
    list_owned_blueprints_for_activity's blueprint_name field) is one of
    the specific Abyssal-Deadspace-sourced blueprint families documented
    in the module comment directly above -- see that comment for exactly
    what's covered, why name-matching is the only option (ESI has no
    origin field), and where this list came from.
    """
    if blueprint_name is None:
        return False
    if any(keyword in blueprint_name for keyword in ABYSSAL_BLUEPRINT_NAME_KEYWORDS):
        return True
    return any(blueprint_name.startswith(hull + " ") for hull in ABYSSAL_TRIGLAVIAN_T1_SHIP_HULLS)


# ---------------------------------------------------------------------------
# OWNED-BLUEPRINT SOURCE (the maintainer, 2026-10-02: corp hangars)
#
# Four queries in this module list owned blueprints, and all four had
# `FROM character_blueprints cb` hardcoded. Corp-owned blueprints live in
# their own table (see Schema.sql for why they can't just be rows in
# character_blueprints), so all four need to read from the union of the
# two -- and they need to agree about it, or the Opportunities scan would
# rank a blueprint the Manufacture dropdown can't even offer.
#
# Hence one builder. It returns a drop-in replacement for that FROM
# fragment, aliased `cb` so every column reference downstream
# (cb.material_efficiency, cb.quantity, cb.runs...) is unchanged, plus the
# params it needs. The two halves present a uniform column list with
# NULLs filling the gaps: character rows have no corporation_id, corp rows
# have no character_id, and the LEFT JOINs on characters/corporations
# resolve whichever one is set.
# ---------------------------------------------------------------------------

_BLUEPRINT_SOURCE_COLUMNS = (
    "item_id, type_id, location_id, quantity, material_efficiency, "
    "time_efficiency, runs"
)


# WHAT COUNTS AS A BLUEPRINT ORIGINAL (the maintainer, 2026-10-06: "one of my
# blueprints is not showing up, Prototype cloaking").
#
# ESI's blueprint `quantity` is a three-way flag, not a count:
#   -1  an original
#   -2  a copy
#   >0  "a stack of blueprint originals fresh from the market (e.g. no
#       activities performed on them yet)" -- CCP's own wording
#
# Everything here used to test `quantity == -1` and so read that third
# case as a COPY. On the maintainer's data that silently mis-typed 19 blueprints
# (6 personal, 13 corp), all of them with runs = -1, which independently
# says original. They vanished from the ME and TE research tabs and from
# Potential Inventions -- all three filter to originals -- and showed up
# labelled "BPC" on the Manufacture tab. Prototype Cloaking Device I
# Blueprint is one of them, and it has real invention products, so
# Potential Inventions was exactly where he'd have gone looking.
#
# A stack of more than one is still reported as a single row here: you
# have to unstack a blueprint before researching it anyway, so "how many
# are in the stack" isn't a question any of these views asks.
def is_blueprint_original(quantity):
    """True for a BPO, including an un-researched stack fresh from market."""
    return quantity == -1 or (quantity is not None and quantity > 0)


# The same rule as SQL, for the queries that filter to originals. Aliased
# `cb` to match _owned_blueprint_source's output.
BLUEPRINT_ORIGINAL_SQL = "(cb.quantity = -1 OR cb.quantity > 0)"


# BLUEPRINTS LOCKED IN A RUNNING JOB (the maintainer, 2026-10-25: "Is there a way
# to distinguish if a blueprint or blueprint copy is being used vs
# available? Opportunities appears to be including them as usable when
# they are currently in a job").
#
# ESI keeps listing a blueprint in /blueprints while it is installed in a
# job -- it is still yours, it is just not available -- so every view
# that asked "what do I own" counted blueprints that cannot start
# anything. A BPO is locked for the job's duration; a BPC installed into
# a job is gone from the hangar as a usable copy and its runs are spent
# on delivery.
#
# The job's own `blueprint_id` is the owned instance's item_id, which is
# what makes the link exact rather than a guess by type. Jobs are matched
# on the same statuses that occupy a production slot: active and paused
# are obviously running, and `ready` means finished but not yet
# delivered -- the blueprint is still attached to the job until you
# collect it, so it is still not available.
def get_blueprint_item_ids_in_use(cur, character_id=None):
    """
    {item_id: end_date} for every owned blueprint instance currently
    installed in a job.

    Corp jobs are included unconditionally rather than scoped to the
    selected character: a corp blueprint locked by an alt's job is just
    as unavailable to this character as one locked by their own, and the
    question here is "can this blueprint start a job", not "whose job is
    it". That is deliberately a wider net than the slot counting in
    skills.py, which really is about one character's own slots.

    A job whose blueprint_id is NULL contributes nothing -- older rows
    synced before the column existed, and a few ESI records that omit
    it. It can't be matched to an instance, and excluding every
    blueprint of that type instead would hide blueprints that are
    genuinely free.
    """
    statuses = ",".join("?" for _ in STILL_OCCUPYING_SLOT_STATUSES)
    cur.execute(f"""
        SELECT blueprint_id, MAX(end_date) FROM (
            SELECT blueprint_id, end_date FROM character_industry_jobs
            WHERE blueprint_id IS NOT NULL AND status IN ({statuses})
            UNION ALL
            SELECT blueprint_id, end_date FROM corporation_industry_jobs
            WHERE blueprint_id IS NOT NULL AND status IN ({statuses})
        ) GROUP BY blueprint_id
    """, (*STILL_OCCUPYING_SLOT_STATUSES, *STILL_OCCUPYING_SLOT_STATUSES))
    return {row[0]: row[1] for row in cur.fetchall()}


def _owned_blueprint_source(character_id=None, corp_ids=()):
    """
    (sql_fragment, params) for the FROM clause of an owned-blueprint
    query, aliased `cb`.

    character_id, if given, filters the character half to that one
    character -- the same filter the callers used to apply with their own
    `AND cb.character_id = ?`, moved inside the subquery. That move is
    required, not cosmetic: applied OUTSIDE the union it would also
    exclude every corp row, since corp rows have a NULL character_id and
    `NULL = ?` is never true. A `character_id = ? OR corporation_id IN
    (...)` outer clause would work too but has to repeat the corp list,
    and gets subtly wrong the moment a caller adds its own WHERE.

    corp_ids empty (the toggle is off, or the character's corp is unknown)
    omits the corp half of the union entirely rather than emitting `IN ()`
    -- which SQLite accepts but which would still cost a scan of
    corporation_blueprints to match nothing.

    The `item_id NOT IN (SELECT item_id FROM character_blueprints)` guard
    is the same staleness dedupe used for assets: a blueprint moved into
    the corp hangar keeps its globally-unique item_id, and the two tables'
    syncs can succeed independently, so the same blueprint can sit in both
    for a cycle. Listing it twice would show a duplicate row in every
    dropdown and double-count its runs in Buildable Now.
    """
    char_where = " WHERE character_id = ?" if character_id is not None else ""
    char_params = (character_id,) if character_id is not None else ()
    char_half = (
        f"SELECT {_BLUEPRINT_SOURCE_COLUMNS}, character_id, NULL AS corporation_id "
        f"FROM character_blueprints{char_where}"
    )
    if not corp_ids:
        return f"({char_half}) cb", char_params

    placeholders = ",".join("?" * len(corp_ids))
    corp_half = (
        f"SELECT {_BLUEPRINT_SOURCE_COLUMNS}, NULL AS character_id, corporation_id "
        f"FROM corporation_blueprints "
        f"WHERE corporation_id IN ({placeholders}) "
        f"AND item_id NOT IN (SELECT item_id FROM character_blueprints)"
    )
    return f"({char_half} UNION ALL {corp_half}) cb", (*char_params, *tuple(corp_ids))


def _blueprint_owner_fields(character_id, character_name, corporation_id, corporation_name):
    """
    The owner half of a blueprint dict, shared by all four listing
    functions so they describe ownership identically.

    character_name/corporation_name keep meaning exactly what they say --
    a corp-owned blueprint has character_name None, not a corp name
    smuggled into a character field. owner_name is the display label, and
    it's what templates should render: it marks corp rows explicitly
    ("Main Corp (corp)") because "Owned by Main Corp" on its own reads
    like a character with an odd name, and the distinction matters -- a
    corp blueprint is one anybody with the right role can consume out from
    under you.
    """
    if corporation_id is not None:
        name = corporation_name or f"Corporation #{corporation_id}"
        return {
            "character_id": None,
            "character_name": None,
            "corporation_id": corporation_id,
            "corporation_name": name,
            "is_corp_owned": True,
            "owner_name": f"{name} (corp)",
        }
    resolved = character_name or (f"Character {character_id}" if character_id is not None else None)
    return {
        "character_id": character_id,
        "character_name": resolved,
        "corporation_id": None,
        "corporation_name": None,
        "is_corp_owned": False,
        "owner_name": resolved,
    }


def list_owned_blueprints_for_activity(activity_id, exclude_abyssal=False, character_id=None):
    """
    Owned blueprint INSTANCES (character_blueprints -- item_id is the
    unique per-copy ID, so owning the same blueprint type twice, e.g. a
    BPO plus a BPC, correctly gives two separate rows here) eligible for
    the given activity. Eligibility differs by activity per real EVE
    mechanics (confirmed via support.eveonline.com and
    wiki.eveuniversity.org while adding research/invention support --
    see module docstring):

    - Manufacturing: any owned BPO or BPC with an imported manufacturing
      recipe. A blueprint you own but sde_import.py hasn't been run for
      yet (or that genuinely has no manufacturing activity, e.g. a pure
      reaction formula) is naturally excluded by the join rather than
      shown broken.
    - ME/TE research (activity_id 4/3): BPOs ONLY ("Material Efficiency
      Research can only be performed on blueprint originals" --
      support.eveonline.com; same rule for Time Efficiency). Gated on
      having a MANUFACTURING recipe, not a research recipe -- ME/TE
      research applies to virtually every manufacturable BPO, while the
      SDE's own research-material rows are a narrow, real but rare case
      (T2 ship BPOs needing R&D databank items) this app doesn't
      special-case for; see get_research_job's docstring.
    - Invention (activity_id 8): BPCs ONLY, with runs remaining --
      invention "requires a Tech 1 blueprint copy (BPC) of the T2 item
      you wish to create" (wiki.eveuniversity.org/Invention). Gated on
      having an invention recipe (the base T1 item you can invent FROM),
      which per this app's own imported SDE data only ~1,116 of ~4,500
      blueprints have.

    exclude_abyssal, if True, drops every row whose blueprint_name
    matches is_abyssal_blueprint above -- the maintainer's "exclude Abyssal
    blueprint copies" checkbox on the Production page. Defaults to False
    so every other/existing caller is unaffected.

    character_id, if given, restricts to that one character's own
    blueprints (the maintainer, 2026-09-02: "change the entire production page to
    be a character select screen" -- the whole page now scopes to one
    character at a time, so this is filtered at the query level rather
    than every caller filtering the full-account list afterward).
    Defaults to None (every synced character, the original behavior) so
    every other/existing caller is unaffected.
    """
    conn = get_connection()
    cur = conn.cursor()
    corp_ids = report._corp_ids_in_scope(cur, character_id)
    source, source_params = _owned_blueprint_source(character_id, corp_ids)

    if activity_id == MANUFACTURING_ACTIVITY_ID:
        cur.execute(f"""
            SELECT
                cb.item_id, cb.type_id, bp_item.name AS blueprint_name,
                cb.material_efficiency, cb.time_efficiency, cb.quantity, cb.runs,
                cb.location_id, st.name AS location_name,
                sbp.product_type_id, prod_item.name AS product_name,
                cb.character_id, c.name AS character_name,
                cb.corporation_id, co.name AS corporation_name,
                sbp.quantity AS product_quantity
            FROM {source}
            JOIN items bp_item ON cb.type_id = bp_item.type_id
            JOIN sde_blueprint_products sbp
                ON sbp.blueprint_type_id = cb.type_id AND sbp.activity_id = ?
            LEFT JOIN items prod_item ON sbp.product_type_id = prod_item.type_id
            LEFT JOIN stations st ON cb.location_id = st.location_id
            LEFT JOIN characters c ON c.character_id = cb.character_id
            LEFT JOIN corporations co ON co.corporation_id = cb.corporation_id
            ORDER BY bp_item.name
        """, (*source_params, activity_id))
    elif activity_id in (TIME_EFFICIENCY_ACTIVITY_ID, MATERIAL_EFFICIENCY_ACTIVITY_ID):
        cur.execute(f"""
            SELECT
                cb.item_id, cb.type_id, bp_item.name AS blueprint_name,
                cb.material_efficiency, cb.time_efficiency, cb.quantity, cb.runs,
                cb.location_id, st.name AS location_name,
                sbp.product_type_id, prod_item.name AS product_name,
                cb.character_id, c.name AS character_name,
                cb.corporation_id, co.name AS corporation_name,
                sbp.quantity AS product_quantity
            FROM {source}
            JOIN items bp_item ON cb.type_id = bp_item.type_id
            JOIN sde_blueprint_products sbp
                ON sbp.blueprint_type_id = cb.type_id AND sbp.activity_id = ?
            LEFT JOIN items prod_item ON sbp.product_type_id = prod_item.type_id
            LEFT JOIN stations st ON cb.location_id = st.location_id
            LEFT JOIN characters c ON c.character_id = cb.character_id
            LEFT JOIN corporations co ON co.corporation_id = cb.corporation_id
            WHERE {BLUEPRINT_ORIGINAL_SQL}
            ORDER BY bp_item.name
        """, (*source_params, MANUFACTURING_ACTIVITY_ID))
    elif activity_id == INVENTION_ACTIVITY_ID:
        cur.execute(f"""
            SELECT DISTINCT
                cb.item_id, cb.type_id, bp_item.name AS blueprint_name,
                cb.material_efficiency, cb.time_efficiency, cb.quantity, cb.runs,
                cb.location_id, st.name AS location_name,
                sbp.product_type_id, prod_item.name AS product_name,
                cb.character_id, c.name AS character_name,
                cb.corporation_id, co.name AS corporation_name,
                sbp.quantity AS product_quantity
            FROM {source}
            JOIN items bp_item ON cb.type_id = bp_item.type_id
            JOIN sde_blueprint_materials sbm
                ON sbm.blueprint_type_id = cb.type_id AND sbm.activity_id = ?
            LEFT JOIN sde_blueprint_products sbp
                ON sbp.blueprint_type_id = cb.type_id AND sbp.activity_id = ?
            LEFT JOIN items prod_item ON sbp.product_type_id = prod_item.type_id
            LEFT JOIN stations st ON cb.location_id = st.location_id
            LEFT JOIN characters c ON c.character_id = cb.character_id
            LEFT JOIN corporations co ON co.corporation_id = cb.corporation_id
            WHERE cb.quantity = -2 AND cb.runs > 0
            ORDER BY bp_item.name
        """, (*source_params, activity_id, activity_id))
    else:
        conn.close()
        raise ValueError(f"Unsupported activity_id: {activity_id}")

    rows = cur.fetchall()

    # A CORP BLUEPRINT'S location_id IS ITS OFFICE'S OWN item_id, NOT A
    # STATION (the maintainer, 2026-10-04: "this should also be looking at corp
    # holdings as well").
    #
    # Corp assets hang off an Office item, so ESI reports a corp
    # blueprint's location as that Office's item_id -- a number matching
    # no row in `stations`, which is why the LEFT JOIN above leaves it
    # rendering as "Structure #1055882378119 (no access)". That id then
    # gets compared against real station ids all over this module and can
    # never match one, so:
    #   - Buildable Now listed a phantom station in its picker holding
    #     nearly every corp blueprint, and reported ZERO materials
    #     reachable there -- _get_character_holdings_at_location resolves
    #     assets UP to their root station, and no asset's root is ever an
    #     Office item_id. Measured on the maintainer's data: 406 of his 416
    #     manufacturing blueprints sat under that phantom entry showing
    #     "Max runs 0" on every row, while the 268 material types they
    #     needed sat at the station that Office is actually in;
    #   - _get_blueprint_system_id couldn't place the blueprint either, so
    #     install-cost indices quietly fell back to the priced hub's
    #     system instead of where the job would really run.
    #
    # Resolved HERE rather than in each caller on purpose: location_id on
    # a returned row now always means a real place, so the station picker,
    # the materials check and the cost indices cannot disagree about where
    # a blueprint is. (scan_shopping_list walks the same map on its own
    # raw query and never calls this function, so the two agree rather
    # than double-resolving.)
    #
    # An Office that can't be resolved -- its asset row hasn't synced, or
    # the corp sync is failing -- keeps the raw id exactly as before this
    # change: left unplaceable rather than guessed at.
    corp_location_map = report.resolve_corp_asset_locations(cur, corp_ids) if corp_ids else {}
    # A blueprint's location_id names its CONTAINER, so the map's entry
    # for it describes where that container is and whether the walk ABOVE
    # the container crosses a wrap -- it can't tell us the container is
    # itself the wrap. See corp_unusable_container_item_ids.
    unusable_containers = report.corp_unusable_container_item_ids(cur, corp_ids) if corp_ids else set()

    locations = []
    resolved_ids = set()
    for r in rows:
        location_id, in_asset_safety = r[7], False
        if r[13] is not None:
            root, in_asset_safety = corp_location_map.get(r[7], (None, False))
            in_asset_safety = in_asset_safety or r[7] in unusable_containers
            if root is not None and root != r[7]:
                location_id = root
                resolved_ids.add(root)
        locations.append((location_id, in_asset_safety))

    # Names for the stations the walk just introduced. A plain lookup
    # against the table market_universe already caches, NOT
    # get_station_name() -- that one calls out to ESI on a miss, and a
    # listing function the Production page runs on every render must not
    # make a network request.
    resolved_names = {}
    if resolved_ids:
        placeholders = ",".join("?" * len(resolved_ids))
        cur.execute(f"SELECT location_id, name FROM stations WHERE location_id IN ({placeholders})",
                    tuple(resolved_ids))
        resolved_names = dict(cur.fetchall())

    # Which of these are locked in a running job right now. Resolved
    # here, once, so every caller (Opportunities, Buildable Now, the
    # shopping list) agrees about what is actually available instead of
    # each deciding for itself -- see get_blueprint_item_ids_in_use.
    in_use = get_blueprint_item_ids_in_use(cur)
    conn.close()

    return [
        {
            "item_id": r[0], "type_id": r[1], "blueprint_name": r[2],
            "material_efficiency": r[3], "time_efficiency": r[4],
            "quantity": r[5], "is_bpo": is_blueprint_original(r[5]), "runs": r[6],
            # Almost every BPC's runs is a real positive count that goes
            # down as it's used -- but ESI genuinely returns runs == -1
            # for a small number of real "unlimited runs" BPCs too (some
            # event/tournament-prize copies never expire, confirmed while
            # tracking down a bug report where one of these showed up as
            # "-1 runs left" and even broke an HTML max="-1" attribute on
            # the Opportunities page). runs_unlimited flags that case
            # specifically so display code doesn't have to keep
            # re-deriving "is this BPC's runs count real" from a bare
            # `== -1` check that would otherwise look identical to a BPO
            # -- is_bpo (from `quantity`) and runs_unlimited (from `runs`)
            # are independent facts about two different ESI fields.
            "runs_unlimited": r[6] == -1,
            "location_id": locations[i][0],
            "location_name": (resolved_names.get(locations[i][0])
                              if locations[i][0] != r[7] else r[8])
                             or r[8] or f"Location #{locations[i][0]}",
            # True only for a CORP blueprint inside an Asset Safety Wrap:
            # owned, with a real location, but unusable until it's
            # delivered and paid for. Surfaced rather than filtered out
            # here so a caller that merely LISTS blueprints still shows
            # it, while get_buildable_now -- which claims you can build --
            # leaves it out.
            "in_asset_safety": locations[i][1],
            # Installed in a job, so owned but not available: it can't
            # start anything until that job delivers. Surfaced rather
            # than filtered out, same reasoning as in_asset_safety just
            # above -- a row that silently disappears is harder to
            # understand than one that says why it's unavailable, and
            # in_use_until answers "when do I get it back".
            "in_use": r[0] in in_use,
            "in_use_until": in_use.get(r[0]),
            "product_type_id": r[9],
            "product_name": r[10] or (f"type_id {r[9]}" if r[9] is not None else None),
            # UNITS PRODUCED PER RUN -- sde_blueprint_products.quantity, not to
            # be confused with cb.quantity above (r[5]), which is the
            # blueprint's own BPO/BPC sentinel. Added 2026-10-03: without it
            # scan_manufacturing_opportunities had no way to know a run makes
            # more than one item and was comparing ONE unit's sale price
            # against a WHOLE RUN's cost, so every ammo/charge/drone blueprint
            # read as a ~98% loss. Defaults to 1 for a blueprint with no
            # products row rather than 0, so a missing SDE row can never zero
            # out revenue.
            "product_quantity": r[15] if r[15] else 1,
            **_blueprint_owner_fields(r[11], r[12], r[13], r[14]),
        }
        for i, r in enumerate(rows)
        if not (exclude_abyssal and is_abyssal_blueprint(r[2]))
    ]


def _get_character_holdings_at_location(character_id, location_id):
    """
    {type_id: quantity} for everything this ONE character can reach that,
    after walking up any container/ship/hangar-division nesting, ends up
    sitting at exactly this station/structure location_id.

    "Can reach" rather than "owns" since 2026-10-02: this now also counts
    that character's own CORPORATION's hangar at the same location, when
    the corp toggle is on. The name is kept as-is because it's referenced
    from get_buildable_now and several tests, and because the scoping
    question it describes -- one character's reachable stock, never
    another's -- is unchanged. Built for
    get_buildable_now (the maintainer, 2026-09-01: "show what I can manufacture
    with the items I currently own") -- a build needs its materials
    physically at the same place as the blueprint, so this can't reuse
    price_materials' sourcing (which pools every synced character's
    stock account-wide with no location filter at all -- see
    price_materials' own docstring/report._get_reconciled_holdings_by_type)
    or report._get_holdings_location_breakdown (same account-wide pooling,
    plus it only walks types already present in a *cost-basis* holdings
    dict, not "give me everything one character owns here").

    The containment walk itself mirrors
    report._get_holdings_location_breakdown's own resolve_root closure
    (same bounded-depth logic, confirmed correct there against real ESI
    location_type values: "station"/"other" are already real places,
    "solar_system" is floating in space rather than a hangar, and "item"
    means location_id is actually some OTHER asset's own item_id that has
    to be walked up in turn) -- just scoped to one character's own
    character_assets rows instead of pooling every synced character's
    into one parent map. That scoping matters here specifically: two
    characters could each have an item_id that happens to collide as a
    dict key only in theory (ESI item_ids are globally unique), but more
    importantly an unscoped walk could resolve character A's assets
    through a container that's actually character B's, silently crediting
    the wrong character with materials they can't touch.

    location_id here is always a real station/structure id. For a
    CHARACTER blueprint that's what ESI reports directly -- the blueprint
    endpoint doesn't nest personal blueprints inside containers the way
    the asset endpoint does for arbitrary items. For a CORP blueprint it
    is NOT: ESI gives the owning Office's item_id, which
    list_owned_blueprints_for_activity now walks up to the real station
    before returning the row (see the long comment there). That walk is
    what makes this function's answer meaningful for corp blueprints at
    all -- compared against a raw Office item_id, the resolved roots
    below could never match and every corp blueprint read as having no
    materials whatsoever.
    """
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        "SELECT item_id, type_id, location_id, location_type, quantity "
        "FROM character_assets WHERE character_id = ?",
        (character_id,),
    )
    asset_rows = cur.fetchall()

    # Corp hangar (the maintainer, 2026-10-02), scoped to THIS character's own
    # corporation and gated on the toggle -- report._corp_ids_in_scope is
    # the single place that decides both, so Buildable Now and the
    # shopping lists can't disagree about which corps count.
    #
    # Corp rows are appended to the SAME list, which matters for the
    # containment walk below and isn't just tidiness: a corp hangar
    # routinely holds materials inside containers, and the walk can only
    # resolve a nested item if its parent is in the parent map. A map
    # built from this character's rows alone would hit an unknown parent
    # and stop at the container's item_id, which never equals a station
    # location_id -- so every containerised corp material would be
    # silently dropped rather than counted at the station it's in.
    #
    # The docstring's warning about not pooling OTHER characters' assets
    # into this map still holds and isn't violated here: this character's
    # own items plus their own corp's items is exactly the set of things
    # this character can actually reach at a station, which is the
    # question Buildable Now is asking.
    corp_ids = report._corp_ids_in_scope(cur, character_id)
    if corp_ids:
        placeholders = ",".join("?" * len(corp_ids))
        # Same staleness dedupe as report._get_untracked_asset_qty_by_type
        # -- an item_id can briefly sit in both tables after a move into
        # the corp hangar if only one of the two syncs succeeded. See that
        # function for the full reasoning on why double-counting here is
        # the dangerous direction.
        cur.execute(f"""
            SELECT item_id, type_id, location_id, location_type, quantity
            FROM corporation_assets
            WHERE corporation_id IN ({placeholders})
              AND item_id NOT IN (SELECT item_id FROM character_assets)
        """, corp_ids)
        corp_asset_rows = cur.fetchall()
        # Drop anything wrapped in asset safety (2026-10-03). It's genuinely
        # owned and it has a real quantity, but it can't go into a build until
        # it's delivered and paid for, so counting it here would say "you can
        # build N runs" for materials that aren't reachable. The maintainer's data had
        # 247 item types sitting in wraps.
        safety_map = report.resolve_corp_asset_locations(cur, corp_ids)
        corp_asset_rows = [
            r for r in corp_asset_rows
            if not safety_map.get(r[0], (None, False))[1]
        ]
        asset_rows = asset_rows + corp_asset_rows

    conn.close()

    parent_by_item_id = {
        item_id: (loc_id, loc_type)
        for item_id, _, loc_id, loc_type, _ in asset_rows
    }

    def resolve_root(loc_id, loc_type, depth=0):
        if loc_type != "item" or depth >= 5:
            return loc_id
        parent = parent_by_item_id.get(loc_id)
        if parent is None:
            return loc_id
        return resolve_root(parent[0], parent[1], depth + 1)

    quantities = {}
    for _item_id, type_id, loc_id, loc_type, quantity in asset_rows:
        if resolve_root(loc_id, loc_type) != location_id:
            continue
        quantities[type_id] = quantities.get(type_id, 0) + quantity
    return quantities


def _max_runs_for_material(base_quantity, modifier, have):
    """
    Largest N (>= 0) for which CCP's real ME formula for this ONE
    material -- max(N, ceil(round(N * base_quantity * modifier, 2))) --
    doesn't exceed `have` units on hand. Used by get_buildable_now
    instead of the naive `have // (1-run requirement)` shortcut that used
    to under-count buildable runs (see that function's own comment for
    the bug this replaced).

    Binary search rather than a closed-form solve, since the ceil/round
    steps make this formula not cleanly invertible -- but it's cheap:
    needed(N) >= N always (the max(N, ...) floor), so the true answer can
    never exceed `have` itself, which bounds the search tightly with no
    padding guess and no extra DB round-trips (everything here is pure
    arithmetic against the SAME base_quantity/modifier the one 1-run
    get_material_requirements call already fetched).

    Returns None if base_quantity isn't a real constraint (<= 0 -- should
    never happen for a real SDE row, but this is the same "don't divide
    by a constraint that isn't one" case get_buildable_now's caller
    already guards for downstream).
    """
    if base_quantity <= 0:
        return None
    if have <= 0:
        return 0
    lo, hi = 0, have
    best = 0
    while lo <= hi:
        mid = (lo + hi) // 2
        needed = max(mid, math.ceil(round(mid * base_quantity * modifier, 2))) if mid > 0 else 0
        if needed <= have:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def get_buildable_now(character_id, location_id, activity_id=MANUFACTURING_ACTIVITY_ID,
                      exclude_abyssal=False, in_use_breakdown=None):
    """
    "What can I manufacture right now with materials I already have,
    without buying anything?" (the maintainer, 2026-09-01) -- scoped to ONE
    character's owned blueprints AND that same character's materials
    sitting at ONE station, per the maintainer's explicit direction: pooling across
    characters or locations would suggest builds that aren't actually
    possible (a blueprint at Jita can't consume ore sitting on an alt in
    Amarr).

    For every blueprint this character owns at this station eligible for
    activity_id (via list_owned_blueprints_for_activity -- manufacturing
    by default; ME/TE/invention all accept blueprints, not raw materials,
    so "buildable" doesn't really apply to them the same way, but the
    activity_id param is left open in case that changes):

    Multiple owned COPIES of the identical blueprint (same type_id AND
    same material_efficiency -- the maintainer, 2026-09-02, same "don't blend
    across different ME levels" rule as combine_opportunities_by_blueprint)
    at this station are combined into ONE row rather than shown
    separately. This isn't just a display convenience: two BPCs of the
    same blueprint draw from the SAME pile of on-hand materials, so
    materials-limited runs has to be computed ONCE per group against the
    shared holdings, not once per copy and then summed (that would
    double-count -- two independently-computed "3 runs possible" numbers
    don't mean 6 runs are actually buildable if there's only enough
    material for 3 total).

    - max_runs is capped by whichever binds first: on-hand materials
      (floor(have / need-per-run) for the tightest material, checked once
      against the group's shared holdings) or the combined group's own
      remaining runs (every BPC in the group's runs summed together, or
      unlimited if ANY copy in the group is a BPO or an unlimited-runs
      BPC -- a group with 500 units of everything but only 2+3=5 runs
      left across its copies genuinely can't do a 6th no matter how many
      materials pile up). limited_by names which one actually bound it
      ("materials" / "blueprint_runs"), or None when max_runs is 0 with
      nothing else to blame it on.
    - shortfall_for_next_run is what's still missing to squeeze out ONE
      MORE run than max_runs -- skipped when the binding constraint is
      the blueprint's own runs, since buying more materials wouldn't get
      you that extra run anyway (see limited_by above).

    Results are sorted most-buildable first (ties broken by name) so the
    "I could build a bunch of these right now" blueprints surface above
    ones that are barely short.

    Returns [] if this character owns no eligible blueprints at this
    station at all (including when character_id/location_id themselves
    don't match anything real -- same "just comes back empty" behavior
    as an unsynced character elsewhere in this module, not an error).
    """
    owned = _ic.list_owned_blueprints_for_activity(activity_id, exclude_abyssal=exclude_abyssal, character_id=character_id)
    # in_asset_safety rows are owned and have a real location, but the
    # blueprint is sealed in a wrap until it's delivered and paid for, so
    # it cannot be run. This table's whole claim is "you can build this
    # right now", which would be false for one of those.
    owned_here = [bp for bp in owned
                  if bp["location_id"] == location_id and not bp.get("in_asset_safety")]
    # A blueprint installed in a job can't start another one, and this
    # view's whole claim is "you can build this RIGHT NOW" (the maintainer,
    # 2026-10-25). Same reasoning as the in_asset_safety filter on the
    # line above: owned, but not available. Unlike Opportunities -- which
    # keeps the row and greys it, because the opportunity itself is still
    # real -- a busy blueprint is dropped here, since a row on this page
    # asserts you can start it this minute.
    busy = [bp for bp in owned_here if bp.get("in_use")]
    owned_here = [bp for bp in owned_here if not bp.get("in_use")]
    # in_use_breakdown, if the caller passes a dict, is filled in with
    # what was dropped and when it frees up -- same out-parameter
    # pattern price_materials uses for owned_breakdown. A page that
    # silently loses a row is harder to understand than one that says
    # "3 of your blueprints here are in jobs", which is the whole reason
    # the dropped ones are counted rather than just filtered.
    if in_use_breakdown is not None:
        in_use_breakdown["count"] = len(busy)
        in_use_breakdown["names"] = sorted({bp["blueprint_name"] for bp in busy})
        in_use_breakdown["next_free"] = min(
            (bp["in_use_until"] for bp in busy if bp.get("in_use_until")), default=None)
    if not owned_here:
        return []

    holdings = _get_character_holdings_at_location(character_id, location_id)

    groups = {}
    order = []
    for bp in owned_here:
        key = (bp["type_id"], bp["material_efficiency"])
        if key not in groups:
            groups[key] = []
            order.append(key)
        groups[key].append(bp)

    results = []
    for key in order:
        group = groups[key]
        representative = group[0]

        per_run = _ic.get_material_requirements(representative["type_id"], 1, representative["material_efficiency"], activity_id)
        if not per_run:
            # No recipe materials synced for this blueprint type -- same
            # "silently excluded rather than shown broken" treatment
            # list_owned_blueprints_for_activity's own docstring already
            # applies one level up.
            continue

        # Modifier for _max_runs_for_material below -- same ME the per_run
        # query above already applied, just needed again here in raw form
        # since that helper works from base_quantity, not the already-
        # ME-reduced per-run quantity.
        me_modifier = 1 - (representative["material_efficiency"] / 100)

        materials_max_runs = None
        materials_detail = []
        for mat in per_run:
            have = holdings.get(mat["type_id"], 0)
            need = mat["quantity"]
            materials_detail.append({
                "type_id": mat["type_id"], "name": mat["name"],
                "need_per_run": need, "have_qty": have,
            })
            # Bugfix, 2026-09-03 (the maintainer asked for a review of the last two
            # deploys): this used to be a naive `have // need` -- correct
            # for exactly 1 run, but CCP's real bulk formula (see
            # get_material_requirements) rounds UP per run, so N runs
            # together usually cost a bit LESS than N times a single
            # run's rounded-up amount (e.g. 6 runs at ME 5% needing 57
            # total, not 6x a single run's rounded-up 10 = 60). Dividing
            # by the single-run amount silently UNDER-counted how many
            # runs were actually buildable -- fuzzing turned up cases off
            # by hundreds of runs, and it was visibly self-contradictory
            # in the UI: a row could show "limited by materials" with
            # "nothing needed for one more run" in the very next column,
            # since the shortfall check (below) already used the correct
            # formula and would come back empty for a run the naive cap
            # said wasn't buildable. _max_runs_for_material uses the same
            # real formula via binary search instead.
            runs_from_this_material = _max_runs_for_material(mat["base_quantity"], me_modifier, have)
            if runs_from_this_material is not None:
                if materials_max_runs is None or runs_from_this_material < materials_max_runs:
                    materials_max_runs = runs_from_this_material

        if any(bp["is_bpo"] or bp["runs_unlimited"] for bp in group):
            blueprint_cap = None
        else:
            blueprint_cap = sum(bp["runs"] for bp in group)

        if materials_max_runs is None:
            # Every material on this recipe has a 0 base_quantity (should
            # never really happen, but don't divide the buildable count
            # by a constraint that isn't one) -- fall back to whatever
            # the blueprint group itself allows.
            max_runs = blueprint_cap if blueprint_cap is not None else 0
            limited_by = "blueprint_runs" if blueprint_cap is not None else None
        elif blueprint_cap is None:
            max_runs = materials_max_runs
            limited_by = "materials"
        else:
            max_runs = min(materials_max_runs, blueprint_cap)
            limited_by = "materials" if materials_max_runs <= blueprint_cap else "blueprint_runs"

        shortfall_for_next_run = []
        if limited_by != "blueprint_runs":
            next_run_reqs = _ic.get_material_requirements(
                representative["type_id"], max_runs + 1, representative["material_efficiency"], activity_id)
            for mat in next_run_reqs:
                have = holdings.get(mat["type_id"], 0)
                short = mat["quantity"] - have
                if short > 0:
                    shortfall_for_next_run.append({"type_id": mat["type_id"], "name": mat["name"], "short_qty": short})

        results.append({
            "item_ids": [bp["item_id"] for bp in group],
            "type_id": representative["type_id"], "blueprint_name": representative["blueprint_name"],
            "product_type_id": representative["product_type_id"], "product_name": representative["product_name"],
            "is_bpo": any(bp["is_bpo"] for bp in group),
            "material_efficiency": representative["material_efficiency"],
            "combined_copies": len(group),
            "max_runs": max_runs, "limited_by": limited_by,
            "blueprint_runs_remaining": blueprint_cap,
            "materials_per_run": materials_detail,
            "shortfall_for_next_run": shortfall_for_next_run,
        })

    results.sort(key=lambda r: (-r["max_runs"], r["blueprint_name"]))
    return results


def list_owned_bpos_with_invention_potential(character_id=None):
    """
    Owned BLUEPRINT ORIGINALS (character_blueprints.quantity == -1) whose
    type has an imported invention recipe -- i.e. ones you could make a
    copy of and invent a Tech 2 version from, even though you haven't
    actually made that copy or run an invention job yet. Deliberately a
    DIFFERENT, earlier question than list_owned_blueprints_for_activity(
    INVENTION_ACTIVITY_ID), which lists BPCs already eligible to run an
    invention job right now (real EVE mechanics: invention consumes a
    BPC, never a BPO directly -- wiki.eveuniversity.org/Invention). See
    scan_potential_inventions, which uses this to answer "what could I
    invent from blueprints I already own, and is it worth doing."

    Not deduplicated by type_id -- owning the same BPO type at two
    different locations gives two rows here, same convention as
    list_owned_blueprints_for_activity. (scan_potential_inventions itself
    DOES dedupe by type_id, since the estimate is identical regardless of
    which copy you'd actually use.)

    character_id, if given, restricts to that one character's own BPOs --
    same page-wide character scoping as list_owned_blueprints_for_activity
    (the maintainer, 2026-09-02). Defaults to None (every synced character).
    """
    conn = get_connection()
    cur = conn.cursor()
    source, source_params = _owned_blueprint_source(
        character_id, report._corp_ids_in_scope(cur, character_id)
    )
    cur.execute(f"""
        SELECT DISTINCT
            cb.item_id, cb.type_id, bp_item.name AS blueprint_name,
            cb.location_id, st.name AS location_name,
            cb.character_id, c.name AS character_name,
            cb.corporation_id, co.name AS corporation_name,
            cb.material_efficiency
        FROM {source}
        JOIN items bp_item ON cb.type_id = bp_item.type_id
        JOIN sde_blueprint_products sbp
            ON sbp.blueprint_type_id = cb.type_id AND sbp.activity_id = ?
        LEFT JOIN stations st ON cb.location_id = st.location_id
        LEFT JOIN characters c ON c.character_id = cb.character_id
        LEFT JOIN corporations co ON co.corporation_id = cb.corporation_id
        WHERE {BLUEPRINT_ORIGINAL_SQL}
        ORDER BY bp_item.name
    """, (*source_params, INVENTION_ACTIVITY_ID))
    rows = cur.fetchall()
    at = {place: report.station_of(place) for place in {r[3] for r in rows}}
    names = {}
    for place in set(at.values()):
        cur.execute("SELECT name FROM stations WHERE location_id = ?", (place,))
        found = cur.fetchone()
        names[place] = found[0] if found else None
    conn.close()

    return [
        {
            "item_id": r[0], "type_id": r[1], "blueprint_name": r[2],
            "location_id": at[r[3]], "location_name": names[at[r[3]]] or f"Location #{at[r[3]]}",
            "material_efficiency": r[9] or 0,
            **_blueprint_owner_fields(r[5], r[6], r[7], r[8]),
        }
        for r in rows
    ]


def invention_target_type_ids(owned_blueprint_type_ids):
    """
    For a set of owned blueprint type_ids, returns the set of type_ids
    those blueprints invent INTO -- i.e. each one's sde_blueprint_products
    row for INVENTION_ACTIVITY_ID, if it has one. This is exactly the set
    of T2 blueprint type_ids list_owned_bpos_with_invention_potential /
    scan_potential_inventions will show under "Invents into," even for a
    T2 blueprint that's never actually been produced yet.

    The maintainer, 2026-09-10: the Potential Inventions tab was showing the raw
    fallback "type_id NNNN" instead of a real name in that column. Root
    cause -- this app only ever caches an item's name (the local `items`
    table) when it's something a character actually OWNS or TRADES
    (character_data.py's blueprint/skill/asset sync, or a wallet
    transaction) -- an invention TARGET nobody has invented yet was never
    in any of those sets, so ESI's /universe/names/ was simply never asked
    about it. This function is called from character_data.py's blueprint
    sync, alongside that sync's own bp_type_ids name resolution, so the
    T2 targets ride the SAME already-scheduled fetch_item_names batch
    rather than adding a new ESI round-trip of their own.

    Returns an empty set for an empty input (no query issued) -- same
    "don't bother the DB over nothing" convention as
    market_universe.ensure_station_names_cached.
    """
    owned_blueprint_type_ids = list(owned_blueprint_type_ids)
    if not owned_blueprint_type_ids:
        return set()
    conn = get_connection()
    cur = conn.cursor()
    placeholders = ",".join("?" for _ in owned_blueprint_type_ids)
    cur.execute(f"""
        SELECT DISTINCT product_type_id FROM sde_blueprint_products
        WHERE activity_id = ? AND blueprint_type_id IN ({placeholders})
    """, (INVENTION_ACTIVITY_ID, *owned_blueprint_type_ids))
    result = {row[0] for row in cur.fetchall() if row[0] is not None}
    conn.close()
    return result




# Every blueprint he has, and every one those could be invented into.
WITHIN_REACH = """
    mine AS (SELECT type_id FROM character_blueprints
             UNION SELECT type_id FROM corporation_blueprints),
    reach AS (SELECT type_id FROM mine
              UNION SELECT product_type_id FROM sde_blueprint_products
                    WHERE activity_id = 8 AND blueprint_type_id IN (SELECT type_id FROM mine))"""


def blueprints_without_times(all_there_are=False):
    """
    The ones of those whose job times aren't here: sde_import.import_times. Or of
    all there are, for who looks at blueprints he doesn't have.
    """
    conn = get_connection()
    found = [row[0] for row in conn.execute(f"""
        WITH {WITHIN_REACH}
        SELECT type_id FROM {"(SELECT DISTINCT blueprint_type_id AS type_id FROM sde_blueprint_products)" if all_there_are else "reach"}
        WHERE type_id IN (SELECT blueprint_type_id FROM sde_blueprint_products)
          AND type_id NOT IN (SELECT blueprint_type_id FROM sde_activity_times)
        ORDER BY type_id""")]
    conn.close()
    return found


def buildable_products():
    """
    The type_ids of everything his blueprints make, or could be invented
    into and then make: what the Production lists have rows for.
    """
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(f"""
        WITH {WITHIN_REACH}
        SELECT DISTINCT product_type_id FROM sde_blueprint_products
        WHERE activity_id = ? AND blueprint_type_id IN (SELECT type_id FROM reach)
    """, (MANUFACTURING_ACTIVITY_ID,))
    found = {row[0] for row in cur.fetchall()}
    conn.close()
    return found


def materials_within_reach():
    """
    The type_ids of what all of those are made of, and of what inventing them
    takes: what people usually pay for one is what it counts at when nobody is
    selling any (pricing.price_materials).
    """
    conn = get_connection()
    found = {row[0] for row in conn.execute(f"""
        WITH {WITHIN_REACH}
        SELECT material_type_id FROM sde_blueprint_materials
        WHERE activity_id IN (?, ?) AND blueprint_type_id IN (SELECT type_id FROM reach)
    """, (MANUFACTURING_ACTIVITY_ID, INVENTION_ACTIVITY_ID))}
    conn.close()
    return found


# ---------------------------------------------------------------------------
# How many separate JOBS a batch really costs (JOB_COUNT_PLAN.md)
# ---------------------------------------------------------------------------

def max_runs_per_job(cur, blueprint_type_id):
    """
    The blueprint's max_production_limit, or None when it isn't known.

    None is a real answer here, not a failure: sde_blueprints is only
    populated by an sde_import.py run from 2026-10-26 or later, so an
    older database has the table and no rows. Callers must say "at
    least" rather than treat a missing cap as no cap -- see
    job_count.minimum_jobs.
    """
    cur.execute("SELECT max_production_limit FROM sde_blueprints "
                "WHERE blueprint_type_id = ?", (blueprint_type_id,))
    row = cur.fetchone()
    return row[0] if row and row[0] else None


def _free_blueprints(cur, blueprint_type_id, corp_ids=(), material_efficiency=None,
                     character_id=None, in_use=None):
    """
    (runs_per_free_copy, has_unlimited, time_efficiency) for one blueprint type.

    "Free" means not installed in a job right now -- a copy in a job
    cannot start another one, and counting it would promise work he
    can't actually start (get_blueprint_item_ids_in_use).

    time_efficiency is the TE a job on them can count on: the best original's,
    or without one the worst copy's, since any of the copies may be next. None
    when nothing is free.

    has_unlimited is True when he holds an ORIGINAL, or a copy with
    unlimited runs (ESI reports -1 for the rare never-expiring prize
    copy). Either is a source he can run over and over, which changes
    the arithmetic completely -- see job_count.minimum_jobs.

    material_efficiency, when given, restricts the pool to copies at
    that ME, for the reason _pooled_bpc_runs gives: a batch's materials
    are computed at ONE ME, so runs from a copy at a different ME are
    runs the quoted materials don't cover. The caller that knows which
    ME it quoted should pass it; one that doesn't, shouldn't.

    in_use, when given, is a set of busy blueprint item_ids the caller
    has already resolved. Worth passing: working it out means grouping
    over both industry-job tables, and a page that asks this for every
    line of a plan would otherwise pay for that scan once per line.
    """
    source, params = _owned_blueprint_source(character_id, corp_ids)
    where = "WHERE cb.type_id = ?"
    args = [*params, blueprint_type_id]
    if material_efficiency is not None:
        where += " AND cb.material_efficiency = ?"
        args.append(material_efficiency)
    cur.execute(f"SELECT cb.item_id, cb.quantity, cb.runs, cb.time_efficiency FROM {source} {where}", args)
    rows = cur.fetchall()

    if in_use is None:
        in_use = set(get_blueprint_item_ids_in_use(cur))
    runs, originals_te, copies_te = [], [], []
    for item_id, quantity, copy_runs, time_efficiency in rows:
        if item_id in in_use:
            continue
        if is_blueprint_original(quantity) or copy_runs == -1:
            originals_te.append(time_efficiency or 0)
            continue
        if copy_runs and copy_runs > 0:
            runs.append(copy_runs)
            copies_te.append(time_efficiency or 0)
    te = max(originals_te) if originals_te else min(copies_te, default=None)
    return runs, bool(originals_te), te


def free_copy_runs(cur, blueprint_type_id, corp_ids=(), material_efficiency=None,
                   character_id=None, in_use=None):
    """(runs_per_free_copy, has_unlimited): see _free_blueprints."""
    return _free_blueprints(cur, blueprint_type_id, corp_ids, material_efficiency,
                            character_id, in_use)[:2]


def job_plan(cur, blueprint_type_id, runs_needed, corp_ids=(),
             material_efficiency=None, character_id=None, in_use=None):
    """
    The whole job-count answer for one blueprint: what minimum_jobs
    returns, plus the cap it was computed against.

    A thin join of the two halves above and the pure arithmetic, so that
    nothing else in the app has to know how to assemble them -- the
    mistake that produced two different "what have I built" queries and
    a diagnostic that disagreed with its own page.
    """
    from . import job_count

    cap = max_runs_per_job(cur, blueprint_type_id)
    runs, has_unlimited, time_efficiency = _free_blueprints(
        cur, blueprint_type_id, corp_ids, material_efficiency, character_id,
        in_use=in_use)
    result = job_count.minimum_jobs(runs_needed, runs,
                                    has_unlimited=has_unlimited,
                                    max_runs_per_job=cap)
    result["max_runs_per_job"] = cap
    result["has_unlimited"] = has_unlimited
    result["free_copies"] = len(runs)
    result["time_efficiency"] = time_efficiency
    # The per-job run counts, not just how many jobs. Materials are
    # rounded up once per job, so this is what anything costing a build
    # has to iterate -- assembled here with the cap and the free copies
    # rather than re-derived by each caller, which is how the shopping
    # list and the plan ended up disagreeing in the first place.
    result["run_split"] = job_count.job_run_split(
        runs_needed, runs, has_unlimited=has_unlimited, max_runs_per_job=cap)
    return result
