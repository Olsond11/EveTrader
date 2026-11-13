"""
manufactured_lots.py -- the maintainer, 2026-08-29: "how are items I created with
industry calculated into other blueprints that use those created items?"

Before this module existed, the answer was "not at all": matching.py's
lots table (the app's whole cost-basis system -- see report.
_get_reconciled_holdings_by_type and industry_calculator.price_materials)
is built ENTIRELY from real ESI wallet buy transactions. A manufactured
item has no buy transaction, so it never became a lot -- it was priced at
0 (or fell straight through to market price) as a material input to
another blueprint, and if sold directly it landed in unmatched_sales with
no cost basis at all (see Schema.sql's unmatched_sales comment).

The fix: treat each DELIVERED manufacturing job's output as its own
cost-basis lot, sourced from character_industry_jobs (ESI's real record
of what you built and what it cost to install) instead of a wallet buy.
Rather than teaching every downstream consumer (price_materials, Holdings,
matching.py's FIFO sell-matching) a second code path for "cost basis that
didn't come from a purchase," this inserts one synthetic is_buy=1 row per
delivered job into `transactions` (transaction_id = -job_id -- see that
table's Schema.sql comment for why negative IDs are always safe and always
mean "manufactured, not bought") and lets matching.run_matching() turn it
into a real lot exactly the way it turns every other buy into one. Every
existing piece of cost-basis machinery -- FIFO consumption on a later
sale, Holdings' avg-cost display, price_materials' cost-basis-first
pricing for a downstream blueprint -- picks this up for free, with zero
changes to matching.py or report.py.

What a delivered job's unit cost is built from:
    unit_cost = (materials_cost + job.cost) / total_units_produced

- job.cost is ESI's own REAL reported install/job cost for that job --
  ground truth, not this app's own estimate_install_cost approximation
  (which is only ever used prospectively, for a job that hasn't run yet).
- materials_cost is necessarily an ESTIMATE: ESI has no record of which
  specific materials/lots a completed job actually consumed or at what
  price. It's computed the exact same cost-basis-first/market-fallback
  way as every other material cost in this app
  (industry_calculator.get_material_requirements + price_materials), at a
  best-effort material efficiency (see _resolve_material_efficiency
  below) -- so this inherits the same "small, consistently-in-the-safe-
  direction" approximations price_materials itself already documents.
- total_units_produced = (product quantity per run, from
  sde_blueprint_products) * job.runs -- same math as
  industry_calculator.get_build_vs_buy's total_units_produced.

Deliberately manufacturing-only (activity_id=1). Reactions are explicitly
out of scope for this app ("We don't need to worry about reactions as I
can't do that right now" -- the maintainer, earlier session); invention's output is
a BPC, not a marketable material, and its cost is already amortized
forward into T2 build-cost estimates by
industry_calculator.get_invention_amortization -- a different, prospective
mechanism from this backward-looking one.
"""

import traceback

import industry_calculator as ic
import station_trading
from db import get_connection


# How many times the product's own CCP adjusted price a computed unit
# cost may reach before it is treated as a mispricing rather than an
# expensive build. Generous on purpose: building at a loss is a normal
# thing to do and has to stay recordable. The case this exists for was
# 277x.
MAX_COST_TO_ADJUSTED_RATIO = 25


def _get_product_qty_per_run(cur, blueprint_type_id, product_type_id):
    """
    Units of product_type_id produced per single run of blueprint_type_id
    -- almost always 1, but not for every recipe (e.g. some charges/ammo
    produce more than 1 unit per run). Returns None if no manufacturing
    product row is on file for this exact (blueprint, product) pair --
    i.e. this blueprint's recipe hasn't been imported into the local SDE
    cache (see sde_import.py) -- so the caller can skip rather than guess.
    """
    cur.execute("""
        SELECT quantity FROM sde_blueprint_products
        WHERE blueprint_type_id = ? AND activity_id = ? AND product_type_id = ?
    """, (blueprint_type_id, ic.MANUFACTURING_ACTIVITY_ID, product_type_id))
    row = cur.fetchone()
    return row[0] if row else None


def _resolve_material_efficiency(cur, blueprint_id):
    """
    Best-effort ME for the specific blueprint INSTANCE that ran this job.

    ESI's job record includes blueprint_id (the owned instance's item_id,
    character_blueprints.item_id) -- if that exact instance is still owned
    today, its CURRENT ME is used. Since ME only ever increases in EVE
    (research is one-directional), this is exactly correct for jobs run
    after the instance's last research, and a (usually small) underestimate
    of true historical cost for a job run before it was researched further
    since -- the same "safe direction" tradeoff price_materials itself
    documents, not a new one introduced here.

    Falls back to ME=0 (the conservative ceiling: full, un-reduced material
    quantities) whenever the instance can't be resolved -- blueprint_id
    was missing on the job record, the instance has since been sold/
    contracted away, or a BPC that's since been fully consumed/expired.
    ME=0 always OVERSTATES true cost rather than understating it, matching
    this app's consistent preference for erring toward "cost looks higher
    than it really was" over the reverse (see e.g. install_cost_is_unknown
    elsewhere in industry_calculator.py).
    """
    if blueprint_id is None:
        return 0, False
    # Checks corporation_blueprints too (2026-10-03). A job run from a
    # corp-owned blueprint would otherwise always land on the ME=0
    # fallback below and overstate that job's material cost -- a wrong
    # cost basis on a real transaction, not just a display quirk.
    #
    # Deliberately NOT gated on db.is_corp_assets_enabled(), unlike every
    # other corp read in this app. This feeds a SYNTHETIC COST-BASIS
    # TRANSACTION for a job that already happened; the ME that job
    # actually ran at is a historical fact. If the toggle gated it, then
    # turning corp inclusion off would silently rewrite the cost basis of
    # past builds the next time lots were rebuilt, moving profit figures
    # for completed trades. A display preference must not do that.
    cur.execute("SELECT material_efficiency FROM character_blueprints WHERE item_id = ?", (blueprint_id,))
    row = cur.fetchone()
    if row is None:
        cur.execute(
            "SELECT material_efficiency FROM corporation_blueprints WHERE item_id = ?",
            (blueprint_id,),
        )
        row = cur.fetchone()
    if row is None:
        return 0, False
    return row[0], True


def sync_manufactured_lots(hub_name):
    """
    Scans character_industry_jobs for delivered manufacturing jobs that
    don't yet have a synthetic cost-basis transaction, prices each one's
    materials, and inserts one synthetic `transactions` row per job (see
    this module's docstring and Schema.sql's comment on `transactions`).

    Does NOT call matching.run_matching() itself -- that's a relatively
    expensive full rebuild of lots/flips/unmatched_sales from the ENTIRE
    transaction history, and the caller (app._refresh_character_data)
    already runs it once per refresh cycle, after every other sync step
    including this one, so every synthetic row this call inserts is
    picked up by that same single rebuild rather than triggering a second
    one here.

    Idempotent and cheap to call every refresh cycle: a job that already
    got a synthetic transaction (transaction_id = -job_id already present)
    is skipped WITHOUT re-running price_materials for it, so a character
    with a long delivered-jobs history only ever pays the material-pricing
    cost once per job, the cycle it first appears with no synthetic row
    yet -- not on every subsequent refresh forever.

    Returns a small summary dict for logging: {created, skipped_already_
    synced, skipped_no_recipe, skipped_no_product_qty, skipped_unknown_
    item, skipped_insert_failed}.
    """
    conn = get_connection()
    cur = conn.cursor()
    # CHARACTER **and** CORPORATION jobs (the maintainer, 2026-10-04).
    #
    # /characters/{id}/industry/jobs/ reports personal jobs only. With most
    # of his blueprints corp-owned, nearly all his manufacturing ran as
    # CORPORATION jobs and was invisible here -- so the output reached the
    # market with no synthetic cost-basis transaction, every sale of it
    # landed in unmatched_sales, and it was excluded from profit entirely.
    # Measured: 30 runs of Expanded Cargohold II known against 93 sold, and
    # 44% of a day's sell revenue unattributable.
    #
    # UNION ALL with a de-dupe on job_id rather than a plain union: job_id
    # is CCP's globally-unique job-ID space, so the two endpoints reporting
    # the same job (whether they overlap is not something ESI documents
    # clearly) can only ever produce one row here. The character row wins
    # the tie, because its character_id is a fact rather than an installer
    # inferred from a corp record.
    #
    # installer_id stands in for character_id on a corp job: it names who
    # actually placed it, which is what the pricing below needs to scope
    # "already have it" to one character's stock.
    cur.execute("""
        SELECT job_id, blueprint_id, blueprint_type_id, product_type_id, runs, end_date, facility_id, cost,
               character_id
        FROM character_industry_jobs
        WHERE activity_id = ? AND status = 'delivered' AND product_type_id IS NOT NULL
        UNION ALL
        SELECT job_id, blueprint_id, blueprint_type_id, product_type_id, runs, end_date, facility_id, cost,
               installer_id
        FROM corporation_industry_jobs
        WHERE activity_id = ? AND status = 'delivered' AND product_type_id IS NOT NULL
          AND job_id NOT IN (SELECT job_id FROM character_industry_jobs)
    """, (ic.MANUFACTURING_ACTIVITY_ID, ic.MANUFACTURING_ACTIVITY_ID))
    delivered_jobs = cur.fetchall()

    if not delivered_jobs:
        conn.close()
        return {
            "created": 0, "skipped_already_synced": 0, "skipped_no_recipe": 0,
            "skipped_no_product_qty": 0, "skipped_unknown_item": 0, "skipped_insert_failed": 0,
        }

    job_ids = [row[0] for row in delivered_jobs]
    placeholders = ",".join("?" * len(job_ids))
    cur.execute(
        f"SELECT transaction_id FROM transactions WHERE transaction_id IN ({placeholders})",
        tuple(-job_id for job_id in job_ids),
    )
    already_synced_job_ids = {-row[0] for row in cur.fetchall()}

    pending_jobs = [row for row in delivered_jobs if row[0] not in already_synced_job_ids]
    skipped_already_synced = len(delivered_jobs) - len(pending_jobs)

    if not pending_jobs:
        conn.close()
        return {
            "created": 0, "skipped_already_synced": skipped_already_synced,
            "skipped_no_recipe": 0, "skipped_no_product_qty": 0, "skipped_unknown_item": 0,
            "skipped_insert_failed": 0,
        }

    # Opportunistic reuse of whatever's already warm in Station Trading's
    # shared order-book cache -- never triggers a fresh build itself (see
    # peek_full_hub_caches' own docstring). None just means price_materials
    # falls back to its own live-fetch path for whatever isn't covered by
    # cost basis, same as the single-item Production page already does.
    hub_caches = station_trading.peek_full_hub_caches()

    created = 0
    skipped_no_recipe = 0
    skipped_no_product_qty = 0
    skipped_unknown_item = 0
    skipped_insert_failed = 0

    # The maintainer, 2026-08-29: adding 5 characters at once surfaced a real
    # production bug here -- a delivered job whose product_type_id hadn't
    # been synced into the local `items` cache yet (e.g. a brand-new
    # character's first delivered job, before its own item/type data has
    # fully caught up) blew up the INSERT below with sqlite3.IntegrityError
    # (transactions.type_id has a FOREIGN KEY to items(type_id)). Because
    # that exception used to propagate straight out of this function with
    # no try/finally, it also skipped the conn.commit()/conn.close() at the
    # end, leaking this connection while it still held an open, uncommitted
    # write transaction (from any earlier jobs in this same loop that DID
    # insert successfully) -- which then blocked every other write in the
    # app ("database is locked", e.g. in matching.run_matching()) until the
    # process was restarted. The whole function body below is now wrapped
    # in try/finally so conn.close() always runs (which safely discards any
    # uncommitted work if something still goes wrong), and each job is
    # additionally guarded so one bad job can never take down the sync for
    # every other job in the batch.
    # CCP's reference prices, read once for the whole batch. Cached on
    # disk (industry_calculator.get_adjusted_prices), so this is not an
    # ESI call per job -- and best-effort, because a sanity check that
    # can take the sync down is worse than no sanity check.
    try:
        adjusted_prices = ic.get_adjusted_prices()
    except Exception:
        print("sync_manufactured_lots: adjusted prices unavailable -- the "
              "cost-basis sanity check is OFF for this run")
        adjusted_prices = {}
    skipped_absurd_cost = 0

    try:
        for (job_id, blueprint_id, blueprint_type_id, product_type_id, runs, end_date,
             facility_id, job_cost, job_character_id) in pending_jobs:
            product_qty_per_run = _get_product_qty_per_run(cur, blueprint_type_id, product_type_id)
            if not product_qty_per_run:
                skipped_no_product_qty += 1
                continue

            total_units_produced = product_qty_per_run * runs
            if total_units_produced <= 0:
                skipped_no_product_qty += 1
                continue

            # transactions.type_id REFERENCES items(type_id) -- if this
            # product's item metadata hasn't been synced locally yet, the
            # INSERT below would raise sqlite3.IntegrityError. Skip
            # cleanly and retry on the next sync (harmless -- same
            # "already synced" guard as every other skip reason here)
            # instead of crashing the whole batch.
            cur.execute("SELECT 1 FROM items WHERE type_id = ?", (product_type_id,))
            if cur.fetchone() is None:
                skipped_unknown_item += 1
                continue

            material_efficiency, _me_is_actual = _resolve_material_efficiency(cur, blueprint_id)

            requirements = ic.get_material_requirements(blueprint_type_id, runs, material_efficiency)
            if not requirements:
                # No SDE manufacturing recipe imported for this blueprint at
                # all -- an empty requirements list here means "we don't know
                # what materials this took," never "this took no materials"
                # (every real manufacturing job needs at least one). Treating
                # it as 0 would silently understate this job's true cost, so
                # skip creating a lot for it entirely; it'll be retried on the
                # next sync (harmless -- the "already synced" check above only
                # skips jobs that DID get a synthetic transaction).
                skipped_no_recipe += 1
                continue

            # character_id + include_corp=False (2026-10-03 bugfix).
            #
            # This call writes a PERMANENT cost-basis transaction, so what it
            # prices has to be deterministic and personal. It was neither:
            # with no character_id it pooled "already have it" across every
            # synced character, and once corp hangars were added on
            # 2026-10-02 that silently widened to every corporation's stock
            # as well. Corp material displaced market-priced quantity in the
            # line cost, so a job's unit_price came out understated, and that
            # number flows straight into lots -> Holdings -> capital tied up
            # -> breakeven -> realized profit on flips. Jobs already synced
            # are never re-priced, so each wrong figure was permanent.
            #
            # Worse, it made a stored money figure depend on a DISPLAY
            # TOGGLE: the same job synced with corp inclusion on vs. off got
            # a different cost basis forever. _resolve_material_efficiency
            # above already refuses to let the toggle touch a completed
            # job's ME for exactly this reason; this call was the hole left
            # in that reasoning.
            #
            # Scoped to the job's OWN character, and corp stock excluded
            # outright rather than toggle-gated -- a corporation's material
            # isn't the maintainer's personal cost basis at any setting.
            _, materials_cost = ic.price_materials(
                requirements, hub_name, hub_caches=hub_caches,
                character_id=job_character_id, include_corp=False)

            # job_cost is ESI's own real, actually-charged install cost for
            # this job -- ground truth. It's expected to always be present for
            # a delivered job (ESI charges it up front at job start); None is
            # handled defensively rather than assumed impossible.
            install_cost = job_cost if job_cost is not None else 0.0
            unit_cost = (materials_cost + install_cost) / total_units_produced

            # SANITY GATE (the maintainer, 2026-11-02). Job 677586723 -- ten Stasis
            # Webifier II -- stored 179,104,400.30 a unit against a
            # recomputed 647,284.30, a factor of 277, and sold eight of
            # them for 847,800 each. That one job put -1.4 BILLION of
            # fictional loss on the Overview's 24-hour figure.
            #
            # The arithmetic above was never wrong; an INPUT was. Every
            # material on a first-ever build falls back to the market
            # (there is no cost basis yet), and the market fallback takes
            # an order book at face value -- one absurd order on a thin
            # T2 component is enough.
            #
            # So this compares the result against CCP's own adjusted
            # price for the product, which comes from a disk cache and
            # no order book, and therefore cannot be fooled by whatever
            # fooled the pricing. Over the ratio, the job is SKIPPED and
            # retried next cycle rather than written.
            #
            # Skipping is the conservative choice and the only reversible
            # one: this function never re-prices a job that already has a
            # synthetic transaction, so anything stored here is permanent
            # and flows into lots, Holdings, capital tied up, breakeven
            # and realized profit. A wrong number that cannot be
            # corrected is far worse than a missing one that retries.
            #
            # A build legitimately costing more than the item sells for
            # is ordinary and must still be recorded -- hence a ratio in
            # the tens, not a comparison against 1.
            adjusted = adjusted_prices.get(product_type_id)
            if adjusted and unit_cost > adjusted * MAX_COST_TO_ADJUSTED_RATIO:
                print(f"sync_manufactured_lots: job_id={job_id} priced at "
                      f"{unit_cost:,.2f}/unit against an adjusted price of "
                      f"{adjusted:,.2f} ({unit_cost / adjusted:,.0f}x) -- NOT "
                      f"storing a cost basis this far out; will retry next "
                      f"sync")
                skipped_absurd_cost += 1
                continue

            try:
                cur.execute("""
                    INSERT OR IGNORE INTO transactions
                    (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id)
                    VALUES (?, ?, ?, ?, ?, 1, ?)
                """, (-job_id, end_date, product_type_id, total_units_produced, unit_cost, facility_id or 0))
            except Exception:
                # Belt-and-suspenders: the items-table check above should
                # already prevent the known FK failure mode, but if the
                # INSERT fails for any other unforeseen reason, skip just
                # this one job rather than losing the whole batch and
                # leaking the connection.
                print(f"sync_manufactured_lots: skipping job_id={job_id} -- INSERT failed unexpectedly")
                traceback.print_exc()
                skipped_insert_failed += 1
                continue
            created += 1

        conn.commit()
    finally:
        conn.close()

    return {
        "created": created,
        "skipped_absurd_cost": skipped_absurd_cost,
        "skipped_already_synced": skipped_already_synced,
        "skipped_no_recipe": skipped_no_recipe,
        "skipped_no_product_qty": skipped_no_product_qty,
        "skipped_unknown_item": skipped_unknown_item,
        "skipped_insert_failed": skipped_insert_failed,
    }
