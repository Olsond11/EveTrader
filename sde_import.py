"""
sde_import.py -- one-time/periodic import of blueprint RECIPE data (what
materials an activity consumes, what it produces, and what skills it
requires) into the sde_blueprint_materials / sde_blueprint_products /
sde_activity_skills tables Schema.sql already defines. See
INDUSTRY_PLAN.md for the full feature this is groundwork for -- nothing
else in the industry feature can work without this, since it's the only
source for blueprint recipes at all (see "Why this exists" below).

USAGE: run standalone --

    python sde_import.py

Safe to re-run any time (e.g. after a game patch adds, changes, or
removes blueprints/recipes): the three sde_* tables are fully cleared and
rewritten from EVE Ref's current data in one atomic transaction each run
(see import_sde), so a blueprint/material/skill row that no longer exists
in the new data is actually removed too, not just left stale -- re-running
reflects EVE Ref exactly, rather than only ever adding/updating. Not wired
into the app's automatic
refresh cycle -- unlike character data, blueprint recipes don't change
per-character or even really day to day, so there's no reason to spend
~4,500 HTTP requests on every 5-minute app refresh the way orders/wallet
data does.

WHY THIS EXISTS AT ALL: ESI has no endpoint for blueprint recipes -- that
data only exists in CCP's Static Data Export (SDE), a bulk dump refreshed
roughly once per game patch, not something you query per-request.

WHY THIS PULLS FROM EVE REF INSTEAD OF A RAW SDE DOWNLOAD (a deliberate
change from INDUSTRY_PLAN.md's original "use Fuzzwork's SQLite
conversion" recommendation): CCP reworked the SDE's own file format in
September 2025 in a breaking way (see developers.eveonline.com/blog/
reworking-the-sde-a-fresh-start-for-static-data -- folders reorganized,
fields renamed, explicitly "not backwards compatible"). Fuzzwork's SDE
blog (fuzzwork.co.uk/tag/sde/), which is what INDUSTRY_PLAN.md was
written against, hasn't posted anything since 2021 as of this writing --
there's no way to confirm from here whether that conversion has actually
been updated for the new format, and shipping an import script against
an assumption like that felt like the wrong tradeoff.

EVE Ref (docs.everef.net) runs a REST API at ref-data.everef.net that's
explicitly built to merge SDE + ESI + Hoboleaks data into one clean,
versioned, OpenAPI-documented JSON interface, and its /blueprints
endpoints already reflect the new post-rework SDE. Reading from that API
means this script doesn't need to know or care about the SDE's own file
format at all -- if EVE Ref ever goes away or changes shape, only
_fetch_all_blueprints/_rows_from_blueprint below need rewriting against
whatever the new source is; the DB-write half of this script (and every
table it writes to) is unaffected either way.

Confirmed by hand against https://ref-data.everef.net/blueprints/681 and
the OpenAPI spec at github.com/autonomouslogic/eve-ref (spec/
reference-data.yaml) while writing this:

    GET /blueprints            -> flat JSON array of every blueprint
                                   type_id (~4,500 as of writing)
    GET /blueprints/{type_id}  -> {
                                     "blueprint_type_id": ...,
                                     "max_production_limit": ...,
                                     "activities": {
                                       "manufacturing": {
                                         "time": ...,
                                         "materials": {"<type_id>": {"type_id", "quantity"}, ...},
                                         "products":  {"<type_id>": {"type_id", "quantity", "probability"?}, ...},
                                         "required_skills": {"<skill_type_id>": level, ...},
                                       },
                                       "copying": {"time": ...},            # materials/products/skills optional per activity
                                       "research_material": {"time": ...},
                                       "research_time": {"time": ...},
                                       "invention": {...},                  # products carry "probability" here
                                       "reaction": {...},
                                     }
                                   }

"required_skills"/"materials"/"products" are all genuinely absent (not
just empty) on activities that don't need them -- e.g. a plain component
blueprint's "copying" activity above is just {"time": 480}. Handled
throughout via `.get(...) or {}` rather than assuming any key exists.
"""
import asyncio
import random
import time

import aiohttp

from db import get_connection, run_schema_migrations
from esi_client import fetch_item_names, store_items
import app_identity as _app_identity

REF_DATA_BASE = "https://ref-data.everef.net"

def _request_headers():
    """
    Identify this tool rather than going out under aiohttp's generic
    default User-Agent, which is more likely to get deprioritized or
    blocked under load by a third-party API that (like ESI) asks callers
    to self-identify.

    Same reasoning, and now the same single source, as
    market_universe._esi_request_headers: both call app_identity. This
    was a module constant holding its own copy of the literal until
    2026-12-11 -- see that function's note for why a copy was a problem.
    """
    return _app_identity.request_headers()

# EVE Ref's reference-data API names activities by string ("manufacturing",
# "reaction", ...); ESI's own /characters/{id}/industry/jobs/ endpoint (and
# this app's character_industry_jobs.activity_id, synced by
# esi_client.fetch_character_industry_jobs) uses CCP's older numeric
# activity IDs instead. This mapping is what lets a later query join
# sde_blueprint_materials/sde_activity_skills against a real industry job
# by activity_id. IDs confirmed against CCP's ramActivities enum via
# github.com/esi/esi-issues#894 -- note Schema.sql's character_industry_jobs
# comment lists "9=reaction" from an older/retired ID; ESI's live jobs
# endpoint returns 11 for reactions today, so that's what's used here.
ACTIVITY_NAME_TO_ID = {
    "manufacturing": 1,
    "research_time": 3,
    "research_material": 4,
    "copying": 5,
    "invention": 8,
    "reaction": 11,
}

_MAX_RETRIES = 4
_RETRY_FALLBACK_SECONDS = 3.0


async def _fetch_json(session, url, semaphore):
    """
    GET one URL with bounded concurrency (via semaphore) and 429 backoff,
    honoring a Retry-After header if the server sends one, plus a little
    jitter so a burst of requests that all got rate-limited together
    don't all retry in the same instant -- same pattern as
    market_universe._fetch_json_with_etag, minus the ETag conditional
    fetch (nothing here indicated EVE Ref's per-blueprint endpoint
    supports one).

    A server error, a timeout or a dropped connection is asked about again
    too (2026-12-22). There are about five thousand of these and nothing is
    saved until all of them are in, so one bad answer threw away the whole
    import: the first thing a new user is asked to do.
    """
    for attempt in range(_MAX_RETRIES + 1):
        delay = _RETRY_FALLBACK_SECONDS
        last_try = attempt == _MAX_RETRIES
        try:
            async with semaphore:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as resp:
                    if last_try or (resp.status != 429 and resp.status < 500):
                        resp.raise_for_status()
                        return await resp.json()
                    try:
                        delay = float(resp.headers.get("Retry-After"))
                    except (TypeError, ValueError):
                        pass
        except aiohttp.ClientResponseError:
            raise                       # an answer, and it was no
        except (aiohttp.ClientError, asyncio.TimeoutError):
            if last_try:
                raise
        await asyncio.sleep(delay + random.uniform(0, 1))


async def _fetch_all_blueprints(max_workers=15, on_progress=None, only=None):
    """
    Returns a list of (blueprint_type_id, blueprint_json) for every
    blueprint EVE Ref knows about. Two-step: GET /blueprints for the full
    id list, then GET /blueprints/{id} for each one, up to max_workers
    concurrently. on_progress(done, total), if given, is called every 250
    completions so a ~4,500-request run doesn't look hung.

    With `only`, for those ids and nothing else, and one that EVE Ref says no
    to comes back empty instead of losing the rest.
    """
    semaphore = asyncio.Semaphore(max_workers)
    async with aiohttp.ClientSession(headers=_request_headers()) as session:
        blueprint_ids = (await _fetch_json(session, f"{REF_DATA_BASE}/blueprints", semaphore)
                         if only is None else list(only))

        completed = 0

        async def _fetch_one(bp_id):
            nonlocal completed
            try:
                data = await _fetch_json(session, f"{REF_DATA_BASE}/blueprints/{bp_id}", semaphore)
            except aiohttp.ClientResponseError:
                if only is None:
                    raise
                data = {}
            completed += 1
            if on_progress and completed % 250 == 0:
                on_progress(completed, len(blueprint_ids))
            return bp_id, data

        results = [await coro for coro in asyncio.as_completed([_fetch_one(bp_id) for bp_id in blueprint_ids])]

    return results


def _rows_from_blueprint(blueprint_type_id, blueprint_json):
    """
    Flattens one blueprint's `activities` object (EVE Ref's shape -- see
    module docstring) into the three (materials, products, skills) row
    lists Schema.sql's sde_* tables expect, translating string activity
    names to ESI's numeric activity_id via ACTIVITY_NAME_TO_ID.
    Unrecognized activity names are skipped and returned separately
    (logged once, in aggregate, by the caller) rather than raising -- a
    future EVE Ref addition shouldn't be able to crash the whole import
    over one new activity type this app doesn't have a mapping for yet.
    """
    material_rows, product_rows, skill_rows = [], [], []
    unknown_activities = set()
    # The one per-blueprint fact, as opposed to per-activity: the most
    # runs a single job can take (and the most runs a single copy can be
    # made with). Fetched since this importer was written and discarded
    # until sde_blueprints existed -- see that table's note in Schema.sql.
    # `.get` rather than [...]: a blueprint EVE Ref has no limit for
    # stores NULL, which the readers treat as "unknown", not "no limit".
    max_production_limit = blueprint_json.get("max_production_limit")

    for activity_name, activity in (blueprint_json.get("activities") or {}).items():
        activity_id = ACTIVITY_NAME_TO_ID.get(activity_name)
        if activity_id is None:
            unknown_activities.add(activity_name)
            continue

        for m in (activity.get("materials") or {}).values():
            material_rows.append((blueprint_type_id, activity_id, m["type_id"], m["quantity"]))

        for p in (activity.get("products") or {}).values():
            product_rows.append((
                blueprint_type_id, activity_id, p["type_id"], p["quantity"], p.get("probability"),
            ))

        for skill_type_id, level in (activity.get("required_skills") or {}).items():
            skill_rows.append((blueprint_type_id, activity_id, int(skill_type_id), level))

    return (material_rows, product_rows, skill_rows, unknown_activities,
            max_production_limit)


def _times_from_blueprint(blueprint_type_id, blueprint_json):
    """[(blueprint_type_id, activity_id, seconds for one run)]"""
    return [(blueprint_type_id, ACTIVITY_NAME_TO_ID[name], activity["time"])
            for name, activity in (blueprint_json.get("activities") or {}).items()
            if name in ACTIVITY_NAME_TO_ID and activity.get("time")]


def _write_times(cur, rows):
    cur.executemany("INSERT OR REPLACE INTO sde_activity_times (blueprint_type_id, activity_id, seconds) "
                    "VALUES (?, ?, ?)", rows)


def import_times(blueprint_type_ids):
    """
    Only the job times, only for these blueprints. For a database whose
    recipes came in before the times were kept (0.6.0): asking about the few
    hundred he has takes seconds, and all five thousand again takes minutes.
    Returns how many have one now.
    """
    run_schema_migrations()
    blueprints = asyncio.run(_fetch_all_blueprints(only=blueprint_type_ids))
    rows = [row for type_id, data in blueprints for row in _times_from_blueprint(type_id, data)]
    conn = get_connection()
    _write_times(conn.cursor(), rows)
    conn.commit()
    conn.close()
    print(f"Job times: {len(rows)} for {len(blueprints)} blueprints.")
    return len({row[0] for row in rows})


def _backfill_item_names(type_ids):
    """
    Makes sure `items` has a name for every type_id these tables now
    reference (blueprints, materials, products, skills) -- not required
    by any foreign key (the sde_* tables don't declare one), just so a
    later feature can show "Tritanium" instead of "type_id 34" without
    needing its own separate name-fetch. Only fetches what's actually
    missing, via the same ESI bulk-names call (esi_client.fetch_item_names,
    already batches at 1000 ids/request) already used elsewhere in this
    app for exactly this purpose (see app._refresh_character_data's
    blueprint sync). Best-effort: if ESI rejects the batch (e.g. over one
    stale/unresolvable id -- /universe/names/ fails the WHOLE batch on a
    single bad id), this prints a warning and moves on rather than
    failing the import -- the sde_* tables themselves are already
    committed by the time this runs, so a naming hiccup here shouldn't
    threaten data that's already safely written.
    """
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT type_id FROM items")
    known = {row[0] for row in cur.fetchall()}
    conn.close()

    missing = list(type_ids - known)
    if not missing:
        print("  (nothing missing)")
        return

    print(f"  {len(missing)} unnamed type_id(s), fetching...")
    try:
        store_items(fetch_item_names(missing))
    except Exception as exc:
        print(f"  WARNING: name backfill failed ({exc}) -- sde_* tables are still fully written, "
              f"just some type_ids may show without a name until the next successful sync.")


ASTEROID_CATEGORY_ID = 25

# Dogma attribute 790 on an ore type names the SKILL that gives that ore
# its reprocessing bonus. Read from the game's own data rather than a
# hardcoded ore->skill table on purpose: CCP replaced the old per-ore
# skills (Veldspar Processing, Scordite Processing, ...) with grouped
# ones (Simple Ore Processing, Coherent Ore Processing, ...), so a
# hardcoded mapping would have been wrong the day it was written. The maintainer's
# own synced skills are Simple Ore Processing IV and Coherent Ore
# Processing II, which is how this was noticed.
REPROCESSING_SKILL_ATTRIBUTE_ID = 790

# EVE Ref returns localized names as {"en": "Veldspar", "de": ...} in
# some places and a bare string in others. One helper rather than a
# guess at which.
def _en(name):
    if isinstance(name, dict):
        return name.get("en") or next(iter(name.values()), "")
    return name or ""


def _rows_from_ore(type_id, type_json):
    """
    (ore_row, material_rows) for one ore type, or (None, []) if this type
    doesn't reprocess into anything (EVE Ref carries unpublished and
    oddball asteroid-category types with no type_materials at all).

    quantity in type_materials is per ONE portion_size -- 100 Veldspar
    give 400 Tritanium, recorded here as portion_size 100 / quantity 400
    rather than normalized per unit, because refining only ever happens
    in whole portions and dividing here would invite rounding drift at
    every later use.
    """
    materials = type_json.get("type_materials") or {}
    if not materials:
        return None, []

    name = _en(type_json.get("name"))
    portion_size = type_json.get("portion_size") or 1
    dogma = type_json.get("dogma_attributes") or {}
    skill_entry = dogma.get(str(REPROCESSING_SKILL_ATTRIBUTE_ID))
    skill_type_id = int(skill_entry["value"]) if skill_entry and skill_entry.get("value") else None

    # EVE names compressed ore "Compressed <ore>" with no separate flag
    # anywhere in the data. Checked by prefix rather than by comparing
    # volumes, which would need the uncompressed counterpart resolved
    # first and still guess at families CCP adds later.
    is_compressed = name.startswith("Compressed ")

    ore_row = (type_id, name, int(portion_size), type_json.get("volume"),
               1 if is_compressed else 0, skill_type_id)
    material_rows = [
        (type_id, int(m["material_type_id"]), int(m["quantity"]))
        for m in materials.values()
        if m.get("quantity")
    ]
    return ore_row, material_rows


async def _fetch_all_ores(max_workers=15, on_progress=None):
    """
    [(type_id, type_json)] for every type in the Asteroid category --
    every ore, every quality tier, compressed and not.

    Three hops rather than a hardcoded ore list, all of them data-driven:
    /categories/25 -> group_ids, /groups/{id} -> type_ids, /types/{id}.
    Roughly 600 requests, same order as the blueprint pass and on the
    same manual, occasional run.
    """
    semaphore = asyncio.Semaphore(max_workers)
    async with aiohttp.ClientSession(headers=_request_headers()) as session:
        category = await _fetch_json(
            session, f"{REF_DATA_BASE}/categories/{ASTEROID_CATEGORY_ID}", semaphore)
        group_ids = category.get("group_ids") or []

        groups = [await coro for coro in asyncio.as_completed(
            [_fetch_json(session, f"{REF_DATA_BASE}/groups/{gid}", semaphore) for gid in group_ids])]
        type_ids = sorted({tid for g in groups for tid in (g.get("type_ids") or [])})

        completed = 0

        async def _fetch_one(type_id):
            nonlocal completed
            data = await _fetch_json(session, f"{REF_DATA_BASE}/types/{type_id}", semaphore)
            completed += 1
            if on_progress and completed % 100 == 0:
                on_progress(completed, len(type_ids))
            return type_id, data

        results = [await coro for coro in asyncio.as_completed(
            [_fetch_one(tid) for tid in type_ids])]

    if on_progress:
        on_progress(len(type_ids), len(type_ids))
    return results


def import_ores(on_progress=None):
    """
    Loads sde_ores / sde_type_materials -- what one portion of each ore
    reprocesses into (the maintainer, 2026-10-15: "Would there be a way convert
    minerals needed for production into the raw ore instead?").

    Same full-rewrite-in-one-transaction shape as import_sde below, and
    for the same reason: this is the complete current dataset, so a row
    whose key disappeared in a patch has to actually go, not linger.
    """
    run_schema_migrations()

    print("Fetching ore list from EVE Ref...")
    started = time.time()

    def _on_fetch_progress(done, total):
        print(f"  ...{done}/{total} ore types fetched ({time.time() - started:.0f}s elapsed)")
        if on_progress:
            on_progress(done, total)

    ores = asyncio.run(_fetch_all_ores(on_progress=_on_fetch_progress))
    print(f"Fetched {len(ores)} asteroid-category types in {time.time() - started:.0f}s.")

    ore_rows, material_rows, referenced_type_ids = [], [], set()
    for type_id, type_json in ores:
        ore_row, materials = _rows_from_ore(type_id, type_json)
        if ore_row is None:
            continue
        ore_rows.append(ore_row)
        material_rows.extend(materials)
        referenced_type_ids.add(type_id)
        referenced_type_ids.update(m[1] for m in materials)
        if ore_row[5]:
            referenced_type_ids.add(ore_row[5])

    print(f"Writing {len(ore_rows)} ores and {len(material_rows)} material rows...")
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM sde_ores")
    cur.execute("DELETE FROM sde_type_materials")
    cur.executemany(
        "INSERT OR REPLACE INTO sde_ores (type_id, name, portion_size, volume, is_compressed, "
        "reprocessing_skill_type_id) VALUES (?, ?, ?, ?, ?, ?)", ore_rows)
    cur.executemany(
        "INSERT OR REPLACE INTO sde_type_materials (type_id, material_type_id, quantity) "
        "VALUES (?, ?, ?)", material_rows)
    conn.commit()
    conn.close()

    print("Backfilling item names for anything new...")
    _backfill_item_names(referenced_type_ids)
    print("Done.")
    return len(ore_rows)


def import_sde(on_progress=None):
    """
    on_progress(done, total), if given, is called every 250 fetch
    completions (see _fetch_all_blueprints) PLUS once more at the very end
    of the fetch phase with done == total, even if total isn't a multiple
    of 250 -- without that last call, a caller driving a UI progress bar
    off this (the maintainer, 2026-08-31, PACKAGING_PLAN.md item 4 -- see
    app.start_sde_import_if_needed) would otherwise see it visibly stall
    just short of 100% for as long as the DB-write + name-backfill phases
    below take, which have no progress callback of their own since
    they're comparatively fast (a few seconds, not the ~4,500-request
    fetch phase's couple of minutes).

    This is purely additive to the CLI's own progress printing below,
    which is unconditional and unaffected by whether a caller passes
    on_progress or not.
    """
    run_schema_migrations()  # ensures sde_blueprint_products.probability etc. exist even on a fresh checkout

    print("Fetching blueprint list from EVE Ref...")
    started = time.time()

    def _on_fetch_progress(done, total):
        print(f"  ...{done}/{total} blueprints fetched ({time.time() - started:.0f}s elapsed)")
        if on_progress:
            on_progress(done, total)

    blueprints = asyncio.run(_fetch_all_blueprints(on_progress=_on_fetch_progress))
    print(f"Fetched {len(blueprints)} blueprints in {time.time() - started:.0f}s.")
    if on_progress:
        on_progress(len(blueprints), len(blueprints))

    all_materials, all_products, all_skills = [], [], []
    all_blueprints, all_times = [], []
    all_unknown_activities = set()
    referenced_type_ids = set()

    for blueprint_type_id, blueprint_json in blueprints:
        (materials, products, skills, unknown,
         max_production_limit) = _rows_from_blueprint(blueprint_type_id, blueprint_json)
        all_materials.extend(materials)
        all_products.extend(products)
        all_skills.extend(skills)
        all_blueprints.append((blueprint_type_id, max_production_limit))
        all_times.extend(_times_from_blueprint(blueprint_type_id, blueprint_json))
        all_unknown_activities |= unknown

        referenced_type_ids.add(blueprint_type_id)
        referenced_type_ids.update(m[2] for m in materials)
        referenced_type_ids.update(p[2] for p in products)
        referenced_type_ids.update(s[2] for s in skills)

    if all_unknown_activities:
        print(f"NOTE: skipped unrecognized activity type(s) not in ACTIVITY_NAME_TO_ID: {sorted(all_unknown_activities)}")

    print(f"Writing {len(all_materials)} material rows, {len(all_products)} product rows, "
          f"{len(all_skills)} skill rows, {len(all_blueprints)} blueprint rows...")
    conn = get_connection()
    cur = conn.cursor()
    # DELETE the old rows before writing the fresh set, all in the same
    # transaction as the inserts below (single commit at the very end --
    # same atomicity pattern as matching.run_matching, see its comment for
    # why not committing the delete early is both correct and safe here
    # too: SQLite's default isolation keeps it invisible to other
    # connections until commit, and a crash mid-import leaves the
    # PREVIOUS data intact rather than a half-deleted table).
    #
    # This whole function fetches EVERY blueprint's CURRENT recipe from
    # EVE Ref on every run -- all_materials/all_products/all_skills is the
    # complete, authoritative dataset, not an incremental delta. Without
    # this delete, the old "safe to re-run any time" INSERT OR REPLACE
    # approach only overwrote rows whose key still exists in the new data;
    # a row whose key DISAPPEARED (a game patch removes a material from a
    # blueprint, drops a blueprint's whole activity, or removes the
    # blueprint/recipe entirely) was never touched and stayed in the DB
    # forever -- a stale recipe silently outliving the game state it came
    # from, with no way to tell it apart from a current one.
    cur.execute("DELETE FROM sde_blueprints")
    cur.execute("DELETE FROM sde_activity_times")
    _write_times(cur, all_times)
    cur.execute("DELETE FROM sde_blueprint_materials")
    cur.execute("DELETE FROM sde_blueprint_products")
    cur.execute("DELETE FROM sde_activity_skills")
    cur.executemany(
        "INSERT OR REPLACE INTO sde_blueprints (blueprint_type_id, max_production_limit) "
        "VALUES (?, ?)",
        all_blueprints,
    )
    cur.executemany(
        "INSERT OR REPLACE INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (?, ?, ?, ?)",
        all_materials,
    )
    cur.executemany(
        "INSERT OR REPLACE INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (?, ?, ?, ?, ?)",
        all_products,
    )
    cur.executemany(
        "INSERT OR REPLACE INTO sde_activity_skills (blueprint_type_id, activity_id, skill_type_id, level) VALUES (?, ?, ?, ?)",
        all_skills,
    )
    conn.commit()
    conn.close()

    print("Backfilling item names for anything new...")
    _backfill_item_names(referenced_type_ids)

    print("Done.")


if __name__ == "__main__":
    import sys
    if "--ores" in sys.argv:
        import_ores()
    elif "--all" in sys.argv:
        import_sde()
        import_ores()
    else:
        import_sde()
