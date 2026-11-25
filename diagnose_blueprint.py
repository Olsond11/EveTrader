"""
diagnose_blueprint.py -- "why does the plan think I need to invent this?"

Run it with part of an item or blueprint name:

    python diagnose_blueprint.py "Small Capacitor Control Circuit II"

It prints exactly what build_plan.expand_steps sees when it decides
whether you need to copy and invent, and nothing else. Read-only: it
opens the database, selects, and closes.

WHAT IT DELIBERATELY DOES NOT TOUCH: wallet, journal, transactions,
assets, character names, ISK figures -- so the output is safe to paste
into a chat.

The one exception is --orders (added 2026-10-30), which reads
order_change_log and character_orders to answer whether modifying an
order resets `issued`. Even there the rule holds: it reports COUNTS,
order ids and timestamps, and says "price changed" without ever printing
a price. If you extend that mode, keep it that way -- the whole value of
this script is that its output can be pasted somewhere without a second
thought.

--scopes (added 2026-11-01) reads the saved token FILES and decodes
them locally to list which scopes each one carries. It never prints a
token value, and it makes no network call of any kind -- character ids,
character names and scope names only.

--contracts (added 2026-11-06) is the one mode whose output is genuinely
PERSONAL, and the exception to the paste-anywhere rule above: contract
rewards, prices and collateral are your own money, and a courier
contract's endpoints say where you move goods. It prints them because
that is the whole question being asked. Think before pasting this one.

--standing (added 2026-10-30) is the second exception and a milder one:
it prints PUBLIC market prices from the hub order book -- the same
numbers anyone can read in-game -- plus item names and the distribution
of the screen's own measurements. No wallet, no holdings, no cost basis,
nothing about what you own. Still safe to paste; just worth knowing it
is the one mode that puts ISK figures on screen.

Written 2026-10-25 because the Build Plan gives no sign of the copies it
found. When it silently covers your runs and when it silently fails to
see them, the page looks identical -- so there was no way to tell a
working line from a broken one by looking.
"""
import sys
import time

import db
import build_plan
import report
from industry_calculator import blueprints as _blueprints


def main(search):
    conn = db.get_connection()
    cur = conn.cursor()

    cur.execute("SELECT type_id, name FROM items WHERE name LIKE ? ORDER BY name",
                (f"%{search}%",))
    matches = cur.fetchall()
    if not matches:
        print(f"Nothing in `items` matches {search!r}.")
        print("If the name is right, that type has never been synced -- which is")
        print("itself the answer: the plan can't resolve a blueprint it has no row for.")
        conn.close()
        return

    print(f"Matches for {search!r}:")
    for type_id, name in matches:
        print(f"  {type_id:>10}  {name}")
    print()

    corp_ids = tuple(report._corp_ids_in_scope(cur, None))
    toggle_on = db.is_corp_assets_enabled()
    print(f"Corp hangars in scope: {list(corp_ids) or 'NONE'}")
    if not toggle_on:
        print("  The corp assets toggle is OFF, so no corp blueprint is visible to the")
        print("  plan at all. Turn it on in Settings if your blueprints live in a corp.")
    elif not corp_ids:
        # Toggle on but nothing resolved is a DIFFERENT fault from the
        # toggle being off, and it looks identical on the page.
        cur.execute("SELECT COUNT(*) FROM characters WHERE corporation_id IS NOT NULL")
        with_corp = cur.fetchone()[0]
        print("  The toggle is ON but no corporation resolved, so corp blueprints are")
        print(f"  still invisible. {with_corp} character(s) have a synced corporation_id;")
        print("  a character whose corp has never refreshed contributes nothing.")
    print()

    for type_id, name in matches:
        # Is this a product something manufactures?
        blueprint = build_plan._blueprint_for_product(cur, type_id)
        if blueprint is None:
            continue
        blueprint_type_id, per_run = blueprint
        cur.execute("SELECT name FROM items WHERE type_id = ?", (blueprint_type_id,))
        row = cur.fetchone()
        bp_name = row[0] if row else f"type_id {blueprint_type_id}"

        print("=" * 70)
        print(f"PRODUCT  {name}  (type_id {type_id})")
        print(f"  made by {bp_name} (type_id {blueprint_type_id}), {per_run} per run")

        inventor = build_plan._inventor_of(cur, blueprint_type_id)
        if inventor is None:
            print("  not invented -- a plain T1 line, no copy/invent steps ever")
        else:
            print(f"  invented from type_id {inventor[0]}, base chance {inventor[1]}")

        # Every owned row for that blueprint, personal and corp, raw.
        print("  owned rows (quantity: -1 = original, -2 = copy, >0 = stack):")
        found_any = False
        cur.execute("SELECT item_id, quantity, runs, material_efficiency, location_id "
                    "FROM character_blueprints WHERE type_id = ?", (blueprint_type_id,))
        for item_id, quantity, runs, me, location_id in cur.fetchall():
            found_any = True
            kind = ("ORIGINAL" if _blueprints.is_blueprint_original(quantity)
                    else "copy")
            print(f"    personal  item_id={item_id}  quantity={quantity}  runs={runs}"
                  f"  ME={me}  location={location_id}   -> counted as {kind}")
        if corp_ids:
            placeholders = ",".join("?" * len(corp_ids))
            cur.execute(f"SELECT item_id, quantity, runs, material_efficiency, location_id "
                        f"FROM corporation_blueprints WHERE type_id = ? "
                        f"AND corporation_id IN ({placeholders})",
                        (blueprint_type_id, *corp_ids))
            for item_id, quantity, runs, me, location_id in cur.fetchall():
                found_any = True
                kind = ("ORIGINAL" if _blueprints.is_blueprint_original(quantity)
                        else "copy")
                print(f"    corp      item_id={item_id}  quantity={quantity}  runs={runs}"
                      f"  ME={me}  location={location_id}   -> counted as {kind}")
        # A corp copy that exists but is out of scope is the single most
        # likely reason a blueprint you can see in game is invisible here.
        cur.execute("SELECT COUNT(*) FROM corporation_blueprints WHERE type_id = ?",
                    (blueprint_type_id,))
        corp_total = cur.fetchone()[0]
        if corp_total and not corp_ids:
            print(f"    !! {corp_total} corp row(s) exist for this blueprint but NO corp")
            print(f"       hangar is in scope, so the plan cannot see them.")
        if not found_any:
            print("    none")

        originals, bpc_runs = build_plan._owned_blueprint(cur, blueprint_type_id, corp_ids)
        print(f"  -> the plan sees {originals} original(s) and {bpc_runs} copy run(s)")

        # Jobs currently holding one of these.
        in_use = _blueprints.get_blueprint_item_ids_in_use(cur)
        cur.execute("SELECT item_id FROM character_blueprints WHERE type_id = ?",
                    (blueprint_type_id,))
        busy = [r[0] for r in cur.fetchall() if r[0] in in_use]
        if busy:
            print(f"  -> {len(busy)} of them are installed in a job right now: {busy}")

        print("  what expand_steps produces:")
        # One probe at the runs on hand and one just past them: the step
        # from "covered" to "needs inventing" is the whole question.
        probes = sorted({1, max(1, bpc_runs), (bpc_runs or 4) + 1})
        for want in probes:
            steps = build_plan.expand_steps(cur, type_id, want, corp_ids)
            if not steps:
                print(f"    {want:>5} units -> NO STEPS (no manufacturing recipe resolved)")
                continue
            # `runs`, not `jobs` -- the key was renamed on 2026-10-26
            # when a real job count arrived beside it, and this line was
            # the one consumer the rename missed. It raised KeyError on
            # every name search until a QA pass ran the modes.
            rendered = " | ".join(
                f"{build_plan.ACTIVITY_LABELS.get(s['activity_id'], s['activity_id'])}"
                f" x{s['runs']}" for s in steps)
            print(f"    {want:>5} units -> {rendered}")
        print()

    conn.close()


def job_check(search):
    """
    "Is the missing blueprint actually sitting in a job?" -- run with
    --jobs.

    ESI's /blueprints/ endpoints list what is in your hangars. A
    blueprint INSTALLED IN A JOB may not be among them -- the job holds
    it -- in which case it is invisible to everything here that asks
    "what do I own", however plainly you can see it in the industry
    window.

    This checks both directions at once:

      * for the blueprint you name, every job that uses it, and whether
        the blueprint row the job points at exists in the tables;
      * across ALL jobs, how many point at a blueprint_id the blueprint
        tables don't have.

    That second number settles it. If every active job's blueprint is
    missing from the tables, ESI is omitting in-job blueprints
    wholesale -- which would also mean the "in use" marking added on
    2026-10-25 can never match anything, because it joins job
    blueprint_id to blueprint item_id.

    Job ids, type ids and statuses only.
    """
    conn = db.get_connection()
    cur = conn.cursor()

    cur.execute("SELECT type_id, name FROM items WHERE name LIKE ? ORDER BY name",
                (f"%{search}%",))
    matches = cur.fetchall()
    type_ids = [t for t, _ in matches]

    print("=" * 70)
    print("JOBS USING THIS BLUEPRINT")
    print("=" * 70)
    if type_ids:
        placeholders = ",".join("?" * len(type_ids))
        for table, owner in (("character_industry_jobs", "character_id"),
                             ("corporation_industry_jobs", "corporation_id")):
            cur.execute(f"""
                SELECT job_id, {owner}, activity_id, blueprint_type_id, blueprint_id,
                       runs, status, start_date, end_date
                FROM {table}
                WHERE blueprint_type_id IN ({placeholders})
                   OR product_type_id IN ({placeholders})
                ORDER BY start_date DESC
            """, (*type_ids, *type_ids))
            rows = cur.fetchall()
            if not rows:
                print(f"  {table}: none")
            for (job_id, who, activity, bp_type, bp_item, runs, status,
                 start, end) in rows:
                cur.execute("SELECT COUNT(*) FROM character_blueprints WHERE item_id = ?",
                            (bp_item,))
                in_personal = cur.fetchone()[0]
                cur.execute("SELECT COUNT(*) FROM corporation_blueprints WHERE item_id = ?",
                            (bp_item,))
                in_corp = cur.fetchone()[0]
                where = ("in the blueprint tables" if (in_personal or in_corp)
                         else "NOT in the blueprint tables")
                print(f"  {table}: job {job_id} owner={who} activity={activity} "
                      f"status={status} runs={runs}")
                print(f"      blueprint_type={bp_type} blueprint_id={bp_item} -> {where}")
                print(f"      {start} .. {end}")
    else:
        print("  no matching item")

    print()
    print("=" * 70)
    print("ACROSS ALL JOBS: do job blueprints exist in the blueprint tables?")
    print("=" * 70)
    for table in ("character_industry_jobs", "corporation_industry_jobs"):
        cur.execute(f"""
            SELECT status, COUNT(*),
                   SUM(CASE WHEN blueprint_id IN (SELECT item_id FROM character_blueprints)
                             OR blueprint_id IN (SELECT item_id FROM corporation_blueprints)
                        THEN 1 ELSE 0 END)
            FROM {table}
            WHERE blueprint_id IS NOT NULL
            GROUP BY status ORDER BY status
        """)
        rows = cur.fetchall()
        if not rows:
            print(f"  {table}: no jobs with a blueprint_id")
        for status, total, found in rows:
            print(f"  {table}: status={status:<12} {total:>5} jobs, "
                  f"{found:>5} of their blueprints are in the tables")
    print()
    print("  If 'active' jobs show 0 found, ESI omits in-job blueprints -- that is")
    print("  why your copy is missing, and the in-use marking can never fire.")
    conn.close()


def asset_check(search):
    """
    "The blueprint IS in my corp hangar -- why isn't it in the table?"
    -- run with --assets.

    Blueprints reach this app through TWO independent ESI endpoints:
    /blueprints/ (which carries runs and ME) and /assets/ (which carries
    location_flag and a is_blueprint_copy marker, but no runs). If an
    item shows in assets and not in blueprints, the blueprints endpoint
    is not returning it, and the location_flag says where it is sitting
    when that happens -- corp Deliveries being the usual suspect, since
    an invention job's output lands there rather than in a hangar
    division.

    The last block is the general version of the question: every
    blueprint-copy asset whose item_id the blueprint tables don't have,
    grouped by location_flag. A flag with a big count there is a place
    this app is blind to.

    Also prints when corp blueprints and corp assets last synced, since
    "missing" and "synced an hour apart" look identical from the page.
    """
    conn = db.get_connection()
    cur = conn.cursor()

    cur.execute("SELECT type_id, name FROM items WHERE name LIKE ? ORDER BY name",
                (f"%{search}%",))
    matches = cur.fetchall()
    type_ids = [t for t, _ in matches]

    print("=" * 70)
    print("DOES IT EXIST IN ASSETS?")
    print("=" * 70)
    if type_ids:
        placeholders = ",".join("?" * len(type_ids))
        cur.execute(f"""
            SELECT item_id, corporation_id, type_id, location_id, location_flag,
                   quantity, is_blueprint_copy, is_singleton
            FROM corporation_assets WHERE type_id IN ({placeholders})
        """, tuple(type_ids))
        corp_rows = cur.fetchall()
        for (item_id, corp, type_id, location_id, flag, qty, is_copy,
             singleton) in corp_rows:
            cur.execute("SELECT COUNT(*) FROM corporation_blueprints WHERE item_id = ?",
                        (item_id,))
            known = cur.fetchone()[0]
            print(f"  corp asset item_id={item_id} type={type_id} flag={flag} "
                  f"qty={qty} is_blueprint_copy={is_copy} singleton={singleton}")
            print(f"      -> {'present' if known else 'MISSING'} in corporation_blueprints")
        if not corp_rows:
            print("  corporation_assets: none")

        cur.execute(f"""
            SELECT item_id, character_id, type_id, location_id, location_flag, quantity
            FROM character_assets WHERE type_id IN ({placeholders})
        """, tuple(type_ids))
        char_rows = cur.fetchall()
        for item_id, who, type_id, location_id, flag, qty in char_rows:
            cur.execute("SELECT COUNT(*) FROM character_blueprints WHERE item_id = ?",
                        (item_id,))
            known = cur.fetchone()[0]
            print(f"  personal asset item_id={item_id} char={who} flag={flag} qty={qty}")
            print(f"      -> {'present' if known else 'MISSING'} in character_blueprints")
        if not char_rows:
            print("  character_assets: none")

    print()
    print("=" * 70)
    print("WHERE THE BLUEPRINTS ENDPOINT IS BLIND")
    print("=" * 70)
    print("  Blueprint-copy assets whose item_id is NOT in the blueprint tables:")
    cur.execute("""
        SELECT location_flag, COUNT(*)
        FROM corporation_assets
        WHERE is_blueprint_copy = 1
          AND item_id NOT IN (SELECT item_id FROM corporation_blueprints)
        GROUP BY location_flag ORDER BY COUNT(*) DESC
    """)
    rows = cur.fetchall()
    for flag, count in rows:
        print(f"    corp   {flag:<28} {count:>5}")
    if not rows:
        print("    corp   none -- every corp blueprint-copy asset is in the table")
    cur.execute("""
        SELECT location_flag, COUNT(*)
        FROM corporation_assets
        WHERE is_blueprint_copy = 1
          AND item_id IN (SELECT item_id FROM corporation_blueprints)
        GROUP BY location_flag ORDER BY COUNT(*) DESC
    """)
    print("  ...and the flags that DO make it through, for comparison:")
    for flag, count in cur.fetchall():
        print(f"    corp   {flag:<28} {count:>5}")

    print()
    # All THREE corp endpoints, each with its own freshness. Assets and
    # blueprints need Director, jobs needs Factory Manager, so one can go
    # dark while the others stay current -- and a dark jobs endpoint is
    # the quiet one: the row count simply stops moving and the Build
    # Plan's progress freezes while everything else looks healthy.
    cur.execute("SELECT corporation_id, assets_fetched_at, blueprints_fetched_at, "
                "jobs_fetched_at FROM corporations")
    import datetime
    corp_rows = cur.fetchall()
    cur.execute("SELECT corporation_id, COUNT(*) FROM corporation_industry_jobs "
                "GROUP BY corporation_id")
    jobs_by_corp = dict(cur.fetchall())
    for corp, assets_at, bp_at, jobs_at in corp_rows:
        def when(ts):
            if not ts:
                return "never"
            return datetime.datetime.fromtimestamp(
                ts, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        print(f"  corp {corp}: assets synced {when(assets_at)}, "
              f"blueprints synced {when(bp_at)}, "
              f"jobs synced {when(jobs_at)} ({jobs_by_corp.get(corp, 0)} rows)")
        if not jobs_at:
            print("    ^ the industry-jobs endpoint has never succeeded for this corp.")
            print("      It needs Factory Manager AND the")
            print("      esi-industry.read_corporation_jobs.v1 scope -- a token saved")
            print("      before that scope was added 403s whatever roles the character")
            print("      holds, so re-login from the Characters page first.")
            print("      Until it works, jobs run on corp blueprints are invisible:")
            print("      plan progress, in-flight counts and 'what you build' all")
            print("      under-report, and corp-made stock sells with no cost basis.")
    conn.close()


def restock_funnel():
    """
    "Why is nothing being suggested?" -- run with --restock.

    The running-low panel is an INTERSECTION of several conditions, and
    the page shows only the survivors. This prints how many items
    survive each stage, and then every top earner with a verdict, so "my
    better items aren't here" has an answer.

    The five, in the order they are applied:

      1. BUILT    -- you have a delivered manufacturing job for it.
                     Something you buy and resell has no business on a
                     list of things to go make.
      2. UNPLANNED-- no OPEN plan line is watching it. "Open" means not
                     archived and with work left: a line you have
                     finished is watching nothing, so its product comes
                     back as a candidate whether or not you archived it
                     (build_plan.open_plan_products).
      3. TOP EARNER -- it is among your best N by realised profit over
                     the ranking window (your choice, 2026-10-25).
      4. LIVE     -- it is still selling: at least 3 sales, one of them
                     within 30 days. Checked before the stock maths,
                     because days-of-cover divides by the sales rate --
                     when the rate is noise, so is everything built on
                     it.
      5. SHOULD START -- stock on hand would run out before a fresh
                     batch could be built, and there is something left
                     to build once topped up.

    EVERY NUMBER BELOW COMES FROM build_plan.restock_scope, the same
    call the page itself renders. An earlier version of this function
    recomputed the stages here; when the real ranking was fixed to
    filter before cutting to the top N, this kept printing the old pool
    and contradicted the page it was meant to explain. A diagnostic that
    reimplements what it explains drifts from it the moment the logic
    changes, so this one no longer reimplements anything.
    """
    import datetime
    import build_plan as _bp

    scope = _bp.restock_scope()
    funnel = scope["funnel"]
    limit, window_days = scope["limit"], scope["window_days"]
    suggestions, held_out = scope["suggestions"], scope["held_out"]
    by_reason = {}
    for entry in held_out:
        by_reason.setdefault(entry["reason"], []).append(entry)

    print("=" * 70)
    print("RUNNING-LOW FUNNEL")
    print("=" * 70)
    print(f"  settings: top {limit} earners over {window_days} days")
    for label, count in (
            ("1. built before (delivered manufacturing job)", funnel["built"]),
            ("2. ...and not already planned", funnel["unplanned"]),
            ("3. ...and turned a profit in the window", funnel["ranked"]),
            (f"4. ...and among your top {limit} of THOSE", funnel["pool"]),
            ("5. ...minus those held back", funnel["pool"] - len(held_out))):
        print(f"  {label:<46}: {count:>5}")
    print(f"  -> the panel shows {len(suggestions)}")
    print()
    print("  held back, by reason:")
    LABELS = {
        "too_thin": "sells too seldom to read a rate from",
        "not_selling": "has stopped selling",
        "stock_fine": "has enough stock for now",
        "no_chain": "has no blueprint chain the app can follow",
    }
    if not held_out:
        print("    (nothing -- every ranked earner made the list)")
    for reason, entries in sorted(by_reason.items(),
                                  key=lambda kv: -len(kv[1])):
        print(f"    {len(entries):>3}  {LABELS.get(reason, reason)}")

    # The one check still worth making. Both this report and the page
    # read the same function now, so comparing them would be a
    # tautology; what CAN still go wrong is a gate inside that function
    # dropping an item without recording why, which would make the
    # panel's own explanation incomplete.
    accounted = len(suggestions) + len(held_out)
    if accounted != funnel["pool"]:
        print(f"  !! {funnel['pool']} items were considered but only {accounted} are "
              f"accounted for -- a gate in restock_scope is dropping items silently.")

    conn = db.get_connection()
    cur = conn.cursor()
    corp_ids = tuple(report._corp_ids_in_scope(cur, None))
    since = (datetime.datetime.now(datetime.timezone.utc)
             - datetime.timedelta(days=window_days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    profit = report.get_net_profit_by_type_id(since=since)
    # Reuses the page's own definition of "built" rather than running
    # the query again here -- see manufactured_product_ids.
    built = _bp.manufactured_product_ids(cur, corp_ids)
    traded_out = sorted(((t, n) for t, n in profit.items()
                         if n > 0 and t not in built),
                        key=lambda kv: -kv[1])[:limit]
    if traded_out:
        print()
        print("  Top earners EXCLUDED because you don't manufacture them -- these")
        print("  are traded, not built, so they take no slot in the ranking above:")
        for type_id, net in traded_out[:8]:
            cur.execute("SELECT name FROM items WHERE type_id = ?", (type_id,))
            row = cur.fetchone()
            print(f"    {net:>16,.0f} ISK  {(row[0] if row else type_id)}")
    conn.close()

    print()
    print("=" * 70)
    print(f"YOUR TOP {limit} PRODUCED EARNERS, AND WHY EACH IS OR ISN'T SUGGESTED")
    print("=" * 70)
    # Suggestions and held-outs together ARE the pool, and both carry
    # net_profit, so sorting the two lists together reproduces the
    # earner ranking without re-deriving it.
    ranked = sorted(
        [(e["net_profit"], e["name"],
          f"SUGGESTED -- build {e['restock']['suggested_quantity']:,}") for e in suggestions]
        + [(e["net_profit"], e["name"], f"{e['reason']}: {e['detail']}") for e in held_out],
        key=lambda row: -row[0])
    for net, name, verdict in ranked:
        print(f"  {net:>16,.0f} ISK  {name[:40]:<40} {verdict}")
    if not ranked:
        print("  No item you build and haven't planned shows a profit in this window,")
        print("  so nothing can rank and the panel will always be empty. Check that")
        print("  sales are matching into `flips`.")


def order_identity():
    """
    "Does modifying an order reset `issued`, or change the order_id?" --
    run with --orders.

    The maintainer, 2026-10-30, sketching standing-order economics: "I'm not sure
    whether modifying an order resets `issued` or changes the `order_id`.
    Log a few modifications and look."

    No logging needed. order_change_log has been recording exactly this
    since it was created -- its own schema comment says so: "groundwork
    for figuring out whether `issued` resets when you modify an order".
    Every sync compares an order it already knows against what ESI now
    says and writes a row when price, remaining volume or issued differ.
    So the answer is already in his database; it just has never been
    asked for.

    HOW TO READ THE RESULT

      * price changes WITH an issued change  -> modifying resets issued.
        That gives a precise "last touched" timestamp for free, and an
        order's age has to be measured from the ORIGINAL issue, not this.
      * price changes WITHOUT an issued change -> issued is the original
        creation time and survives modification. Age is simple; "when
        did I last reprice" comes from this log instead.
      * no price changes logged at all, while orders clearly do get
        repriced -> the order_id changed, so each reprice looks like one
        order vanishing and a different one appearing. Then an order's
        history has to be stitched together by (type_id, location_id,
        side), which is the expensive case to design for.

    Counts and timestamps only -- no ISK, no wallet, no character names.
    """
    conn = db.get_connection()
    cur = conn.cursor()

    print("=" * 70)
    print("ORDER IDENTITY: what happens to an order when you modify it")
    print("=" * 70)

    cur.execute("SELECT COUNT(*) FROM order_change_log")
    total = cur.fetchone()[0]
    if not total:
        print("  order_change_log is empty -- nothing has been observed changing yet.")
        print("  Reprice an order in game, wait for a sync, and run this again.")
        conn.close()
        return

    cur.execute("""
        SELECT
            SUM(CASE WHEN old_price IS NOT NULL AND new_price IS NOT NULL
                      AND old_price != new_price THEN 1 ELSE 0 END),
            SUM(CASE WHEN old_price IS NOT NULL AND new_price IS NOT NULL
                      AND old_price != new_price
                      AND old_issued IS NOT NULL AND new_issued IS NOT NULL
                      AND old_issued != new_issued THEN 1 ELSE 0 END),
            SUM(CASE WHEN old_issued IS NOT NULL AND new_issued IS NOT NULL
                      AND old_issued != new_issued THEN 1 ELSE 0 END),
            SUM(CASE WHEN old_volume_remain IS NOT NULL AND new_volume_remain IS NOT NULL
                      AND old_volume_remain != new_volume_remain THEN 1 ELSE 0 END)
        FROM order_change_log
    """)
    price_changes, price_and_issued, issued_changes, volume_changes = [
        n or 0 for n in cur.fetchone()]

    print(f"  logged changes                    : {total:>6}")
    print(f"  ...price changed                  : {price_changes:>6}")
    print(f"  ...volume changed (a partial fill): {volume_changes:>6}")
    print(f"  ...issued changed                 : {issued_changes:>6}")
    print(f"  ...price AND issued together      : {price_and_issued:>6}")
    print()

    if price_changes == 0:
        print("  VERDICT: no repricing has ever been observed on an order that kept")
        print("  its id. If you do reprice orders, that means the order_id CHANGES on")
        print("  modification -- each reprice looks like one order closing and another")
        print("  opening, and an order's history has to be stitched by (item, station,")
        print("  side) rather than followed by id.")
    elif price_and_issued == price_changes:
        print("  VERDICT: every observed reprice also moved `issued`, so modifying an")
        print("  order RESETS it. `issued` is therefore 'last modified', not 'created':")
        print("  age has to come from this log's earliest row for the order, and")
        print("  expiry (issued + duration) genuinely restarts on each change.")
    elif price_and_issued == 0:
        print("  VERDICT: reprices never moved `issued`, so it is the ORIGINAL creation")
        print("  time and survives modification. Age is issued -> now, and this log is")
        print("  where 'when did I last touch it' comes from.")
    else:
        print(f"  VERDICT: MIXED -- {price_and_issued} of {price_changes} reprices also moved")
        print("  `issued`. That shouldn't happen for one mechanic; look at the samples")
        print("  below before building anything on either reading.")

    print()
    print("  most recent price changes:")
    cur.execute("""
        SELECT detected_at, order_id, old_price, new_price, old_issued, new_issued
        FROM order_change_log
        WHERE old_price IS NOT NULL AND new_price IS NOT NULL AND old_price != new_price
        ORDER BY id DESC LIMIT 5
    """)
    rows = cur.fetchall()
    if not rows:
        print("    (none)")
    for detected_at, order_id, old_price, new_price, old_issued, new_issued in rows:
        moved = "issued MOVED" if (old_issued != new_issued) else "issued unchanged"
        print(f"    {detected_at[:19]}  order {order_id}  "
              f"price changed, {moved}")

    # How long orders live in practice, which is the other half of step 1.
    cur.execute("SELECT COUNT(*), MIN(issued), MAX(issued) FROM character_orders")
    open_orders, oldest, newest = cur.fetchone()
    print()
    print(f"  open orders right now: {open_orders or 0}")
    if oldest:
        print(f"    oldest issued {oldest[:19]}, newest {newest[:19]}")
    conn.close()


def flag_census():
    """
    "Which corners of my hangars does this app actually see?" -- run
    with --flags.

    ESI returns corp assets and corp blueprints only for the hangar
    DIVISIONS the authorising character has roles for. A division you
    cannot read simply isn't in the response -- not an error, not an
    empty list, just absent. Same for Deliveries, which is where an
    industry job's output lands before anyone moves it.

    So a blueprint you can see perfectly well in the client can be
    invisible here, and nothing anywhere says why. This lists every
    location_flag that DID come back, with counts, so the gap is
    visible: CorpSAG1..7 are divisions 1..7, and anything you use that
    isn't listed is a place this app is blind to.

    Counts and flag names only.
    """
    conn = db.get_connection()
    cur = conn.cursor()

    print("=" * 70)
    print("LOCATION FLAGS PRESENT IN CORP ASSETS")
    print("=" * 70)
    cur.execute("""
        SELECT location_flag, COUNT(*), SUM(is_blueprint_copy)
        FROM corporation_assets GROUP BY location_flag ORDER BY COUNT(*) DESC
    """)
    rows = cur.fetchall()
    for flag, count, copies in rows:
        print(f"  {flag:<28} {count:>7} items, {copies or 0:>5} BPCs")
    if not rows:
        print("  corporation_assets is empty")
    else:
        # Said out loud because the two tables below look like they
        # should agree and don't, and the difference is not a fault.
        # It cost me a double-take reading the maintainer's own census on
        # 2026-10-26: CorpSAG1 showed 1 BPC here and 90 blueprints
        # below.
        print()
        print("  (BPCs counts COPIES only -- an original is an item here but not a")
        print("   copy, so a division full of BPOs reads as 0. And a blueprint")
        print("   installed in a job leaves assets while staying in the blueprint")
        print("   list below, so the two tables are not meant to match.)")

    seen = {r[0] for r in rows}
    divisions = [f"CorpSAG{n}" for n in range(1, 8)]
    missing = [d for d in divisions if d not in seen]
    print()
    print(f"  Divisions returned : {[d for d in divisions if d in seen]}")
    print(f"  Divisions NOT seen : {missing or 'none'}")
    if missing:
        print("  A division missing here is one the authorising character has no role")
        print("  for -- ESI omits it silently. Anything stored there is invisible to")
        print("  this app, however clearly you can see it in the client.")
    if not any("deliver" in f.lower() for f in seen):
        print("  No Deliveries flag came back either, so job output sitting in")
        print("  Deliveries is not visible here.")

    print()
    print("=" * 70)
    print("LOCATION FLAGS PRESENT IN CORP BLUEPRINTS")
    print("=" * 70)
    cur.execute("""
        SELECT location_flag, COUNT(*) FROM corporation_blueprints
        GROUP BY location_flag ORDER BY COUNT(*) DESC
    """)
    for flag, count in cur.fetchall():
        print(f"  {flag or '(null)':<28} {count:>7}")

    print()
    print("=" * 70)
    print("LOCATION FLAGS PRESENT IN PERSONAL ASSETS")
    print("=" * 70)
    cur.execute("""
        SELECT location_flag, COUNT(*) FROM character_assets
        GROUP BY location_flag ORDER BY COUNT(*) DESC LIMIT 25
    """)
    for flag, count in cur.fetchall():
        print(f"  {flag:<28} {count:>7}")
    conn.close()


def sync_health():
    """
    "Is the blueprint table even complete?" -- run with --sync.

    store_character_blueprints inserts with FOREIGN KEY constraints on
    items(type_id) AND stations(location_id), in a plain loop with no
    per-row handling, inside ONE try/except that wraps the whole fetch-
    resolve-store step. So a single blueprint sitting somewhere that
    couldn't be resolved into `stations` -- an unreachable player
    structure, typically -- raises on insert, the commit never runs, and
    that character keeps whatever an OLDER sync left behind. Nothing is
    visible on any page; the only trace is a traceback on the console.

    A blueprint you got recently would then simply never appear, which
    looks exactly like "the plan is ignoring my copy".

    Counts only -- no names, no ISK, no locations beyond whether an id
    resolves.
    """
    conn = db.get_connection()
    cur = conn.cursor()

    print("=" * 70)
    print("BLUEPRINT TABLE HEALTH")
    print("=" * 70)

    cur.execute("""
        SELECT character_id, COUNT(*),
               SUM(CASE WHEN quantity = -1 OR quantity > 0 THEN 1 ELSE 0 END),
               SUM(CASE WHEN quantity = -2 THEN 1 ELSE 0 END)
        FROM character_blueprints GROUP BY character_id
    """)
    rows = cur.fetchall()
    if not rows:
        print("  character_blueprints is EMPTY -- no personal blueprint has ever stored.")
    for character_id, total, originals, copies in rows:
        cur.execute("SELECT name FROM characters WHERE character_id = ?", (character_id,))
        who = cur.fetchone()
        print(f"  character {character_id} ({who[0] if who else '?'}): {total} rows, "
              f"{originals} original(s), {copies} copy/copies")

    cur.execute("""
        SELECT corporation_id, COUNT(*),
               SUM(CASE WHEN quantity = -1 OR quantity > 0 THEN 1 ELSE 0 END),
               SUM(CASE WHEN quantity = -2 THEN 1 ELSE 0 END)
        FROM corporation_blueprints GROUP BY corporation_id
    """)
    rows = cur.fetchall()
    if not rows:
        print("  corporation_blueprints is EMPTY.")
    for corporation_id, total, originals, copies in rows:
        print(f"  corp {corporation_id}: {total} rows, {originals} original(s), "
              f"{copies} copy/copies")

    # Zero copies anywhere is the loud signal: you certainly own some.
    cur.execute("SELECT COUNT(*) FROM character_blueprints WHERE quantity = -2")
    personal_copies = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM corporation_blueprints WHERE quantity = -2")
    corp_copies = cur.fetchone()[0]
    print()
    print(f"  Copies stored anywhere: {personal_copies} personal + {corp_copies} corp")
    if personal_copies + corp_copies == 0:
        print("  !! Not one blueprint COPY is stored. If you own any, the sync is")
        print("     failing or dropping them -- that is the bug, not the plan.")

    # Locations referenced by stored blueprints that have no stations row.
    # These can't be the ones that broke an insert (those never stored),
    # but a lot of them means structure resolution is shaky in general.
    cur.execute("""
        SELECT COUNT(DISTINCT location_id) FROM character_blueprints
        WHERE location_id NOT IN (SELECT location_id FROM stations)
    """)
    unresolved = cur.fetchone()[0]
    print(f"  Stored blueprint locations with no stations row: {unresolved}")

    print()
    print("  NEXT: start the app, let it refresh, and look at the console for")
    print("    'blueprints sync failed unexpectedly'")
    print("  If that appears, one unresolvable location is costing you the whole")
    print("  batch, and the fix is per-row handling in store_character_blueprints.")
    conn.close()


def plan_dump():
    """
    "Why is there only one item in Planned?" -- run with --plan.

    The Planned panel is a plain SELECT over build_plan_items with
    `archived_at IS NULL`, so a line is missing for exactly one of three
    reasons: it was never added, it was archived, or it was deleted.
    This tells them apart, which the page cannot: an archived line is
    hidden unless you tick "show archived", and a deleted one leaves no
    trace at all.

    A line also disappears from view the moment it is COMPLETE if you
    archive it -- `remaining` hits 0 and the page says "Done, archive it
    to clear it off the list". Finishing a build and tidying up is the
    commonest way the panel quietly empties.

    No ISK, no names beyond the item being built.
    """
    conn = db.get_connection()
    cur = conn.cursor()

    cur.execute("SELECT COUNT(*) FROM build_plan_items")
    total = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM build_plan_items WHERE archived_at IS NULL")
    active = cur.fetchone()[0]

    print("=" * 70)
    print(f"BUILD PLAN: {total} row(s) total, {active} active, {total - active} archived")
    print("=" * 70)
    if not total:
        print("  The table is empty -- nothing has ever been added, or every line was")
        print("  deleted (delete removes the row; archive keeps it).")
        conn.close()
        return

    cur.execute("""
        SELECT bpi.id, bpi.product_type_id,
               COALESCE(i.name, 'type_id ' || bpi.product_type_id),
               bpi.target_quantity, bpi.quantity_offset, bpi.note,
               bpi.created_at, bpi.archived_at
        FROM build_plan_items bpi
        LEFT JOIN items i ON i.type_id = bpi.product_type_id
        ORDER BY bpi.created_at
    """)
    import datetime
    for (item_id, type_id, name, target, offset, note, created_at,
         archived_at) in cur.fetchall():
        created = datetime.datetime.fromtimestamp(
            created_at, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M")
        state = "ACTIVE  "
        if archived_at:
            when = datetime.datetime.fromtimestamp(
                archived_at, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M")
            state = f"archived {when}"
        print(f"  id={item_id:<4} {state}  target={target:<6} offset={offset:<6} "
              f"added {created}  {name}")
        if note:
            print(f"        note: {note}")

    # "From a shopping list" is the note the Add-to-plan button writes,
    # so this says whether that button has ever actually landed a row.
    cur.execute("SELECT COUNT(*) FROM build_plan_items WHERE note = 'From a shopping list'")
    from_button = cur.fetchone()[0]
    print()
    print(f"  Added by the 'Add this build to my plan' button: {from_button}")
    if active == 1 and total == 1:
        print("  Only one row has ever existed, so nothing has been lost -- the others")
        print("  were never added.")
    elif active < total:
        print("  Lines are missing from the panel because they are ARCHIVED, not gone.")
        print("  Tick 'show archived' on the Build Plan page to see them.")
    conn.close()


def material_buying_report(hub_name=None, window_days="30", limit="20"):
    """
    "Which components would a buy order save me most on?" -- run with
    --materials [hub] [days].

    The maintainer, 2026-11-03: "which manufacturing components I buy at the
    highest cost. My plan is to set those as buy orders to try and get
    the cost down some."

    Ranked by ISK SAVED over the window, not by unit price and not by
    total spend. What a buy order saves is the spread, and what it
    saves you over a month is the spread times how much you actually
    get through -- so a cheap component bought constantly beats an
    expensive one bought twice a year, and ranking the other way puts
    the wrong rows on top.

    Fill time sits beside every saving because the two are one
    decision: an order that fills slower than you consume the material
    starves the build it was meant to feed, and a stalled build costs
    more than the spread it saved.

    Prints ISK figures and your own purchase quantities. No wallet
    balance, no holdings, nothing about what you own.
    """
    import material_buying

    try:
        window = max(1, int(window_days))
    except (TypeError, ValueError):
        window = material_buying.DEFAULT_WINDOW_DAYS
    try:
        top_n = max(1, int(limit))
    except (TypeError, ValueError):
        top_n = 20

    hub = hub_name or db.get_build_plan_price_hub()
    print("=" * 78)
    print(f"MATERIAL BUYING -- {hub}, last {window} day(s)")
    print("=" * 78)
    print("Building the hub order book -- slow on a cold cache.")
    print()

    try:
        out = material_buying.buy_order_opportunities(hub, window_days=window)
    except Exception as exc:
        print(f"Failed: {type(exc).__name__}: {exc}")
        return

    rows = out["results"]
    if not rows:
        print(f"No manufacturing material reached "
              f"{material_buying.MIN_SPEND_TO_REPORT:,.0f} ISK of purchases in")
        print("this window. Widen the window, or there is simply nothing to act on.")
        return

    print(f"Spent on materials in the window : {out['total_spend']:>18,.0f}")
    print(f"Ceiling on what buy orders save  : {out['total_saving']:>18,.0f}"
          f"   ({out['total_saving'] / out['total_spend'] * 100:.1f}%)"
          if out["total_spend"] else "")
    print(f"Assuming you win {out['share'] * 100:.0f}% of each item's daily volume.")
    if out.get("material_scope") == "sde":
        # The fallback, and it has to announce itself: without any
        # blueprints or job history the material set is every input in
        # the game, so finished products you bought to USE will appear.
        print()
        print("NOTE: you have no blueprints and no industry jobs on record, so")
        print("'material' here means anything consumed by any blueprint in EVE --")
        print("which includes finished ships you bought to fly. Sync your")
        print("blueprints and this narrows to what you actually build with.")
    print()

    # Widths sized for a BILLION-ISK unit price. The maintainer's first run put a
    # 992,900,000 Kronos through a 13-wide column and the quantity,
    # paid and bid ran together into one unreadable number. Prices are
    # whole ISK here for the same reason -- the decimals cost four
    # characters each and settle nothing at this scale.
    print(f"  {'material':<30}{'bought':>12}{'paid':>16}{'best bid':>16}"
          f"{'save/unit':>15}{'SAVE':>16}{'fills':>8}  note")
    shown = 0
    for r in rows:
        if shown >= top_n:
            break
        shown += 1
        if r["fill_days"] is None:
            fills = "?"
        elif r["fill_days"] < 1:
            # "0d" reads as instant and means "under a day"; minerals
            # with enormous daily volume all land here.
            fills = "<1d"
        else:
            fills = f"{r['fill_days']:.0f}d"
        note = ""
        if r["reason"]:
            note = r["reason"]
        elif r["stockout_risk"]:
            # The row that looks best and is worst: a wide spread on
            # something that will not arrive in time.
            note = f"TOO SLOW -- fills in {r['fill_days']:,.0f}d, you use this in {window}d"
        print(f"  {str(r['name'])[:28]:<30}{r['quantity']:>12,}"
              f"{r['avg_unit_price']:>16,.0f}"
              f"{(r['best_bid'] or 0):>16,.0f}"
              f"{(r['saving_per_unit'] or 0):>15,.0f}"
              f"{(r['window_saving'] or 0):>16,.0f}{fills:>8}  {note}")

    print()
    actionable = [r for r in rows
                  if (r["window_saving"] or 0) > 0 and not r["stockout_risk"]
                  and not r["reason"]]
    if actionable:
        total = sum(r["window_saving"] for r in actionable)
        capital = sum(r["capital"] or 0 for r in actionable)
        print(f"{len(actionable)} material(s) would save about {total:,.0f} ISK over "
              f"{window} days")
        print(f"and fill fast enough to keep up.")
        # Said precisely, because the number is large and easy to read
        # as a requirement. It is the whole window's consumption bid for
        # in one go -- the ceiling, not a working balance. Laddering the
        # orders needs far less at any one moment.
        print(f"Bidding for all {window} days at once would commit "
              f"{capital:,.0f} ISK;")
        if capital:
            daily = total / capital / window * 100
            print(f"that is {daily:.2f}%/day on the capital, comparable to the")
            print(f"Return/day figures on My Orders. Laddering the orders instead")
            print(f"of bidding the whole window needs proportionally less.")
    else:
        print("Nothing here both saves money and fills fast enough to rely on.")
    unknown = [r for r in rows if r["fill_days"] is None]
    if unknown:
        print()
        print(f"{len(unknown)} row(s) have no fill estimate. Market history is "
              f"fetched for the")
        print(f"biggest spenders on each run, so a second run at this hub should "
              f"fill most of")
        print(f"those in -- the first one at a hub you do not already trade at is "
              f"the thin one.")
    # BUILD IT INSTEAD? The maintainer, 2026-11-03, on a 250mm Railgun I he pays
    # 160,112 for against an 11,250 bid. The shopping list already
    # substitutes a material for its ingredients -- but only for
    # blueprints he OWNS, so it can never raise the case where buying
    # the blueprint is the answer.
    try:
        material_buying.build_instead_of_buy(hub, rows, window_days=window)
    except Exception as exc:
        print()
        print(f"(Could not cost the build-instead option: {type(exc).__name__}: {exc})")
        rows = []

    worth_building = sorted(
        (r for r in rows
         if r.get("build_window_saving") and r["build_window_saving"] > 0
         and not r.get("owns_blueprint")),
        key=lambda r: -r["build_window_saving"])
    if worth_building:
        print()
        print("=" * 78)
        print("CHEAPER TO BUILD THAN TO BUY -- blueprints you do not own")
        print("=" * 78)
        print("The shopping list only substitutes blueprints you ALREADY own, so")
        print("these never come up there. Costed at ME 0 on an unresearched")
        print("blueprint, inputs at market, install cost NOT included.")
        print()
        print(f"  {'material':<28}{'you pay':>14}{'build for':>14}"
              f"{'save/unit':>14}{'SAVE':>16}  blueprint")
        for r in worth_building[:top_n]:
            payback = ""
            if r["payback_days"] is not None:
                payback = (f"{r['blueprint_price']:,.0f}, pays back in "
                           f"{r['payback_days']:.0f}d")
            elif r["build_reason"]:
                payback = r["build_reason"]
            print(f"  {str(r['name'])[:26]:<28}{r['avg_unit_price']:>14,.0f}"
                  f"{r['build_cost_per_unit']:>14,.0f}"
                  f"{r['build_saving_per_unit']:>14,.0f}"
                  f"{r['build_window_saving']:>16,.0f}  {payback}")
        print()
        print("Payback is the blueprint's CCP reference price over what building")
        print("would save at your current rate -- a guide, not a quote. A T1")
        print("module blueprint is usually NPC-seeded and buyable at any time.")
        print("Install cost and your build slots are not in these figures.")

    print()
    print("The saving is a CEILING, not a forecast: it assumes you outbid the")
    print("current top buy order by 0.01 and win. If you are outbid you either")
    print("reprice (a fee each time -- see --standing) or wait longer.")


def lot_coverage(limit="20"):
    """
    "Which delivered jobs have no cost basis, and what is blocking them?"
    -- run with --lots.

    The maintainer, 2026-11-02: all-time gross trading profit fell from about 2
    billion to 931,697,326. Deleting a synthetic cost-basis row does
    exactly that -- the manufactured stock then has no purchase price,
    so when it sells it lands in unmatched_sales and leaves realized
    profit altogether.

    Two things could be removing them, and this separates them:

      * repair_absurd_cost_basis.py --apply deleted rows over the ratio;
      * manufactured_lots' sanity gate is refusing to re-create them.

    BOTH USE THE SAME THRESHOLD, which is a fault in how I built them: a
    row the repair removes is a row the gate then declines to write, so
    those jobs can never get a cost basis back. This mode shows the
    blocked set and the ratio blocking each, so the threshold can be
    judged against real jobs instead of the one that started it.
    """
    import industry_calculator as ic
    import manufactured_lots as ml

    try:
        top_n = max(1, int(limit))
    except (TypeError, ValueError):
        top_n = 20

    try:
        adjusted_prices = ic.get_adjusted_prices()
    except Exception as exc:
        print(f"Adjusted prices unavailable ({exc}) -- the gate is OFF, so")
        print("nothing is being blocked by it right now.")
        adjusted_prices = {}

    conn = db.get_connection()
    cur = conn.cursor()

    # Delivered jobs, from both tables, against the synthetic rows that
    # should exist for them one-for-one.
    rows = cur.execute("""
        SELECT job_id, blueprint_type_id, product_type_id, runs, cost, end_date,
               'character' AS owner
        FROM character_industry_jobs WHERE status = 'delivered'
        UNION ALL
        SELECT job_id, blueprint_type_id, product_type_id, runs, cost, end_date,
               'corporation' AS owner
        FROM corporation_industry_jobs WHERE status = 'delivered'
    """).fetchall()
    have = {abs(r[0]) for r in cur.execute(
        "SELECT transaction_id FROM transactions WHERE transaction_id < 0")}

    print("=" * 74)
    print("MANUFACTURED COST-BASIS COVERAGE")
    print("=" * 74)
    print(f"delivered jobs on record        {len(rows):,}")
    print(f"with a cost-basis row           {len(have):,}")
    missing = [r for r in rows if r[0] not in have]
    print(f"WITHOUT one                     {len(missing):,}")
    print()
    if not missing:
        print("Every delivered job has a cost basis. Whatever moved the profit")
        print("figure, it was not a missing one.")
        conn.close()
        return

    # Of the missing, how many would the gate refuse today? That is the
    # set the repair can never undo on its own.
    blocked, other = [], []
    for job_id, bp_type, product_type, runs, cost, end_date, owner in missing:
        qty_per_run = ml._get_product_qty_per_run(cur, bp_type, product_type)
        units = (qty_per_run or 0) * (runs or 0)
        adjusted = adjusted_prices.get(product_type)
        name = cur.execute("SELECT name FROM items WHERE type_id = ?",
                           (product_type,)).fetchone()
        name = name[0] if name else f"type {product_type}"
        if not units or not adjusted:
            other.append((job_id, name, units, adjusted, None, end_date, owner))
            continue
        # The gate compares the COMPUTED unit cost, which needs pricing.
        # The install cost alone is a floor on it and needs no pricing at
        # all -- enough to show whether the adjusted price is plausible.
        floor_unit = (cost or 0) / units
        other.append((job_id, name, units, adjusted, floor_unit, end_date, owner))

    print(f"The {min(top_n, len(other))} most recent, with the yardstick the gate uses:")
    print(f"  {'job':>12}  {'item':<32}{'units':>7}{'adjusted':>14}"
          f"{'install/unit':>14}  ended")
    for job_id, name, units, adjusted, floor_unit, end_date, owner in sorted(
            other, key=lambda r: str(r[5]), reverse=True)[:top_n]:
        print(f"  {job_id:>12}  {str(name)[:30]:<32}{units:>7}"
              f"{(adjusted or 0):>14,.2f}{(floor_unit or 0):>14,.2f}  {end_date}")
    print()
    no_yardstick = [r for r in other if not r[3]]
    if no_yardstick:
        print(f"{len(no_yardstick)} of these have NO adjusted price on file, so the")
        print("gate cannot be what is blocking them -- something else skipped")
        print("them (no recipe, unknown item), or they were never synced.")
    print()
    print("WHAT TO DO WITH THIS. Run --jobcost <job id> on one of the rows")
    print("above to see its full re-priced material list. If the recomputed")
    print("unit cost looks reasonable next to the adjusted price, the gate's")
    print("ratio is too tight for your items and should be raised -- tell me")
    print("the figures and I will set it from real data instead of the one")
    print("job that started this.")
    conn.close()


def job_cost_breakdown(job_id, hub_name=None):
    """
    "Which material made this job cost that much?" -- run with
    --jobcost <job_id>.

    The maintainer, 2026-11-02: eight Stasis Webifier II sold against a cost basis
    of 179,104,400.30 each, on what he says was the first batch he ever
    built. A stored lot keeps only the final per-unit figure, so the only
    way to see what went into it is to price the job again.

    IT CALLS THE SAME FUNCTIONS manufactured_lots.sync_manufactured_lots
    calls -- its own units-per-run and material-efficiency helpers, then
    industry_calculator.price_materials with the same arguments (that
    job's own character, corp stock excluded). Re-deriving any of that
    here would produce a number that agreed with the real one on the day
    it was written and drifted afterwards, which is the opposite of a
    diagnostic.

    THE ONE THING IT CANNOT DO is price the job as it was priced THEN.
    Material prices move and cost basis changes as stock turns over, so
    a difference between the recomputed figure and the stored one is not
    by itself a fault. What IS diagnostic is the shape: one line item
    carrying nearly all of the cost, a material priced far above what it
    trades for, or a line that fell back to market when it should not
    have.
    """
    import industry_calculator as ic
    import manufactured_lots as ml

    try:
        job_id = int(job_id)
    except (TypeError, ValueError):
        print("Usage: python diagnose_blueprint.py --jobcost <job_id> [hub]")
        return

    conn = db.get_connection()
    cur = conn.cursor()
    row = cur.execute("""
        SELECT runs, cost, status, blueprint_type_id, blueprint_id,
               product_type_id, character_id, 'character'
        FROM character_industry_jobs WHERE job_id = ?
        UNION ALL
        SELECT runs, cost, status, blueprint_type_id, blueprint_id,
               product_type_id, installer_id, 'corporation'
        FROM corporation_industry_jobs WHERE job_id = ?
    """, (job_id, job_id)).fetchone()
    if row is None:
        print(f"No industry job {job_id} is stored, in either table.")
        print("The synthetic cost-basis transaction outlives the job that")
        print("produced it, so an old lot can have no job left to inspect.")
        conn.close()
        return

    runs, job_install_cost, status, bp_type, bp_instance, product_type, char_id, owner = row
    product_name = cur.execute("SELECT name FROM items WHERE type_id = ?",
                               (product_type,)).fetchone()
    product_name = product_name[0] if product_name else f"type {product_type}"

    stored = cur.execute(
        "SELECT unit_price, quantity, date FROM transactions WHERE transaction_id = ?",
        (-job_id,)).fetchone()

    qty_per_run = ml._get_product_qty_per_run(cur, bp_type, product_type)
    material_efficiency, me_is_actual = ml._resolve_material_efficiency(cur, bp_instance)
    conn.close()

    print("=" * 74)
    print(f"JOB {job_id} -- {product_name}")
    print("=" * 74)
    print(f"owner        {owner} (character_id {char_id})")
    print(f"status       {status}")
    print(f"runs         {runs}")
    print(f"units/run    {qty_per_run}")
    units = (qty_per_run or 0) * (runs or 0)
    print(f"units made   {units}")
    print(f"ESI install  {job_install_cost or 0:,.2f}  (real, charged at job start)")
    print(f"ME used      {material_efficiency}"
          f"{'' if me_is_actual else '  (fallback -- the blueprint instance is gone)'}")
    if stored:
        unit_price, stored_qty, stored_date = stored
        print(f"STORED cost  {unit_price or 0:,.2f} per unit, on {stored_qty} "
              f"unit(s), dated {stored_date}")
        if units:
            print(f"             which is {(unit_price or 0) * units:,.2f} across "
                  f"all {units} unit(s)")
    else:
        print("STORED cost  no synthetic transaction on record for this job")
    print()

    if not qty_per_run or not runs:
        print("Without units/run and runs there is nothing to divide by, which")
        print("is itself the fault -- manufactured_lots skips such a job rather")
        print("than costing it, so a lot existing here would be from older code.")
        return

    requirements = ic.get_material_requirements(bp_type, runs, material_efficiency)
    if not requirements:
        print("No manufacturing recipe on file for this blueprint, so the")
        print("materials cannot be priced at all. Re-run sde_import.py.")
        return

    hub = hub_name or db.get_build_plan_price_hub()
    line_items, materials_cost = ic.price_materials(
        requirements, hub, character_id=char_id, include_corp=False)

    print(f"RE-PRICED NOW at {hub} (today's prices, NOT the prices this job ran at)")
    print(f"  {'material':<34}{'qty':>10}{'unit':>16}{'line cost':>18}  source")
    for line in sorted(line_items, key=lambda l: -(l.get("line_cost") or 0)):
        from_basis = line.get("qty_from_cost_basis") or 0
        from_market = line.get("qty_from_market") or 0
        if line.get("market_unavailable"):
            source = "MARKET PRICE UNAVAILABLE"
        elif from_basis and from_market:
            source = f"{from_basis} at cost, {from_market} at market"
        elif from_basis:
            source = "your cost basis"
        else:
            source = "market"
        unit = (line.get("cost_basis_unit_cost") if from_basis and not from_market
                else line.get("market_unit_cost"))
        print(f"  {str(line.get('name'))[:32]:<34}{line.get('quantity'):>10}"
              f"{unit or 0:>16,.2f}{line.get('line_cost') or 0:>18,.2f}  {source}")

    recomputed_unit = (materials_cost + (job_install_cost or 0)) / units
    print("-" * 74)
    print(f"  {'materials':<34}{'':>10}{'':>16}{materials_cost:>18,.2f}")
    print(f"  {'+ install':<34}{'':>10}{'':>16}{job_install_cost or 0:>18,.2f}")
    print(f"  {'/ units made':<34}{units:>10}{'':>16}{recomputed_unit:>18,.2f} per unit")
    print()

    if stored and stored[0]:
        ratio = (stored[0] / recomputed_unit) if recomputed_unit else None
        print(f"Stored {stored[0]:,.2f} vs recomputed {recomputed_unit:,.2f} per unit")
        if ratio and ratio > 2:
            print(f"  The stored figure is {ratio:,.1f}x the recomputed one.")
            # The number worth testing against, because it is the single
            # commonest way a per-unit field goes wrong.
            if units > 1 and abs(ratio - units) / units < 0.25:
                print(f"  That is close to the {units} units this job made, which is")
                print(f"  what you would see if a WHOLE-BATCH cost had been stored")
                print(f"  as a per-unit one.")
            else:
                print(f"  That is not close to the unit count, so it is more likely")
                print(f"  one mispriced material than a missing division -- look at")
                print(f"  the top of the line-item list above.")
        elif ratio:
            print("  Those are in the same range, so the stored figure was not")
            print("  obviously built wrong -- prices may simply have moved.")


def profit_breakdown(range_key="24h", limit="15"):
    """
    "Where did that number come from?" -- run with --profit [range].

    The maintainer, 2026-11-02: the Overview reported about -1.2 billion traded in
    24 hours. A single total gives no way to tell a real loss from a
    costing fault, so this takes the SAME figure apart, from the same
    functions the page calls, and shows what it is made of.

    Three things it separates, because they fail differently:

      * the profit itself, per item, worst first -- one bad line or
        many;
      * broker fees against gross, since a windowed view charges the
        whole buy-side fee of an order that has barely begun to sell
        (see report.get_profit_by_item's note), which can swamp a short
        window;
      * manufactured lots created in the window, which is where a
        missing industry-jobs sync shows up as stock with no, or a
        wrong, cost basis.

    Prints ISK figures -- that is the point of it -- but nothing about
    wallet balances or holdings beyond what the Overview already shows.
    """
    import report

    try:
        top_n = max(1, int(limit))
    except (TypeError, ValueError):
        top_n = 15

    valid = dict((key, label) for key, label, _days in report.REPORT_RANGES)
    if range_key not in valid:
        print(f"Unknown range {range_key!r}. Try one of: {', '.join(valid)}")
        return
    since = report.range_cutoff(range_key)

    print("=" * 74)
    print(f"PROFIT BREAKDOWN -- {valid[range_key]}")
    print("=" * 74)
    print(f"cutoff: {since or 'all time'}")
    print()

    rows = report.get_profit_by_item(since=since)
    if not rows:
        print("No closed flips in this window at all. A large figure on the")
        print("Overview with nothing here means the number is NOT coming from")
        print("Profit by Item -- say so, it narrows this a lot.")
    gross_total = sum(r[2] for r in rows)
    tax_total = sum(r[3] for r in rows)
    broker_total = sum(r[4] for r in rows)
    net_total = sum(r[5] for r in rows)

    print(f"{'item':<40}{'qty':>8}{'gross':>14}{'tax':>12}{'broker':>14}{'net':>14}")
    worst = sorted(rows, key=lambda r: r[5])[:top_n]
    for name, qty, gross, tax, broker_fee, net in worst:
        print(f"{str(name)[:38]:<40}{qty:>8}{gross:>14,.0f}{tax:>12,.0f}"
              f"{-broker_fee:>14,.0f}{net:>14,.0f}")
    print("-" * 74)
    print(f"{'ALL ITEMS IN WINDOW':<40}{'':>8}{gross_total:>14,.0f}"
          f"{tax_total:>12,.0f}{-broker_total:>14,.0f}{net_total:>14,.0f}")
    print()

    # The page's own two totals, printed side by side with the sum above.
    # If they disagree, the fault is in the page, not the data.
    page_broker = report.get_total_broker_fees(since=since)
    page_sell = report.get_total_sell_value(since=since)
    print(f"Overview cards for the same window:")
    print(f"  total sell value           {page_sell:>18,.0f}")
    print(f"  broker fees (whole account){-page_broker:>18,.0f}")
    print(f"  of which charged to items  {-broker_total:>18,.0f}")
    print(f"  not tied to an item above  {-(page_broker - broker_total):>18,.0f}")
    print()
    if page_sell and abs(broker_total) > abs(page_sell):
        print("  !! Broker fees charged to items EXCEED the window's sell value.")
        print("     That is the known windowed-fee effect: posting a large order")
        print("     charges its fee immediately, and a short window charges the")
        print("     whole fee against whatever little has sold so far. Check the")
        print("     same figure on 'All time' -- if that looks right, the data is")
        print("     fine and the window is the distortion.")
        print()

    # Manufactured lots: where a missing corp industry-jobs sync turns
    # into stock whose cost basis is wrong or absent.
    conn = db.get_connection()
    cur = conn.cursor()
    where, params = report._since_clause("date", since)
    cur.execute(f"""
        SELECT COUNT(*), SUM(quantity_remaining), SUM(unit_price * quantity_remaining)
        FROM lots {where}
    """, params)
    lot_count, lot_qty, lot_value = cur.fetchone()
    print(f"Lots created in this window: {lot_count or 0} "
          f"({lot_qty or 0} units, {lot_value or 0:,.0f} ISK at cost)")
    cur.execute(f"""
        SELECT COUNT(*), SUM(quantity_remaining) FROM lots
        {where} {'AND' if where else 'WHERE'} (unit_price IS NULL OR unit_price = 0)
    """, params)
    zero_count, zero_qty = cur.fetchone()
    if zero_count:
        # Zero-cost stock is the signature of a job whose cost never
        # arrived -- it sells as pure profit, or its absence shows up as
        # a hole somewhere else.
        print(f"  of those, {zero_count} lot(s) have NO cost basis "
              f"({zero_qty or 0} units) -- stock recorded as free")
    # THE COST-BASIS OUTLIERS. A deeply negative GROSS profit (before
    # any fee) can only mean stock recorded as costing more than it sold
    # for, and a handful of lots with an absurd unit_price is by far the
    # commonest way that happens -- a job's TOTAL cost written as a
    # per-unit figure, or a cost attached to one unit instead of the
    # runs it actually produced. Printed next to that item's own market
    # price so the absurdity is visible rather than inferred.
    cur.execute(f"""
        SELECT items.name, lots.type_id, lots.unit_price, lots.quantity_remaining,
               lots.date
        FROM lots JOIN items ON lots.type_id = items.type_id
        {where}
        ORDER BY lots.unit_price DESC
        LIMIT 10
    """, params)
    outliers = cur.fetchall()
    if outliers:
        print()
        print("Most expensive lots created in this window, per unit:")
        print(f"  {'item':<38}{'cost/unit':>16}{'qty':>8}  date")
        for name, type_id, unit_price, qty, date in outliers:
            print(f"  {str(name)[:36]:<38}{unit_price or 0:>16,.2f}{qty:>8}  {date}")
        print("  Compare the top of that list against what the item actually")
        print("  sells for. A cost per unit far above the sale price is the")
        print("  fault -- a job's whole cost recorded against one unit, or")
        print("  against the wrong number of runs.")

    print()
    cur.execute("SELECT COUNT(*), SUM(quantity) FROM unmatched_sales")
    um_count, um_qty = cur.fetchone()
    print(f"Unmatched sales on record (all time): {um_count or 0} "
          f"({um_qty or 0} units) -- sold with no purchase to net against")
    conn.close()
    conn = db.get_connection()
    cur = conn.cursor()
    fwhere, fparams = report._since_clause("flips.closed_date", since)
    cur.execute(f"""
        SELECT items.name, flips.quantity, buy_txn.unit_price, sell_txn.unit_price,
               flips.gross_profit, flips.buy_transaction_id, buy_txn.quantity,
               buy_txn.date
        FROM flips
        JOIN items ON flips.type_id = items.type_id
        JOIN transactions AS buy_txn ON flips.buy_transaction_id = buy_txn.transaction_id
        JOIN transactions AS sell_txn ON flips.sell_transaction_id = sell_txn.transaction_id
        {fwhere}
        ORDER BY flips.gross_profit ASC
        LIMIT 10
    """, fparams)
    worst_flips = cur.fetchall()
    if worst_flips and worst_flips[0][4] < 0:
        print("Worst individual flips in this window -- both sides' unit prices:")
        print(f"  {'item':<30}{'qty':>5}{'bought at':>16}{'sold at':>13}"
              f"{'gross':>15}  source")
        # WHERE THE COST BASIS CAME FROM, which is the question a wrong
        # one actually raises. A NEGATIVE transaction_id is this app's
        # own synthetic "manufactured, not bought" row (-job_id; see
        # Schema.sql and manufactured_lots.py) -- so the sign alone
        # separates "a job was costed wrongly" from "ESI says you really
        # paid this", and those have completely different fixes.
        culprit_jobs = []
        for name, qty, bought, sold, gross, buy_txn_id, buy_qty, buy_date in worst_flips:
            if buy_txn_id is not None and buy_txn_id < 0:
                source = f"MANUFACTURED job {-buy_txn_id}"
                culprit_jobs.append((-buy_txn_id, name, bought, buy_qty, buy_date))
            else:
                source = "market buy"
            print(f"  {str(name)[:28]:<30}{qty:>5}{bought or 0:>16,.2f}"
                  f"{sold or 0:>13,.2f}{gross:>15,.0f}  {source}")

        if culprit_jobs:
            print()
            print("  The manufactured ones, against the job that priced them:")
            seen = set()
            for job_id, name, unit_cost, buy_qty, buy_date in culprit_jobs:
                if job_id in seen:
                    continue
                seen.add(job_id)
                row = cur.execute("""
                    SELECT runs, cost, status, blueprint_type_id, product_type_id
                    FROM character_industry_jobs WHERE job_id = ?
                    UNION ALL
                    SELECT runs, cost, status, blueprint_type_id, product_type_id
                    FROM corporation_industry_jobs WHERE job_id = ?
                """, (job_id, job_id)).fetchone()
                print(f"    job {job_id}: unit cost on record {unit_cost or 0:,.2f}, "
                      f"synthetic buy of {buy_qty} unit(s) dated {buy_date}")
                if row is None:
                    print(f"      no industry job with that id is stored any more --")
                    print(f"      the cost basis outlived the job that produced it")
                    continue
                runs, cost, status, bp_type, product_type = row
                qty_per_run = cur.execute("""
                    SELECT quantity FROM sde_blueprint_products
                    WHERE blueprint_type_id = ? AND activity_id = 1
                      AND product_type_id = ?
                """, (bp_type, product_type)).fetchone()
                per_run = qty_per_run[0] if qty_per_run else None
                print(f"      runs={runs}, ESI install cost={cost or 0:,.2f}, "
                      f"status={status}, units/run={per_run}")
                if runs and per_run:
                    units = runs * per_run
                    implied_total = (unit_cost or 0) * units
                    print(f"      so units produced={units}, and the stored unit "
                          f"cost implies a")
                    print(f"      total job cost of {implied_total:,.2f}")
                    if units > 1:
                        print(f"      If that total looks like the cost of the WHOLE "
                              f"batch, the")
                        print(f"      division by {units} never happened and the lot "
                              f"is {units}x too high.")
    conn.close()
    if worst_flips and worst_flips[0][4] < 0:
        print("  'bought at' is the cost basis the sale was netted against. If")
        print("  that column is wildly above 'sold at', the loss is a costing")
        print("  fault, not a trade -- and the lot list above names where it")
        print("  came from.")
        print()

    print("If 'net' above is roughly the Overview's figure, the number is real")
    print("and the question is which line caused it. If it is nowhere near,")
    print("the fault is between these functions and the page.")


def _token_scopes(access_token):
    """
    The scopes a saved access token actually carries, read out of the
    token itself.

    EVE SSO v2 issues JWTs, and the payload names the granted scopes in
    `scp`. Decoded, NOT verified -- this is not authenticating anything,
    it is asking "what were we given", and the answer is only ever used
    to print a list. Returns (scopes, error).

    Padding is re-added by hand because base64url in a JWT is stripped
    of it; urlsafe_b64decode refuses the string otherwise.
    """
    import base64
    import json

    if not access_token or access_token.count(".") != 2:
        return None, "not a JWT (an old-style opaque token?)"
    payload = access_token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except Exception as exc:
        return None, f"could not decode: {type(exc).__name__}"
    scopes = claims.get("scp")
    if scopes is None:
        return None, "no `scp` claim in the token"
    if isinstance(scopes, str):
        scopes = [scopes]        # CCP sends a bare string for one scope
    return list(scopes), None


def scope_audit():
    """
    "Why did that endpoint say no?" -- run with --scopes.

    SCOPE AND ROLE ARE DIFFERENT GATES and they fail differently, which
    is the whole reason this exists. A scope is granted once, at login,
    and lives inside the token; an in-game role is checked by ESI at the
    moment of the call. Add a scope to this app and every token issued
    before that moment simply does not have it -- refreshing does not
    help, because a refresh renews what was granted and cannot grant
    more. The only fix is logging that character in again.

    From the outside the two look alike: an endpoint stops working for
    one character and keeps working for another. This prints which
    scopes each saved token actually carries, so the question stops
    being a guess.

    Reads the token files on disk and decodes them locally -- no ESI
    call, and no token value is ever printed. Scope names, character
    ids and expiry times only.
    """
    import auth

    character_ids = auth.list_saved_character_ids()
    if not character_ids:
        print("No saved tokens at all -- log a character in from the "
              "Characters page first.")
        return

    conn = db.get_connection()
    names = dict(conn.execute("SELECT character_id, name FROM characters").fetchall())
    conn.close()

    wanted = list(auth.SCOPES)
    print("=" * 70)
    print("WHAT EACH SAVED TOKEN ACTUALLY CARRIES")
    print("=" * 70)
    print(f"The app asks for {len(wanted)} scope(s) at login. A token issued")
    print("before a scope was added will not have it, and refreshing cannot")
    print("add it -- that character has to log in again.")
    print()

    missing_anywhere = {}
    for character_id in sorted(character_ids):
        label = names.get(character_id, f"character_id {character_id}")
        token = auth.load_token(character_id)
        if not token:
            print(f"{label}: token file unreadable")
            continue
        scopes, error = _token_scopes(token.get("access_token"))
        if error:
            print(f"{label}: {error}")
            continue
        missing = [s for s in wanted if s not in scopes]
        extra = [s for s in scopes if s not in wanted]
        status = "all present" if not missing else f"MISSING {len(missing)}"
        print(f"{label} ({character_id}): {len(scopes)} scope(s), {status}")
        for scope in missing:
            print(f"    missing: {scope}")
            missing_anywhere.setdefault(scope, []).append(label)
        for scope in extra:
            print(f"    (extra, no longer asked for: {scope})")

    print()
    print("=" * 70)
    print("PER CORPORATION: WHO COULD ACTUALLY READ ITS JOBS")
    print("=" * 70)
    # Scope-by-character is only half the diagnosis. The corp sync walks
    # EVERY character in a corporation until something satisfies each
    # endpoint, so one member holding the scope is enough -- and if a
    # corp has such a member and the endpoint still failed, the gap is
    # not the scope and re-logging anybody fixes nothing.
    JOBS_SCOPE = "esi-industry.read_corporation_jobs.v1"
    conn = db.get_connection()
    members = conn.execute(
        "SELECT corporation_id, character_id, name FROM characters "
        "WHERE corporation_id IS NOT NULL ORDER BY corporation_id").fetchall()
    corp_names = dict(conn.execute(
        "SELECT corporation_id, name FROM corporations").fetchall())
    conn.close()

    by_corp = {}
    for corporation_id, character_id, name in members:
        by_corp.setdefault(corporation_id, []).append((character_id, name))

    if not by_corp:
        print("No character has a synced corporation_id, so no corp can be read")
        print("at all -- that is a different problem from a missing scope.")
    for corporation_id, roster in sorted(by_corp.items()):
        label = corp_names.get(corporation_id, f"corporation {corporation_id}")
        able, unable = [], []
        for character_id, name in roster:
            token = auth.load_token(character_id)
            scopes = _token_scopes(token.get("access_token"))[0] if token else None
            (able if scopes and JOBS_SCOPE in scopes else unable).append(
                name or character_id)
        print(f"{label} ({corporation_id}): {len(roster)} member(s) known")
        if able:
            print(f"    CAN ask for jobs (scope present): {', '.join(map(str, able))}")
            print(f"    So a jobs failure here is NOT the scope -- it is the")
            print(f"    Factory Manager role on those characters, in-game.")
        else:
            print(f"    NOBODY here has the jobs scope.")
        if unable:
            print(f"    missing the scope: {', '.join(map(str, unable))}")

    print()
    print("=" * 70)
    print("THE CORP ENDPOINTS, AND WHAT EACH ONE NEEDS")
    print("=" * 70)
    # Named explicitly because these are the three that fail in ways
    # that look identical from the outside, and the roles DIFFER.
    for scope, role, endpoint in (
            ("esi-assets.read_corporation_assets.v1", "Director", "corp assets"),
            ("esi-corporations.read_blueprints.v1", "Director", "corp blueprints"),
            ("esi-industry.read_corporation_jobs.v1", "Factory Manager",
             "corp industry jobs")):
        lacking = missing_anywhere.get(scope)
        if lacking:
            print(f"{endpoint}: scope MISSING from {len(lacking)} token(s) "
                  f"-- {', '.join(lacking)}")
            print(f"    those characters cannot read it whatever their role. "
                  f"Log them in again.")
            # Say the next gate now rather than after the re-login: the
            # scope and the role are checked in that order, and finding
            # out about the second one only after fixing the first is
            # two trips for no reason.
            print(f"    after that, the remaining gate is the {role} role "
                  f"in-game.")
        else:
            print(f"{endpoint}: scope present on every token. If it still "
                  f"fails, that is the {role} role, not the scope.")
    print()
    print("401 vs 403 is the other half of the answer: 401 means the TOKEN")
    print("was rejected (missing scope, revoked, or no longer valid), 403")
    print("means the token was fine and the CHARACTER lacks the role.")


def _percentiles(values, labels=(5, 25, 50, 75, 95)):
    """Where the numbers actually sit, so a threshold can be placed
    rather than guessed at a second time."""
    clean = sorted(v for v in values if v is not None)
    if not clean:
        return None
    out = []
    for pct in labels:
        idx = min(len(clean) - 1, int(round((pct / 100.0) * (len(clean) - 1))))
        out.append((pct, clean[idx]))
    return out


def _print_distribution(title, values, unit="", limits=""):
    rows = _percentiles(values)
    print(f"  {title}{(' -- ' + limits) if limits else ''}")
    if not rows:
        print("      (nothing measured)")
        return
    line = "      " + "  ".join(f"p{pct}={value:,.1f}{unit}" for pct, value in rows)
    print(line)


def standing_screen(hub_name="Jita", isk_budget=None):
    """
    Run the slow-order screen (standing_orders.find_standing_candidates)
    from the command line and show BOTH halves of the result: what came
    through, and what the thresholds did to everything else.

    The second half is the point. A tally saying "47 too thin" cannot
    tell you whether the floor is in the right place; the distribution
    it was drawn from can. Every threshold in that module was a guess
    made against invented test data, and this is how they stop being
    guesses.

    It calls the SAME function the page calls -- it does not re-implement
    the filters. A diagnostic that reimplements what it is diagnosing
    agrees with the code exactly once, on the day it is written.
    """
    import standing_orders
    import station_trading

    budget = (station_trading.DEFAULT_ISK_BUDGET if isk_budget is None
              else float(isk_budget))
    share = standing_orders.get_market_share()

    print(f"Standing-order screen: {hub_name}, {budget:,.0f} ISK per item, "
          f"assuming {share * 100:.0f}% of daily volume is yours.")
    print("Building the hub order book -- this is the slow part, a minute or so")
    print("on a cold cache. Market history is cached for a day, so a second run")
    print("right after this one is quick.")
    print()

    measurements = []
    try:
        out = standing_orders.find_standing_candidates(
            hub_name, isk_budget=budget, measurements=measurements)
    except Exception as exc:
        print(f"The screen failed: {type(exc).__name__}: {exc}")
        return

    rejected = out["rejected"]
    print(f"Spreads on this book that cleared the fee check : "
          f"{out['candidates_total']:,}")
    print(f"  still plausible (not an abandoned book)        : {out['in_band_total']:,}")
    print(f"  deep enough to be worth a history lookup       : {out['pool_checked']:,}"
          f"   (cap is {standing_orders.SLOW_CANDIDATE_POOL})")
    print(f"  survived every filter                          : {out['total_found']:,}")
    if out["in_band_total"] > out["pool_checked"]:
        print(f"  ...so {out['in_band_total'] - out['pool_checked']:,} plausible spread(s) "
              f"were never measured. Raise the pool cap to see further down.")
    print()

    print("Why candidates fell out:")
    for key, count in rejected.items():
        if count:
            print(f"  {key:<20} {count:,}")
    if not any(rejected.values()):
        print("  (nothing was rejected)")
    print()

    # The distributions. Each one is printed against the threshold that
    # acts on it, so "my floor sits at the 4th percentile" is readable
    # straight off the line rather than worked out afterwards.
    print("What the measured candidates actually looked like:")
    _print_distribution(
        "daily volume (units)", [m["daily_volume"] for m in measurements],
        limits=f"band is {standing_orders.SLOW_MIN_DAILY_VOLUME:,} to "
               f"{standing_orders.SLOW_MAX_DAILY_VOLUME:,}")
    _print_distribution(
        "competing orders (worst side)", [m["competing"] for m in measurements],
        limits="not filtered on -- shown because it is what the pool is ranked by")
    _print_distribution(
        "price movement", [m["volatility_pct"] for m in measurements], unit="%",
        limits=f"cutoff is {standing_orders.SLOW_MAX_VOLATILITY_PCT}%")
    _print_distribution(
        "round-trip cycle (days)", [m["cycle_days"] for m in measurements], unit="d",
        limits=f"cutoff is {standing_orders.SLOW_MAX_FILL_DAYS:.0f}d")
    _print_distribution(
        "margin after fees", [m["margin_pct"] * 100 for m in measurements], unit="%",
        limits=f"anything over {standing_orders.SLOW_MAX_MARGIN_PCT * 100:.0f}% is "
               f"dropped as an abandoned book")
    print()

    # The near-misses matter more than the comfortable rejections: if a
    # threshold is in the wrong place, this is where it shows.
    near = [m for m in measurements
            if m["verdict"] == "too_slow" and m["cycle_days"]
            and m["cycle_days"] <= standing_orders.SLOW_MAX_FILL_DAYS * 2]
    if near:
        print(f"{len(near)} candidate(s) were rejected as too slow but would clear "
              f"inside twice the window.")
        print("  (i.e. a smaller per-item budget would bring them back)")
        print()

    results = out["results"]
    if not results:
        print("Nothing came through. The tally above says which threshold to move.")
        return

    print(f"Top {min(15, len(results))} by return per day:")
    print(f"  {'item':<42}{'ret/day':>9}{'cycle':>8}{'capital':>14}"
          f"{'margin':>8}{'vol/day':>10}{'move':>7}{'comp':>12}")
    for r in results[:15]:
        print(f"  {r['name'][:40]:<42}"
              f"{r['return_per_day'] * 100:>8.2f}%"
              f"{r['cycle_days']:>7.0f}d"
              f"{r['total_capital_required']:>14,.0f}"
              f"{r['margin_pct'] * 100:>7.1f}%"
              f"{r['avg_daily_volume']:>10,.0f}"
              f"{r['volatility_pct']:>6.1f}%"
              f"{str(r['buy_order_count']) + '/' + str(r['sell_order_count']):>12}")


def _print_sync_status(cur, empty=False):
    """
    Who has successfully synced contracts, and when.

    This is the difference between "checked, nothing there" and "never
    checked", which an empty contracts table cannot express on its own.
    ESI only serves a 30-day window, so a character that has never
    synced is losing history permanently while one that syncs and finds
    nothing is perfectly healthy -- opposite situations that looked
    identical until characters.contracts_synced_at was added.
    """
    cur.execute("PRAGMA table_info(characters)")
    if "contracts_synced_at" not in {r[1] for r in cur.fetchall()}:
        print("(characters.contracts_synced_at is missing -- start the app once")
        print(" to run migrations, then this report can tell 'synced, found")
        print(" nothing' from 'never synced'.)")
        print("")
        return

    rows = cur.execute("""
        SELECT name, contracts_synced_at FROM characters
        WHERE COALESCE(is_active, 1) = 1 ORDER BY name
    """).fetchall()
    if not rows:
        return

    synced = [r for r in rows if r[1]]
    never = [r for r in rows if not r[1]]

    print("Contract sync:")
    for name, when in synced:
        stamp = time.strftime("%Y-%m-%d %H:%M", time.localtime(when))
        print(f"  {name[:28]:<30} last synced {stamp}")
    for name, _ in never:
        print(f"  {name[:28]:<30} NEVER SYNCED")
    print("")

    if never:
        print("  A character that has never synced is not capturing contracts at")
        print("  all. Usually the token predates the contracts scope: a scope")
        print("  cannot be added by refreshing, so that character has to log in")
        print("  again from the Characters page. Run --scopes to confirm, and")
        print("  watch the refresh log for `contracts sync skipped (403 ...)`.")
        print("")
    elif empty:
        print("  Every active character has synced, so this is the real answer:")
        print("  you have no contracts in ESI's 30-day window. Nothing is wrong.")
        print("")


def contract_report(*args):
    """
    What the contract capture layer has actually got.

    Answers, in order: is the scope even granted; how many contracts are
    stored and over what span; what kinds they are; what the selling and
    the hauling sides look like; and how much of the item backlog is
    still unread.

    ESI SERVES ONLY THE LAST 30 DAYS (plus anything still in_progress),
    with no way to ask for more. So the span line below is the real
    answer to "how far back does this go" -- it grows as the app keeps
    running and can never be backfilled. A span shorter than the time
    since the scope was granted means refreshes were missed, and those
    contracts are gone for good.
    """
    conn = db.get_connection()
    cur = conn.cursor()

    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='contracts'")
    if cur.fetchone() is None:
        print("No `contracts` table. Restart the app once -- the table is created")
        print("on startup by db.run_schema_migrations().")
        conn.close()
        return

    total = cur.execute("SELECT COUNT(*) FROM contracts").fetchone()[0]
    if not total:
        print("No contracts stored.")
        print("")
        # Which of the two meanings this has is exactly what
        # characters.contracts_synced_at exists to answer. Before that
        # column this branch guessed, and always guessed "misconfigured"
        # -- wrong, and alarming, for the ordinary case of a character
        # who simply has not traded by contract this month.
        _print_sync_status(cur, empty=True)
        conn.close()
        return

    span = cur.execute("""
        SELECT MIN(date_issued), MAX(date_issued) FROM contracts
        WHERE date_issued IS NOT NULL
    """).fetchone()
    print(f"{total} contract(s) stored.")
    if span and span[0]:
        print(f"  issued between {span[0][:10]} and {span[1][:10]}")
        print("  (ESI serves 30 days; this window only grows from here and")
        print("   cannot be backfilled.)")
    print("")

    _print_sync_status(cur)

    print("By type and status:")
    rows = cur.execute("""
        SELECT COALESCE(type, '?'), COALESCE(status, '?'), COUNT(*)
        FROM contracts GROUP BY type, status ORDER BY COUNT(*) DESC
    """).fetchall()
    for ctype, status, count in rows:
        print(f"  {ctype:<22}{status:<18}{count:>6}")
    print("")

    # EVERY contract counted above must appear in exactly one line below,
    # and `reported` tallies them so that claim is checked rather than
    # asserted. The first version of this section filtered finished item
    # exchanges to price > 0, which silently dropped free transfers --
    # one contract in the table above, zero in the detail, and nothing
    # saying why. A figure that disappears without a stated reason is
    # this codebase's most expensive recurring bug.
    reported = 0

    print("Item exchange:")
    sold = cur.execute("""
        SELECT COUNT(*), COALESCE(SUM(price), 0), COALESCE(SUM(volume), 0)
        FROM contracts
        WHERE type = 'item_exchange' AND status = 'finished'
          AND COALESCE(price, 0) > 0
    """).fetchone()
    # price = 0 is not a non-event: moving stock between your own
    # characters is a free item exchange, and the m3 moved is the whole
    # point of it. Reported as its own line rather than folded into the
    # sold total, which would invent revenue that was never earned.
    moved = cur.execute("""
        SELECT COUNT(*), COALESCE(SUM(volume), 0)
        FROM contracts
        WHERE type = 'item_exchange' AND status = 'finished'
          AND COALESCE(price, 0) = 0
    """).fetchone()
    outstanding = cur.execute("""
        SELECT COUNT(*), COALESCE(SUM(price), 0) FROM contracts
        WHERE type = 'item_exchange' AND status = 'outstanding'
    """).fetchone()
    other_ie = cur.execute("""
        SELECT COUNT(*) FROM contracts
        WHERE type = 'item_exchange'
          AND COALESCE(status, '?') NOT IN ('finished', 'outstanding')
    """).fetchone()[0]

    # Values are formatted to strings FIRST and then padded, so the
    # columns hold their width whatever the magnitude. Right-padding a
    # raw float with a thousands separator is what collapsed these
    # tables into unreadable runs of digits once figures reached the
    # billions (2026-11-02).
    def _row(label, count, money, vol):
        print(f"  {label:<24}{count:>5}  {money:>22}  {vol:>16}".rstrip())

    _row("finished, sold", sold[0], f"{sold[1]:,.0f} ISK", f"{sold[2]:,.0f} m3")
    _row("finished, free transfer", moved[0], "--", f"{moved[1]:,.0f} m3")
    _row("outstanding", outstanding[0], f"{outstanding[1]:,.0f} ISK asked", "")
    if other_ie:
        _row("other states", other_ie, "cancelled/expired", "")
    reported += sold[0] + moved[0] + outstanding[0] + other_ie
    print("")

    print("Courier:")
    courier = cur.execute("""
        SELECT COALESCE(status, '?'), COUNT(*),
               COALESCE(SUM(reward), 0), COALESCE(SUM(collateral), 0),
               COALESCE(SUM(volume), 0)
        FROM contracts WHERE type = 'courier'
        GROUP BY status ORDER BY COUNT(*) DESC
    """).fetchall()
    if not courier:
        print("  none stored.")
    for status, count, reward, collateral, volume in courier:
        print(f"  {status:<16}{count:>5}  reward {reward:>14,.0f}"
              f"  collateral {collateral:>16,.0f}  {volume:>12,.0f} m3")
        reported += count
    print("")

    others = cur.execute("""
        SELECT COALESCE(type, '?'), COALESCE(status, '?'), COUNT(*)
        FROM contracts
        WHERE COALESCE(type, '?') NOT IN ('item_exchange', 'courier')
        GROUP BY type, status ORDER BY COUNT(*) DESC
    """).fetchall()
    if others:
        print("Other contract types:")
        for ctype, status, count in others:
            print(f"  {ctype:<22}{status:<18}{count:>6}")
            reported += count
        print("")

    # The self-check. If this ever fails a contract is being counted in
    # the type/status table and shown nowhere, which is the bug this
    # section was rewritten to kill -- so it is reported loudly rather
    # than left for someone to notice by subtracting columns by hand.
    if reported != total:
        print(f"  !! {total} stored but {reported} shown above -- "
              f"{abs(total - reported)} unaccounted for.")
        print("     This is a bug in this report, not in the data.")
        print("")

    read = cur.execute(
        "SELECT COUNT(*) FROM contracts WHERE items_fetched_at IS NOT NULL").fetchone()[0]
    item_rows = cur.execute("SELECT COUNT(*) FROM contract_items").fetchone()[0]
    print(f"Item lists read for {read}/{total} contract(s); {item_rows} item row(s).")
    if read < total:
        print(f"  {total - read} still queued. Items are read "
              f"{CONTRACT_ITEMS_PER_REFRESH_HINT} per character per refresh, so a")
        print("  backlog drains over the next few refreshes. Unlike the contracts")
        print("  themselves, items never expire from ESI -- a queued one is not at risk.")

    if item_rows:
        print("")
        print("Most-contracted items (included in the contract, by quantity):")
        top = cur.execute("""
            SELECT COALESCE(i.name, 'type_id ' || ci.type_id) AS name,
                   SUM(ci.quantity) AS qty, COUNT(DISTINCT ci.contract_id) AS contracts
            FROM contract_items ci
            LEFT JOIN items i ON i.type_id = ci.type_id
            WHERE ci.is_included = 1
            GROUP BY ci.type_id ORDER BY qty DESC LIMIT 15
        """).fetchall()
        print(f"  {'item':<42}{'qty':>12}{'contracts':>11}")
        for name, qty, contracts in top:
            print(f"  {name[:40]:<42}{qty:>12,}{contracts:>11}")

    conn.close()


# Mirrors app_routes.character_data.CONTRACT_ITEMS_PER_REFRESH. Not
# imported from there: that module imports app, and importing app sets
# app._START_BACKGROUND_WATCHERS running (the digest.py lesson,
# 2026-11-02) -- a read-only diagnostic must not start the alert and
# character-data watchers just to print a number. Kept as a plain int so
# the mismatch, if it ever drifts, is a wrong hint rather than a wrong
# behaviour.
CONTRACT_ITEMS_PER_REFRESH_HINT = 20


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    if sys.argv[1] == "--sync":
        sync_health()
    elif sys.argv[1] == "--plan":
        plan_dump()
    elif sys.argv[1] == "--restock":
        restock_funnel()
    elif sys.argv[1] == "--flags":
        flag_census()
    elif sys.argv[1] == "--orders":
        order_identity()
    elif sys.argv[1] == "--materials":
        material_buying_report(*sys.argv[2:])
    elif sys.argv[1] == "--lots":
        lot_coverage()
    elif sys.argv[1] == "--jobcost":
        job_cost_breakdown(*sys.argv[2:])
    elif sys.argv[1] == "--profit":
        profit_breakdown(*sys.argv[2:])
    elif sys.argv[1] == "--scopes":
        scope_audit()
    elif sys.argv[1] == "--contracts":
        contract_report(*sys.argv[2:])
    elif sys.argv[1] == "--standing":
        standing_screen(*sys.argv[2:])
    elif sys.argv[1] == "--assets":
        asset_check(" ".join(sys.argv[2:]) or "Blueprint")
    elif sys.argv[1] == "--jobs":
        job_check(" ".join(sys.argv[2:]) or "Blueprint")
    else:
        main(" ".join(sys.argv[1:]))
