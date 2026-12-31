import time
from datetime import datetime, timedelta, timezone
import bisect
from urllib.parse import parse_qs, urlparse

import db
from db import get_connection, is_corp_assets_enabled, CORP_SYNC_FAILURE_LIMIT
from arbitrage_calculator import get_effective_fee_components
import market_universe


# ---------------------------------------------------------------------------
# TIME RANGES for the Overview page's realized-profit figures (the maintainer,
# 2026-10-04: "I would like to be able to adjust what gross trading profit,
# broker fees, net after fees, and effective fee rate show over time. Last
# day, week, month, ect").
#
# Every date column these functions filter on (flips.closed_date,
# journal_entries.date, transactions.date) is an ISO-8601 UTC string with a
# trailing Z, straight from ESI -- verified across all three tables on real
# data. That format sorts lexicographically in the same order it sorts
# chronologically, so a plain string >= comparison is a correct date filter,
# with no date parsing in SQL and no per-row function calls.
#
# On indexes, measured with EXPLAIN QUERY PLAN rather than assumed (an
# earlier version of this comment claimed all three were indexed, which was
# wrong): journal_entries uses idx_journal_entries_ref_type_date and seeks
# properly; flips and transactions both SCAN, because the only indexes on
# them lead with type_id. That costs little at this data's size, and the
# scans were never where the time went -- see get_profit_timeseries, where
# the cost was date PARSING, since removed. If these tables ever grow by an
# order of magnitude, indexes on flips(closed_date) and
# transactions(is_buy, date) are the cheap next step.
#
# `since` is always a cutoff string of that shape or None for all-time.
# None is threaded through every function rather than defaulting to a range,
# so existing callers are untouched.
# ---------------------------------------------------------------------------

REPORT_RANGES = (
    ("24h", "Last 24 hours", 1),
    ("7d", "Last 7 days", 7),
    ("30d", "Last 30 days", 30),
    ("90d", "Last 90 days", 90),
    ("1y", "Last year", 365),
    ("all", "All time", None),
)
DEFAULT_REPORT_RANGE = "all"


def range_cutoff(range_key):
    """
    The ISO-8601 UTC cutoff string for one REPORT_RANGES key, or None for
    "all" and for anything unrecognised.

    Unrecognised keys fall back to all-time rather than raising: the key
    arrives from a query parameter, so a stale bookmark or a hand-edited URL
    should quietly show everything rather than error.

    Rolling windows back from now, not calendar boundaries -- "last 7 days"
    means the last 168 hours, which is what the maintainer asked for and what the
    labels say.
    """
    days = dict((key, d) for key, _label, d in REPORT_RANGES).get(range_key)
    if not days:
        return None
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    return cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")


def profit_range_from_referrer(referrer):
    """
    {"profit_range": key} pulled out of an Overview URL, or {} when there
    isn't a valid one. Built for `redirect(url_for("report", **...))` so an
    in-page action returns you to the range you were looking at.

    Takes the referrer STRING rather than touching flask.request, so this
    stays a pure function in a module that has no web dependency and both
    route modules can use it without importing each other.

    Validates against REPORT_RANGES exactly as the Overview route does --
    the value comes off an inbound header, so it is not trusted to be one
    of ours, and an unknown key yields {} (a bare "/", i.e. all-time)
    rather than being echoed back into a redirect target.
    """
    if not referrer:
        return {}
    try:
        query = urlparse(referrer).query
    except ValueError:
        return {}
    values = parse_qs(query).get("profit_range") or []
    if values and values[0] in dict((k, l) for k, l, _d in REPORT_RANGES):
        return {"profit_range": values[0]}
    return {}


# The filters on My Orders. "all" is the default and has no address of its own.
ORDER_FILTERS = ("undercut", "below", "sell", "buy")


def order_filter_from_referrer(referrer):
    """
    {"show": key} from a My Orders URL, or {}: profit_range_from_referrer
    for the other page, so Refresh and the hub picker come back to the
    orders that were being looked at. Validated the same way.
    """
    try:
        values = parse_qs(urlparse(referrer or "").query).get("show") or []
    except ValueError:
        return {}
    return {"show": values[0]} if values and values[0] in ORDER_FILTERS else {}


def _since_clause(column, since, first=True):
    """
    ("AND col >= ?", [since]) or ("", []) -- so each query below can splice
    an optional filter in without duplicating the whole SQL string.

    `first` picks WHERE vs AND for queries that have no other condition.
    """
    if not since:
        return "", []
    keyword = "WHERE" if first else "AND"
    return f"{keyword} {column} >= ?", [since]


# What placing or repricing an order costs. In a player structure that is
# two journal entries: the owner's share as brokers_fee and the SCC's as
# market_provider_tax. Until 2026-12-23 the second was thrown away when the
# journal was read, so ESI's 30 days are as far back as there are any.
# Negative only: a structure's owner is PAID one.
BROKER_FEES_SQL = "(ref_type = 'brokers_fee' OR (ref_type = 'market_provider_tax' AND amount < 0))"


def get_broker_fees_by_type_id(since=None):
    """
    Attributes each broker fee in the journal to the item (type_id) of
    the order that caused it, via an EXACT match between the fee's
    journal timestamp and an order's ESI "issued" value at that instant.

    Broker fees carry NO order/item reference of their own in ESI's data
    -- confirmed against official ESI docs/forums (a known, longstanding
    limitation) and against this account's own journal (1,000+ brokers_fee
    entries, all with a null context_id). The only way to recover the
    link at all is this timestamp join, which only works because it's
    been confirmed (see order_change_log) that ESI resets an order's
    "issued" field to the precise instant you create or reprice it, and
    that instant exactly matches the brokers_fee entry's own timestamp --
    verified against this account's real data: 4 order modifications, 4
    fee charges, matched to the second, 4-for-4.

    Only covers fees from whenever order_change_log started being
    populated onward -- there's no way to retroactively recover which
    order/item a fee from before that existed belongs to. Those, plus any
    fee whose timestamp doesn't match exactly one known order (either no
    match, or -- rare -- more than one order touched in the same second,
    which this deliberately refuses to guess between), fall into the
    unattributed_total bucket rather than being silently dropped or
    guessed at.

    Also splits fees_by_type_id into buy_fees_by_type_id and
    sell_fees_by_type_id: the same per-type_id totals, restricted to fees
    caused specifically by a BUY order or a SELL order respectively. This
    needs order_change_log.is_buy_order, which is nullable -- rows logged
    before that column existed have is_buy_order=NULL, and a handful of
    (type_id, timestamp) combinations end up with a candidate set that's
    neither cleanly {buy} nor cleanly {sell} (a NULL-side candidate mixed
    with a known one, or -- shouldn't happen, but not asserted against --
    candidates that disagree on the side). Those side-ambiguous fees are
    real and attributed to a real item, but WHICH side charged them isn't
    known, so rather than guess (defaulting them into "sell" the way an
    earlier version of this function did, which silently overcharged
    those items' realized profit) they're folded into unattributed_total
    instead -- same "don't guess" policy as everywhere else in this
    function, just applied one level deeper than the type_id match.
    get_holdings_with_cost_basis() uses buy_fees_by_type_id to fold the
    broker fee already sunk into acquiring stock you're still holding
    into that stock's cost basis, without also touching fees that came
    from a sell order instead.

    Returns (fees_by_type_id, unattributed_total, buy_fees_by_type_id,
    sell_fees_by_type_id): fees_by_type_id is {type_id: total_fees_isk}
    (positive numbers, fees are stored as negative journal amounts),
    combined across buy orders, sell orders, AND side-ambiguous fees;
    unattributed_total is the ISK sum of every brokers_fee entry that
    couldn't be matched to exactly one item OR couldn't be confidently
    assigned a side; buy_fees_by_type_id and sell_fees_by_type_id are the
    same shape as fees_by_type_id, each restricted to its side (both are
    subsets of fees_by_type_id, and together with the side-ambiguous
    portion folded into unattributed_total, they account for all of it).
    """
    fees_by_type_id = {}
    buy_fees_by_type_id = {}
    sell_fees_by_type_id = {}
    unattributed_total = 0.0
    for _date, fee, type_id, is_buy in _attributed_broker_fees(since):
        if type_id is None:
            unattributed_total += fee
            continue
        side = buy_fees_by_type_id if is_buy else sell_fees_by_type_id
        for totals in (fees_by_type_id, side):
            totals[type_id] = totals.get(type_id, 0.0) + fee
    return fees_by_type_id, unattributed_total, buy_fees_by_type_id, sell_fees_by_type_id


def _attributed_broker_fees(since=None):
    """
    [(date, fee, type_id, is_buy)] for every broker fee charged, with
    type_id and is_buy None where it can't be tied to one item and side.
    The matching itself; get_broker_fees_by_type_id explains the method
    and totals it, and get_profit_timeseries needs the dates.
    """
    conn = get_connection()
    cur = conn.cursor()

    # Every (type_id, issued, is_buy_order) combination any of our own
    # orders have ever had. order_change_log.new_issued covers both an
    # order's creation (old_issued NULL) and every later reprice;
    # character_orders.issued is folded in as a safety net for currently-
    # open orders (harmless overlap -- see the module docstring above for
    # why a handful of orders that were already open before this tracking
    # started won't have a order_change_log row for their current issued
    # value). character_orders.is_buy_order always exists (it's an
    # original column); order_change_log.is_buy_order is NULL for rows
    # logged before that column was added.
    cur.execute("""
        SELECT type_id, new_issued, is_buy_order FROM order_change_log WHERE new_issued IS NOT NULL
        UNION
        SELECT type_id, issued, is_buy_order FROM character_orders WHERE issued IS NOT NULL
    """)
    candidates_by_issued = {}
    for type_id, issued, is_buy_order in cur.fetchall():
        candidates_by_issued.setdefault(issued, set()).add((type_id, is_buy_order))

    since_sql, since_params = _since_clause("date", since, first=False)
    cur.execute(
        f"SELECT date, amount FROM journal_entries WHERE {BROKER_FEES_SQL} {since_sql}",
        since_params,
    )
    fee_rows = cur.fetchall()
    conn.close()

    attributed = []
    for date, amount in fee_rows:
        fee = abs(amount)
        candidates = candidates_by_issued.get(date)
        # Ambiguity check is on type_id alone, same as before an
        # order's side was tracked at all -- two DIFFERENT orders of the
        # SAME item sharing a timestamp is still "don't guess", but two
        # rows for the same (type_id, timestamp) that only differ because
        # one has is_buy_order=NULL and one has it set isn't a real
        # ambiguity about WHICH item, just about which side -- handled
        # separately below.
        type_ids = {c[0] for c in candidates} if candidates else set()
        if len(type_ids) != 1:
            attributed.append((date, fee, None, None))
            continue

        type_id = next(iter(type_ids))

        is_buy_values = {c[1] for c in candidates if c[0] == type_id}
        if is_buy_values == {1}:
            attributed.append((date, fee, type_id, True))
        elif is_buy_values == {0}:
            attributed.append((date, fee, type_id, False))
        else:
            # The item is known but the side isn't (is_buy_order is NULL
            # on every candidate, or -- shouldn't happen -- candidates
            # disagree). Don't guess which side to charge it against;
            # treat it the same as a fee that couldn't be matched at all.
            attributed.append((date, fee, None, None))
    return attributed


def _get_reconciled_holdings_by_type(character_id=None, usable_at_location_id=None,
                                     restrict_to_usable=False, include_listed=False):
    """
    Shared plumbing behind get_holdings_with_cost_basis() and
    get_prorated_buy_fees() below -- both need the same answer to "how
    much of type_id X do I actually still hold, and what did it cost
    me," so it's computed once here rather than in two places that could
    quietly drift apart. See get_holdings_with_cost_basis()'s own
    docstring for the full reasoning behind the character_assets
    reconciliation and FIFO-shortfall handling -- unchanged, just
    extracted so it has one home.

    character_id, if given, reconciles against only THAT character's own
    character_assets rows instead of every synced character pooled
    together (the maintainer, 2026-09-07: a Production shopping list reported 229,301
    Tritanium "in stock" -- correct as a sum across all 6 synced characters,
    but confusing/wrong for "can I build this on the character I actually
    selected," since only 140 of it was on the specific character checked).
    lots.quantity_remaining itself is NOT scoped by character_id even when
    given -- lots have no character_id column at all (see PACKAGING_PLAN.md:
    the trading ledger only ever syncs the primary character's wallet), so
    "how much of this did I ever buy and not sell" stays whatever it always
    was; only the real-inventory CAP this function reconciles against
    narrows to one character. Defaults to None (every synced character
    pooled together, the original behavior) -- every caller that doesn't
    pass this explicitly (Holdings page, get_prorated_buy_fees) is
    completely unaffected.

    restrict_to_usable (2026-10-13) changes what the physical-inventory CAP
    counts: instead of every unit of this type anywhere, only what an
    industry job could actually consume -- loose in a hangar, not in a
    ship or container, and (when usable_at_location_id is given) at that
    one station. See character_stock_usable_at. Defaults off, so the
    Holdings page and every other existing caller are untouched; the
    shopping list turns it on, because its whole job is "what must I buy
    to run this job HERE", and crediting ore in a hauler's hold at
    another station is what left the maintainer short at the build station.

    Returns (holdings_by_type, has_asset_data) where holdings_by_type is
    {type_id: (name, actual_qty, avg_cost, value)}.

    include_listed (2026-10-21, the maintainer: "Is there a way to make the
    breakeven point more visible for items I produce") counts stock
    sitting in your own SELL ORDERS as still held. It is: an order on the
    market hasn't sold, the ISK is still tied up in it, and it is exactly
    the stock whose breakeven you need when you go to reprice.

    It is OFF by default and must stay off for the material-availability
    callers. An industry job cannot consume something listed on the
    market, so counting it there would put back the "told I own material
    I can't use" bug fixed on 2026-10-13. The Holdings page turns it on;
    price_materials does not.

    Why this matters at all: character_assets does not contain stock that
    is on the market, so without this an item he has listed in full
    reconciles to zero and drops out of Holdings entirely -- breakeven
    included. The items most worth knowing a floor price for were the
    ones guaranteed to be missing.
    """
    conn = get_connection()
    cur = conn.cursor()

    if character_id is not None:
        cur.execute("SELECT COUNT(*) FROM character_assets WHERE character_id = ?", (character_id,))
    else:
        cur.execute("SELECT COUNT(*) FROM character_assets")
    has_asset_data = cur.fetchone()[0] > 0

    cur.execute("""
        SELECT lots.type_id, items.name, lots.quantity_remaining, lots.unit_price,
               lots.transaction_id
        FROM lots
        JOIN items ON lots.type_id = items.type_id
        WHERE lots.quantity_remaining > 0
        ORDER BY lots.type_id, lots.date
    """)
    lot_rows = cur.fetchall()

    # Stock on the market, counted as held only when asked for. A
    # negative transaction_id means the lot came from a delivered
    # manufacturing job rather than a wallet buy -- see
    # manufactured_lots.py -- which is how "did I make this" is answered
    # without a new column anywhere.
    listed_qty_by_type = {}
    if include_listed:
        cur.execute("""
            SELECT type_id, SUM(volume_remain) FROM character_orders
            WHERE is_buy_order = 0 GROUP BY type_id
        """)
        listed_qty_by_type = {row[0]: row[1] or 0 for row in cur.fetchall()}

    actual_qty_by_type = {}
    if has_asset_data:
        if restrict_to_usable:
            actual_qty_by_type, _excluded = character_stock_usable_at(
                cur, usable_at_location_id, character_id=character_id)
        elif character_id is not None:
            cur.execute("""
                SELECT type_id, SUM(quantity)
                FROM character_assets
                WHERE character_id = ?
                GROUP BY type_id
            """, (character_id,))
            actual_qty_by_type = dict(cur.fetchall())
        else:
            cur.execute("""
                SELECT type_id, SUM(quantity)
                FROM character_assets
                GROUP BY type_id
            """)
            actual_qty_by_type = dict(cur.fetchall())

    conn.close()

    lots_by_type = {}
    names_by_type = {}
    for type_id, name, qty_remaining, unit_price, _transaction_id in lot_rows:
        lots_by_type.setdefault(type_id, []).append((qty_remaining, unit_price))
        names_by_type[type_id] = name

    holdings_by_type = {}
    for type_id, lots in lots_by_type.items():
        lots_total = sum(qty for qty, _ in lots)

        if has_asset_data:
            # Never above the lot total (lots are the only source of "how
            # much was ever bought and not yet sold") and never below zero
            # for a type_id that's dropped out of the asset list entirely
            # (fully consumed/gone -- excluded below).
            actual_qty = min(lots_total, actual_qty_by_type.get(type_id, 0)
                             + listed_qty_by_type.get(type_id, 0))
        else:
            actual_qty = lots_total

        if actual_qty <= 0:
            continue

        # Units missing versus the raw lot total were consumed outside the
        # market. Absorb that shortfall from the OLDEST lots first (same
        # FIFO order matching.py already uses for sells), so whatever
        # quantity survives per lot keeps that lot's own unit price.
        shortfall = lots_total - actual_qty
        value = 0.0
        for qty_remaining, unit_price in lots:
            consumed_by_shortfall = min(shortfall, qty_remaining)
            surviving_qty = qty_remaining - consumed_by_shortfall
            shortfall -= consumed_by_shortfall
            value += surviving_qty * unit_price

        avg_cost = value / actual_qty
        holdings_by_type[type_id] = (names_by_type[type_id], actual_qty, avg_cost, value)

    return holdings_by_type, has_asset_data


# Items whose contents are NOT usable stock, keyed by item NAME because
# ESI gives no flag for it (2026-10-03).
#
# "Asset Safety Wrap" is the one that matters: when a structure is
# destroyed or unanchored, everything inside is wrapped and moved to asset
# safety. It still appears in the corp asset list with a real quantity, but
# it cannot be used for anything until it's delivered and paid for. The maintainer's
# own data had 5,880 Proteins and 9 Scourge Heavy Missiles sitting in wraps
# being counted as material on hand.
#
# A name match for the same reason is_abyssal_blueprint is one: there's no
# API field to test. The name is CCP's and stable.
UNUSABLE_CONTAINER_ITEM_NAMES = ("Asset Safety Wrap",)

# The only location_flag an industry job can actually pull materials from.
# A stack sitting in Deliveries (just finished a job, or arrived by
# contract/courier) or in AssetSafety is physically yours and physically
# at the station, and a job still can't touch it until you move it into
# the hangar -- so counting it as material on hand is the same mistake as
# counting a stack in another region.
JOB_USABLE_LOCATION_FLAGS = ("Hangar",)


def resolve_corp_asset_locations(cur, corp_ids):
    """
    {item_id: (root_location_id, in_asset_safety)} for every corporation
    asset row belonging to `corp_ids`.

    WHY THIS EXISTS. A corp's assets are not sitting at a station
    directly -- they're inside an **Office**, which is itself an item.
    ESI reports them with location_type "item" and location_id set to the
    Office's own item_id, so the raw location_id of corp stock is never a
    station and never matches anything the rest of this app compares
    against. On the maintainer's real data every single corp asset row looked like
    `location #1024721255301`, and the Production page rendered corp
    blueprints as "Structure #1055882378119 (no access)" -- a number with
    no meaning, for an Office that actually sits at Aufay V - Moon 1.

    That's also why he couldn't find 1.2M Tritanium the shopping list
    claimed he owned: it was real, but spread across four corp Offices in
    different systems, and nothing in the UI could say so.

    So this walks each row up to a real station/structure id, using a
    parent map built from the corp's OWN asset rows (an Office is itself a
    row in corporation_assets, which is what makes the walk terminate).
    Bounded depth, one query, no per-item round-trips -- same shape as
    _get_holdings_location_breakdown's own resolve_root closure.

    The second element of each tuple flags stock nested anywhere inside an
    Asset Safety Wrap. Callers should treat that as NOT available: see
    UNUSABLE_CONTAINER_ITEM_NAMES above.

    Returns {} for empty corp_ids without querying.
    """
    if not corp_ids:
        return {}
    placeholders = ",".join("?" * len(corp_ids))
    cur.execute(f"""
        SELECT ca.item_id, ca.location_id, ca.location_type, i.name
        FROM corporation_assets ca
        LEFT JOIN items i ON i.type_id = ca.type_id
        WHERE ca.corporation_id IN ({placeholders})
    """, list(corp_ids))
    rows = cur.fetchall()

    parent = {}
    unusable_item_ids = set()
    for item_id, loc_id, loc_type, name in rows:
        parent[item_id] = (loc_id, loc_type)
        if name in UNUSABLE_CONTAINER_ITEM_NAMES:
            unusable_item_ids.add(item_id)

    resolved = {}
    for item_id, loc_id, loc_type, _name in rows:
        in_safety = False
        current_id, current_type, depth = loc_id, loc_type, 0
        while current_type == "item" and depth < 8:
            if current_id in unusable_item_ids:
                in_safety = True
            nxt = parent.get(current_id)
            if nxt is None:
                # Parent isn't in this corp's asset list -- can't resolve
                # any further. Left as the unresolvable id rather than
                # guessed at; callers filtering by station simply won't
                # match it, which is the safe direction.
                break
            current_id, current_type = nxt
            depth += 1
        resolved[item_id] = (current_id, in_safety)
    return resolved


def station_of(location_id):
    """
    The station or structure a blueprint is really at, from the
    location_id it is stored with.

    USE THIS BEFORE COMPARING, NAMING OR PRICING BY A BLUEPRINT'S LOCATION.
    A corp blueprint's is its Office's item_id (see
    resolve_corp_asset_locations). Everything that forgot has been wrong
    without saying so, and it was forgotten again and again:

      * 2026-10-03 and -04, the shopping list and Buildable now;
      * 2026-12-24, the job page and Potential inventions. They took the
        install cost of the system he SELLS in, where the index was 7.76%
        and not 3.49%, so his came out about twice what EVE charged;
      * also 2026-12-24, "build parts that save 10%". It looked for a
        blueprint at the station and never found a corp one, so for those
        it had never once suggested anything.

    An Office that can't be placed keeps its own id, which is no station.
    """
    conn = get_connection()
    cur = conn.cursor()
    owner = cur.execute("SELECT corporation_id FROM corporation_assets WHERE item_id = ?",
                        (location_id,)).fetchone()
    if owner is not None:
        places = db.remembered(("corp asset places", owner[0]),
                               lambda: resolve_corp_asset_locations(cur, [owner[0]]))
        location_id = places[location_id][0]
    conn.close()
    return location_id


def resolve_character_asset_locations(cur, character_id=None):
    """
    {item_id: (root_location_id, is_nested)} for personal character_assets
    -- the counterpart to resolve_corp_asset_locations above, answering
    the two questions an industry job actually cares about: WHERE is this
    stack, and is it loose in a hangar or buried inside something.

    WHY BOTH ANSWERS MATTER. The maintainer, 2026-10-13: "I have been short on some
    items when I go to build." The shopping list credits stock you
    already own against what it tells you to buy, and until now that
    credit was location-blind for personal stock: ore in a hauler's
    cargo at Dodixie counted toward a job in Aufay. On his own data, 111
    material types were being credited somewhere he wasn't building --
    60,771 Tritanium among them, none of it at the station the
    blueprints were sitting in.

    ESI makes this genuinely easy to get wrong, because location_type
    "item" means two different things:

      * location_id is ANOTHER asset's item_id -- the stack is inside a
        ship or a container. A manufacturing job cannot consume it.
        (Flags seen in the wild: Cargo, AutoFit, SpecializedOreHold,
        DroneBay, the fitted slots, and Unlocked for station containers.)
      * location_id is an Upwell STRUCTURE id -- the stack is loose in
        that structure's hangar, exactly as usable as one in an NPC
        station. ESI reports a player structure as location_type "item"
        too, which is the trap: filtering on location_type alone throws
        away everything in a citadel.

    The two are told apart by whether location_id is itself one of this
    character's asset rows, which is the same parent-map walk the corp
    resolver uses. A structure id isn't an asset of yours, so the walk
    stops immediately and is_nested stays False.

    Returns {} when there are no rows, without querying further.
    """
    if character_id is not None:
        cur.execute(
            "SELECT item_id, location_id, location_type, location_flag "
            "FROM character_assets WHERE character_id = ?", (character_id,))
    else:
        cur.execute(
            "SELECT item_id, location_id, location_type, location_flag "
            "FROM character_assets")
    rows = cur.fetchall()
    if not rows:
        return {}

    parent = {item_id: (loc_id, loc_type) for item_id, loc_id, loc_type, _flag in rows}

    resolved = {}
    for item_id, loc_id, loc_type, _flag in rows:
        # Nested means "inside something I own". One hop is enough -- the
        # walk continues only to find the real station for reporting.
        is_nested = loc_id in parent
        current_id, current_type, depth = loc_id, loc_type, 0
        while current_type == "item" and current_id in parent and depth < 8:
            current_id, current_type = parent[current_id]
            depth += 1
        resolved[item_id] = (current_id, is_nested)
    return resolved


def character_stock_usable_at(cur, location_id, character_id=None):
    """
    ({type_id: qty_usable_here}, {type_id: {"elsewhere": {loc: qty}, "nested": qty}})

    "Usable" means what an industry job at `location_id` can actually
    consume: loose in that station's (or structure's) hangar, not sitting
    in a ship, a container or a fitted slot. Everything excluded is
    reported in the second dict rather than dropped, so the page can say
    "you own this, it just isn't here" -- the same treatment corp stock
    already gets, and the thing that makes an excluded credit actionable
    (haul it in) instead of baffling.

    location_id None means no single build station to check against, in
    which case nothing is filtered BY STATION -- but stock nested inside
    a ship or container is still excluded, because no station makes that
    usable by a job.
    """
    locations = resolve_character_asset_locations(cur, character_id)
    if not locations:
        return {}, {}

    if character_id is not None:
        cur.execute(
            "SELECT item_id, type_id, quantity, location_flag FROM character_assets "
            "WHERE character_id = ?", (character_id,))
    else:
        cur.execute("SELECT item_id, type_id, quantity, location_flag FROM character_assets")

    def bucket(type_id):
        return excluded.setdefault(type_id, {"elsewhere": {}, "nested": 0, "not_in_hangar": 0})

    usable, excluded = {}, {}
    for item_id, type_id, quantity, location_flag in cur.fetchall():
        root_location_id, is_nested = locations.get(item_id, (None, False))
        if is_nested:
            bucket(type_id)["nested"] += quantity
            continue
        if location_flag not in JOB_USABLE_LOCATION_FLAGS:
            bucket(type_id)["not_in_hangar"] += quantity
            continue
        if location_id is not None and root_location_id != location_id:
            entry = bucket(type_id)["elsewhere"]
            entry[root_location_id] = entry.get(root_location_id, 0) + quantity
            continue
        usable[type_id] = usable.get(type_id, 0) + quantity
    return usable, excluded


def corp_unusable_container_item_ids(cur, corp_ids):
    """
    item_ids of corp assets that ARE an unusable container (an Asset
    Safety Wrap), as opposed to being inside one.

    resolve_corp_asset_locations above answers "where is this asset, and
    did the walk up pass through a wrap" -- which is the right question
    for a row that IS an asset, because its own location_id is already
    the container holding it. A corp BLUEPRINT is a row in a different
    table whose location_id names its container directly, so asking that
    map about the container returns the CONTAINER'S OWN resolution, and
    the walk starts above the container -- a blueprint sitting directly
    inside a wrap would come back unflagged. This set closes that gap:
    the caller ORs it against the map's answer.

    Returns set() for empty corp_ids without querying.
    """
    if not corp_ids:
        return set()
    placeholders = ",".join("?" * len(corp_ids))
    name_placeholders = ",".join("?" * len(UNUSABLE_CONTAINER_ITEM_NAMES))
    cur.execute(f"""
        SELECT ca.item_id
        FROM corporation_assets ca
        JOIN items i ON i.type_id = ca.type_id
        WHERE ca.corporation_id IN ({placeholders})
          AND i.name IN ({name_placeholders})
    """, (*corp_ids, *UNUSABLE_CONTAINER_ITEM_NAMES))
    return {row[0] for row in cur.fetchall()}


def _corp_ids_in_scope(cur, character_id=None, include_corp=None):
    """
    Which corporations' hangars count as "stock you can reach", for the
    corp-hangar support the maintainer asked for on 2026-10-02.

    Returns [] -- meaning no corp stock at all -- whenever the toggle is
    off (db.is_corp_assets_enabled), and that check happens FIRST so a
    switched-off toggle costs nothing but one app_settings read.

    character_id given: that one character's own corporation, and only
    that one. This is the case that actually needed thinking about. Corp
    membership is per character, so an alt sitting in its own holding corp
    must NOT see the main corp's hangar, and vice versa -- a single global
    "the corp" would credit every character with every corp's stock the
    moment the maintainer parks an alt somewhere separate. A character whose
    corporation_id is still NULL (never refreshed since that column was
    added) contributes nothing, which is the safe reading of "unknown".

    character_id None (the pooled case): every corporation any registered
    character belongs to. Deliberately sourced from characters, NOT from
    whichever corp table the caller happens to be reading -- a first
    draft of this read `SELECT DISTINCT corporation_id FROM
    corporation_assets`, which silently returned nothing for the four
    blueprint queries on a corp that had blueprints synced but no assets
    (the corp assets call can 403 or time out on its own; the two are
    independent). Corp blueprints then vanished from every pooled listing
    while corp materials worked fine, for no visible reason. Asking
    "which corps do my characters belong to" is the question that's
    actually being asked, and it gives one answer both callers share.

    is_active is deliberately not consulted, matching the character side:
    the pooled branch there sums whatever character_assets rows exist,
    inactive characters included. A corp nothing points at any more -- its
    last character removed -- correctly drops out, since no character can
    reach that hangar.

    Takes an open cursor rather than opening its own connection: both
    callers are already inside a connection, and get_connection()'s
    write-lock behavior makes nesting a second one a bad habit to spread
    (see the "database is locked" note in esi_client.store_character_assets).
    """
    # include_corp=False is an explicit, non-negotiable "no corp stock",
    # independent of the user's display toggle. Exactly one caller needs
    # that and the reason matters: manufactured_lots writes a PERMANENT
    # cost-basis transaction for a completed job, and a money figure
    # already written to disk must not depend on a checkbox -- flipping the
    # toggle would otherwise silently rewrite the cost basis of past
    # builds, and therefore the profit on trades that already happened.
    # (_resolve_material_efficiency bypasses the toggle for the same
    # reason.) include_corp=None, the default, means "ask the toggle".
    if include_corp is False:
        return []
    if not is_corp_assets_enabled():
        return []
    if character_id is not None:
        cur.execute("SELECT corporation_id FROM characters WHERE character_id = ?", (character_id,))
        row = cur.fetchone()
        candidates = [row[0]] if row and row[0] else []
    else:
        cur.execute("SELECT DISTINCT corporation_id FROM characters WHERE corporation_id IS NOT NULL")
        candidates = [r[0] for r in cur.fetchall() if r[0]]
    return _drop_unhealthy_corps(cur, candidates)


def _drop_unhealthy_corps(cur, corp_ids):
    """
    Removes corporations whose sync has failed repeatedly, so a dead
    snapshot stops being counted as stock on hand (2026-10-03).

    The hole this closes: corporation_assets/corporation_blueprints are only
    ever replaced by a SUCCESSFUL sync, and ESI gates both endpoints on the
    Director role -- a permanent 403 is an ordinary state, not an exception.
    So if the role were revoked, or the hangar emptied while every sync
    failed, the last-good snapshot would be credited forever. The shopping
    list would keep saying "buy 0 Tritanium" for material that no longer
    exists, which is the one direction that actually costs a trip.

    Gates on CONSECUTIVE FAILURES, not on how old the data is. See
    db.CORP_SYNC_FAILURE_LIMIT for why: the app only syncs while running, so
    age is routinely large and meaningless, while "the last six attempts all
    failed" is only true when something is genuinely wrong.

    A corp carried over from before these columns existed has
    sync_failures NULL, which COALESCEs to 0 -- treated as healthy until it
    actually fails, which is right: nothing is known against it.

    The rows are NOT deleted. One successful sync resets the counter and
    they're live again, which is what should happen when a role comes back
    or an outage ends.
    """
    if not corp_ids:
        return []
    placeholders = ",".join("?" * len(corp_ids))
    cur.execute(f"""
        SELECT corporation_id
        FROM corporations
        WHERE corporation_id IN ({placeholders})
          AND COALESCE(sync_failures, 0) >= ?
    """, (*corp_ids, CORP_SYNC_FAILURE_LIMIT))
    unhealthy = {r[0] for r in cur.fetchall()}
    return [c for c in corp_ids if c not in unhealthy]


def describe_corp_sync_health(character_id=None):
    """
    Per-corporation sync state for the UI: whether a corp's stock is
    currently being counted, how many consecutive failures it's on, and when
    it last synced successfully.

    Exists so an exclusion is explicable. Silently dropping a corp hangar
    would just move the confusion rather than fix it -- the maintainer would go from
    "it says I own material I can't find" to "it stopped counting material I
    definitely have", with nothing on screen either way. The Production page
    renders this when any corp is excluded or failing.

    Ignores the display toggle on purpose: if corp inclusion is switched
    off, there's nothing to explain.
    """
    conn = get_connection()
    cur = conn.cursor()
    if character_id is not None:
        cur.execute("""
            SELECT co.corporation_id, co.name, COALESCE(co.sync_failures, 0),
                   co.assets_fetched_at, co.blueprints_fetched_at
            FROM corporations co
            JOIN characters ch ON ch.corporation_id = co.corporation_id
            WHERE ch.character_id = ?
        """, (character_id,))
    else:
        cur.execute("""
            SELECT co.corporation_id, co.name, COALESCE(co.sync_failures, 0),
                   co.assets_fetched_at, co.blueprints_fetched_at
            FROM corporations co
            WHERE co.corporation_id IN (
                SELECT DISTINCT corporation_id FROM characters WHERE corporation_id IS NOT NULL)
        """)
    rows = cur.fetchall()
    conn.close()

    now = time.time()
    out = []
    for corporation_id, name, failures, assets_at, blueprints_at in rows:
        last_success = max([t for t in (assets_at, blueprints_at) if t] or [0]) or None
        out.append({
            "corporation_id": corporation_id,
            "name": name,
            "failures": failures,
            "counted": failures < CORP_SYNC_FAILURE_LIMIT,
            "last_success_at": last_success,
            "last_success_age_hours": ((now - last_success) / 3600.0) if last_success else None,
            "never_synced": last_success is None,
        })
    return out


def prune_orphaned_corporation_data(corporation_ids_in_use=None):
    """
    Deletes corp asset/blueprint rows for corporations no registered
    character belongs to any more (2026-10-03).

    Unlike the failure gate above, this one really does delete, because the
    condition is unambiguous: with nobody in that corp, nothing can reach
    that hangar and no sync will ever correct the rows. Leaving them meant
    two bad outcomes -- they sat on disk forever, and if a character later
    joined (or rejoined) that corp they came straight back into scope,
    months out of date, before any sync had run.

    Returns the number of rows removed, for logging.
    """
    conn = get_connection()
    try:
        cur = conn.cursor()
        if corporation_ids_in_use is None:
            cur.execute("SELECT DISTINCT corporation_id FROM characters WHERE corporation_id IS NOT NULL")
            corporation_ids_in_use = [r[0] for r in cur.fetchall() if r[0]]

        removed = 0
        if corporation_ids_in_use:
            placeholders = ",".join("?" * len(corporation_ids_in_use))
            for table in ("corporation_assets", "corporation_blueprints"):
                cur.execute(
                    f"DELETE FROM {table} WHERE corporation_id NOT IN ({placeholders})",
                    tuple(corporation_ids_in_use),
                )
                removed += cur.rowcount
        else:
            # No character has a known corp at all -- every corp row is
            # unreachable by definition.
            for table in ("corporation_assets", "corporation_blueprints"):
                cur.execute(f"DELETE FROM {table}")
                removed += cur.rowcount
        conn.commit()
        return removed
    finally:
        conn.close()


def _get_untracked_asset_qty_by_type(character_id=None, location_id=None,
                                     return_breakdown=False, include_corp=None,
                                     restrict_to_usable=False):
    """
    Returns {type_id: untracked_qty} for stock physically sitting in
    character_assets that has NO buy/manufactured lot to explain it --
    real inventory this app has no purchase or build cost for at all:
    NPC mission/combat loot, salvage, exploration/relic-site finds,
    contracts received as items rather than bought, gifts, anything that
    never generated a wallet transaction.

    character_id, if given, scopes this to just that character's own
    character_assets rows -- same reasoning and same default-None-means-
    pooled behavior as _get_reconciled_holdings_by_type's own character_id
    param just above; kept consistent since price_materials always calls
    both together.

    The maintainer, 2026-08-30: "Does the shopping list ever look at inventory
    obtained outside the market? Like NPC drops?" -- it didn't, because
    _get_reconciled_holdings_by_type() above deliberately CAPS what it
    reports as "held" at the lot total (its own docstring: "lots are the
    only source of how much was ever bought and not yet sold"), so any
    real character_assets quantity above that cap -- or an entire
    type_id with zero lots at all, which that function's loop never even
    visits -- is invisible to it. "I would like to include them at
    market rate" -- this is that missing surplus, exposed on its own so
    a caller (industry_calculator.price_materials) can fold it in as
    stock that doesn't need buying, valued at the current market price
    rather than a fabricated cost basis it doesn't actually have.

    untracked_qty = max(0, raw character_assets quantity - lot total),
    per type_id, for every type_id character_assets has ANY quantity of
    -- including ones with zero lots (pure loot). Never negative; a
    type_id fully explained by its lots (or with more lots than physical
    stock, i.e. some already consumed) contributes 0, not a negative
    "debt".

    Returns {} if there's no asset data synced at all -- same
    conservative gate as has_asset_data elsewhere in this file: with no
    real inventory snapshot to reconcile against, assuming any untracked
    stock exists would risk treating a material as free when it isn't
    actually sitting in the hangar.

    CORP HANGARS (the maintainer, 2026-10-02: "I do want the ability to see corp
    hangars... I will mostly pull the items all from the corp hangar").
    Corp-owned stock is folded in here, and this is the right seam for it
    rather than _get_reconciled_holdings_by_type above, for a structural
    reason and not just convenience: this app never syncs the corp wallet,
    so corp stock has no lots and no purchase price on record anywhere. It
    IS "real inventory with no cost basis", which is exactly what this
    function already means. Corp stock therefore shows up as material that
    doesn't need buying, valued at market rate by price_materials, which is
    the honest treatment of a material you have but didn't personally pay
    a recorded price for.

    What this deliberately does NOT do is put corp stock into personal
    Holdings, "capital tied up", or any profit figure. Those are about
    the maintainer's own ISK, and corp ISK isn't his -- crediting the corp hangar to
    his personal balance sheet would inflate every one of those numbers
    with value he doesn't own. The split falls out of putting corp stock
    only here: the cost-basis path never sees it.

    Which corps count, and the toggle that can switch them all off, are
    both _corp_ids_in_scope's job just above. Note the gate widens
    accordingly -- a database with corp assets synced but no character
    assets yet returns corp stock rather than {}, since corp rows are
    themselves a real inventory snapshot.
    """
    conn = get_connection()
    cur = conn.cursor()

    corp_ids = _corp_ids_in_scope(cur, character_id, include_corp=include_corp)

    if character_id is not None:
        cur.execute("SELECT COUNT(*) FROM character_assets WHERE character_id = ?", (character_id,))
    else:
        cur.execute("SELECT COUNT(*) FROM character_assets")
    char_asset_rows = cur.fetchone()[0]

    corp_qty_by_type = {}
    corp_elsewhere_by_type = {}      # {type_id: {root_location_id: qty}}
    corp_asset_safety_by_type = {}   # {type_id: qty} -- wrapped, not usable
    if corp_ids:
        placeholders = ",".join("?" * len(corp_ids))
        # item_id NOT IN character_assets is a STALENESS guard, not a
        # theoretical nicety. item_id is CCP's own globally-unique
        # item-ID space, so a stack moved from a personal hangar into the
        # corp hangar keeps its item_id -- and the two live in separate
        # tables whose syncs succeed and fail independently (the corp one
        # needs Director; see auth.SCOPES). If the corp sync lands and
        # that character's own sync 403s or times out in the same cycle,
        # the identical stack sits in BOTH tables until the next refresh.
        # Summing both would report twice the material actually present,
        # and a shopping list would tell the maintainer he needs to buy nothing when
        # he needs half of it.
        #
        # The personal row deliberately wins the tie. It's the one that
        # may carry a real cost basis, and whatever it displaces here is
        # still counted -- either as surplus below, or by
        # _get_reconciled_holdings_by_type on the cost-basis side if a lot
        # explains it. Erring this way can only ever under-report free
        # stock, which tells you to buy something you already have; the
        # other direction tells you a build is ready when it isn't.
        cur.execute(f"""
            SELECT item_id, type_id, quantity
            FROM corporation_assets
            WHERE corporation_id IN ({placeholders})
              AND item_id NOT IN (SELECT item_id FROM character_assets)
        """, corp_ids)
        corp_rows = cur.fetchall()

        # Resolve each row to the station it's really at, and drop anything
        # in asset safety (2026-10-03). Both matter for the same reason:
        # a quantity here is subtracted from what the shopping list tells
        # The maintainer to go buy, so counting stock that is in another region -- or
        # wrapped and unusable -- is the failure mode that sends him
        # shopping for materials he already "has" and then can't find.
        #
        # The maintainer, 2026-10-03: "It says 1,263,708 already owned of tritanium
        # and I can't find it". It was real, and almost all of it was one
        # 2,343,750 stack in a corp Office at a station where he owns no
        # blueprints at all, while the blueprints he was costing sat in
        # Aufay. location_id is None here (pooled, no build station in
        # mind) so nothing is filtered out, but the breakdown is still
        # returned so callers can SAY where it is.
        location_map = resolve_corp_asset_locations(cur, corp_ids)
        for item_id, type_id, quantity in corp_rows:
            root_location_id, in_asset_safety = location_map.get(item_id, (None, False))
            if in_asset_safety:
                corp_asset_safety_by_type[type_id] = (
                    corp_asset_safety_by_type.get(type_id, 0) + quantity)
                continue
            if location_id is not None and root_location_id != location_id:
                corp_elsewhere_by_type.setdefault(type_id, {})
                key = root_location_id
                corp_elsewhere_by_type[type_id][key] = (
                    corp_elsewhere_by_type[type_id].get(key, 0) + quantity)
                continue
            corp_qty_by_type[type_id] = corp_qty_by_type.get(type_id, 0) + quantity

    if char_asset_rows == 0 and not corp_qty_by_type:
        conn.close()
        # Must still honour return_breakdown on the early exit -- corp stock
        # can have been filtered out entirely (all of it elsewhere, or all in
        # asset safety), and that is exactly the case a caller most needs to
        # be told about.
        if return_breakdown:
            return {}, {
                "corp_elsewhere": corp_elsewhere_by_type,
                "corp_asset_safety": corp_asset_safety_by_type,
                "character_excluded": {},
            }
        return {}

    # PERSONAL stock gets the same two filters corp stock has had since
    # 2026-10-03, and for the identical reason (the maintainer, 2026-10-13: "I have
    # been short on some items when I go to build"). Until now location_id
    # narrowed only the corp branch above, so the fix for his 1.2M
    # Tritanium covered half the problem: his OWN ore, in another station
    # or in a hauler's cargo hold, was still being subtracted from what
    # the shopping list told him to buy. 111 material types on his real
    # data. restrict_to_usable=False keeps every other caller exactly as
    # it was.
    char_excluded = {}
    actual_qty_by_type = {}
    if char_asset_rows:
        if restrict_to_usable:
            actual_qty_by_type, char_excluded = character_stock_usable_at(
                cur, location_id, character_id=character_id)
        elif character_id is not None:
            cur.execute("SELECT type_id, SUM(quantity) FROM character_assets WHERE character_id = ? GROUP BY type_id", (character_id,))
            actual_qty_by_type = dict(cur.fetchall())
        else:
            cur.execute("SELECT type_id, SUM(quantity) FROM character_assets GROUP BY type_id")
            actual_qty_by_type = dict(cur.fetchall())

    cur.execute("SELECT type_id, SUM(quantity_remaining) FROM lots WHERE quantity_remaining > 0 GROUP BY type_id")
    lots_total_by_type = dict(cur.fetchall())
    conn.close()

    untracked = {}
    for type_id, actual_qty in actual_qty_by_type.items():
        surplus = actual_qty - lots_total_by_type.get(type_id, 0)
        if surplus > 0:
            untracked[type_id] = surplus

    # Corp stock is ADDED ON TOP, never netted against lots. A lot records
    # something YOU bought with your own ISK; it can't explain away a
    # stack the corporation owns. Subtracting lots from corp quantity
    # would quietly cancel out corp stock whenever the maintainer happened to have
    # bought the same material personally at some point -- the exact
    # materials he's most likely to hold in both places.
    for type_id, corp_qty in corp_qty_by_type.items():
        if corp_qty > 0:
            untracked[type_id] = untracked.get(type_id, 0) + corp_qty

    if return_breakdown:
        # Callers that want to TELL the user where this stock is (or why
        # some of it wasn't counted) ask for the breakdown. Kept opt-in so
        # the dozen existing callers that just want quantities are
        # untouched.
        return untracked, {
            "corp_elsewhere": corp_elsewhere_by_type,
            "corp_asset_safety": corp_asset_safety_by_type,
            # {type_id: {"elsewhere": {location_id: qty}, "nested": qty,
            #            "not_in_hangar": qty}} -- personal stock that is
            # real and owned but can't go into a job at this station.
            "character_excluded": char_excluded,
        }
    return untracked


def _get_holdings_location_breakdown(holdings_by_type, has_asset_data):
    """
    Builds a short, human-readable "where is this stock right now" summary
    per type_id, from character_assets' own location_id/location_type --
    e.g. "Jita IV - Moon 4 - Caldari Navy Assembly Plant" for a single-
    location item, or "Jita IV - Moon 4 (120), Amarr VIII (30)" when it's
    split across more than one.

    ESI's location_type is one of "station", "solar_system", "item", or
    "other". "station"/"other" resolve directly via
    market_universe.get_station_name -- the same lookup already used for
    order locations elsewhere in this app, and it already handles player
    structures (is_structure) as well as NPC stations. "solar_system"
    means the asset is floating in space at that system_id, not sitting in
    a hangar (rare for tradeable stock, but not impossible -- a jettisoned
    can, a wreck). "item" means location_id is actually some OTHER asset's
    own item_id -- e.g. stock sitting inside a container or a ship's cargo
    hold, which is itself sitting somewhere -- so it's walked up (bounded
    depth, using an in-memory parent map built from this same
    character_assets snapshot, no extra queries per item) until it reaches
    a real place or the walk gives up because whatever it's nested inside
    isn't itself in this character's own asset list (e.g. a corp hangar
    array).

    holdings_by_type's actual_qty per type_id (see
    _get_reconciled_holdings_by_type) can be LESS than the raw
    character_assets total for that type -- that happens when some of it
    was consumed outside the market and the shortfall had to be absorbed
    from the oldest lots (lots carry no location, so there's no way to
    know exactly which physical stack that consumed quantity came from).
    When that happens, every location's raw quantity is scaled down by the
    same ratio (largest-remainder rounding, so the scaled quantities
    always sum to EXACTLY actual_qty) -- a documented, even-handed
    estimate for DISPLAY purposes only. It never touches the cost-basis
    math in get_holdings_with_cost_basis, which stays exact either way.

    Returns {type_id: "location summary string"} for every type_id in
    holdings_by_type that could be resolved. Returns {} outright if
    has_asset_data is False -- callers should show a "not synced"
    placeholder rather than treat a missing entry as "held nowhere".
    """
    if not has_asset_data or not holdings_by_type:
        return {}

    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT item_id, type_id, location_id, location_type, quantity FROM character_assets")
    asset_rows = cur.fetchall()
    conn.close()

    # item_id -> (location_id, location_type) for EVERY asset this
    # character owns, including ships/containers that aren't themselves
    # trading stock -- needed to walk a nested item back up to somewhere
    # resolvable, even though that ship/container's own type_id never
    # appears in holdings_by_type.
    parent_by_item_id = {
        item_id: (location_id, location_type)
        for item_id, _, location_id, location_type, _ in asset_rows
    }

    def resolve_root(location_id, location_type, depth=0):
        # A real nesting chain (item -> container -> ship -> station) is
        # never more than a couple of hops deep in practice -- the depth
        # cap is just a safety net against a cyclic/corrupt snapshot, not
        # a limit this is expected to hit.
        if location_type != "item" or depth >= 5:
            return location_id, location_type
        parent = parent_by_item_id.get(location_id)
        if parent is None:
            return location_id, location_type
        return resolve_root(parent[0], parent[1], depth + 1)

    # Raw (unscaled) quantity per (type_id, resolved root location), plus
    # each root location's own type -- restricted to type_ids that
    # actually appear in Current/Personal Holdings; an asset row for e.g.
    # a fitted module or a ship hull is only ever walked through as a
    # POSSIBLE PARENT above, never aggregated here itself.
    raw_qty_by_type_root = {}
    root_location_type = {}
    for item_id, type_id, location_id, location_type, quantity in asset_rows:
        if type_id not in holdings_by_type:
            continue
        root_id, root_type = resolve_root(location_id, location_type)
        key = (type_id, root_id)
        raw_qty_by_type_root[key] = raw_qty_by_type_root.get(key, 0) + quantity
        root_location_type[root_id] = root_type

    station_like_ids = {loc for loc, t in root_location_type.items() if t in ("station", "other")}
    if station_like_ids:
        market_universe.ensure_station_names_cached(station_like_ids)

    system_like_ids = {loc for loc, t in root_location_type.items() if t == "solar_system"}
    system_names = {}
    if system_like_ids:
        conn = get_connection()
        cur = conn.cursor()
        placeholders = ",".join("?" * len(system_like_ids))
        cur.execute(
            f"SELECT system_id, name FROM systems WHERE system_id IN ({placeholders})",
            tuple(system_like_ids),
        )
        system_names = {row[0]: row[1] for row in cur.fetchall() if row[1]}
        conn.close()

    def location_label(loc_id, loc_type):
        if loc_type in ("station", "other"):
            return market_universe.get_station_name(loc_id)
        if loc_type == "solar_system":
            return system_names.get(loc_id) or f"In space (system #{loc_id})"
        # loc_type == "item" here means resolve_root gave up -- whatever
        # this is nested inside isn't in this character's own asset
        # snapshot, so loc_id is still that parent's item_id, not an
        # actual place.
        return f"Inside another item (#{loc_id})"

    entries_by_type = {}
    for (type_id, root_id), raw_qty in raw_qty_by_type_root.items():
        entries_by_type.setdefault(type_id, []).append((root_id, raw_qty))

    summaries = {}
    MAX_SHOWN = 3
    for type_id, entries in entries_by_type.items():
        actual_qty = holdings_by_type[type_id][1]
        raw_total = sum(qty for _, qty in entries)
        if raw_total <= 0:
            continue

        if raw_total == actual_qty:
            scaled = list(entries)
        else:
            # Largest-remainder rounding: floor each location's exact
            # share, then hand out the few leftover units (from flooring)
            # to the locations with the largest fractional remainder, so
            # the scaled quantities always sum to EXACTLY actual_qty --
            # never more, never less.
            ratio = actual_qty / raw_total
            floors = []
            for loc_id, qty in entries:
                exact = qty * ratio
                floors.append([loc_id, int(exact), exact - int(exact)])
            allocated = sum(f[1] for f in floors)
            remainder = actual_qty - allocated
            floors.sort(key=lambda f: f[2], reverse=True)
            for i in range(remainder):
                floors[i % len(floors)][1] += 1
            scaled = [(loc_id, qty) for loc_id, qty, _ in floors if qty > 0]

        scaled.sort(key=lambda e: e[1], reverse=True)
        shown = scaled[:MAX_SHOWN]

        if len(scaled) == 1:
            summaries[type_id] = location_label(scaled[0][0], root_location_type[scaled[0][0]])
        else:
            parts = [f"{location_label(loc_id, root_location_type[loc_id])} ({qty})" for loc_id, qty in shown]
            remaining_locations = len(scaled) - len(shown)
            if remaining_locations > 0:
                parts.append(f"+{remaining_locations} more")
            summaries[type_id] = ", ".join(parts)

    return summaries


def get_personal_holdings_type_ids():
    """
    Returns the set of type_ids you've manually tagged "Personal / Not for
    sale" (a ship you fly, a fitted-out spare, a stash you keep on hand --
    see personal_holdings.tag_personal_holding). Deliberately manual, not
    auto-detected: ESI's character_assets.location_flag can reliably tell
    you when something is fitted to a ship (a slot/bay/implant flag
    instead of "Hangar"), but a ship or spare module just sitting in a
    hangar for personal use looks identical over the API to sale stock
    sitting in the same hangar -- only you actually know the intent.

    Used by get_holdings_with_cost_basis() to split "Current Holdings"
    into trading inventory vs. personal holdings. Deliberately NOT used by
    _get_reconciled_holdings_by_type() itself or by anything that reads
    it directly for cost-basis purposes (e.g.
    industry_calculator.price_materials) -- a personal-tagged item you're
    still sitting on is still real, spent ISK and still valid material
    cost basis for a manufacturing job; tagging something "not for sale"
    doesn't erase what you paid for it.
    """
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT type_id FROM personal_holdings")
    result = {row[0] for row in cur.fetchall()}
    conn.close()
    return result


def tag_personal_holding(type_id):
    """Marks a type_id "Personal / Not for sale". Idempotent."""
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        "INSERT OR IGNORE INTO personal_holdings (type_id, tagged_at) SELECT type_id, ? FROM items WHERE type_id = ?",
        (time.time(), type_id),
    )
    conn.commit()
    conn.close()


def untag_personal_holding(type_id):
    """Moves a type_id back into trading inventory. No-op if untagged."""
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("DELETE FROM personal_holdings WHERE type_id = ?", (type_id,))
    conn.commit()
    conn.close()


def listing_fee_fraction():
    """
    (fee_fraction, source) -- the share of a sale lost to fees if you
    LIST it, used by every breakeven in the app.

    Breakeven is "what must I sell this above", so the broker half has to
    be the fee of the venue the sell order would actually go to -- the
    default hub. In a player structure Broker Relations doesn't apply and
    the owner's posted rate plus the SCC surcharge is the whole fee
    (2026-10-21), so a configured structure changes this number.

    One function rather than the arithmetic in two places: the Holdings
    table and the breakeven shown against live orders have to agree, or
    the same item reads two different floors on two pages.
    """
    sales_tax_rate, broker_rate, source = listing_fee_components()
    return sales_tax_rate + broker_rate, source


def listing_fee_components():
    """
    The same thing split in two: (sales_tax_rate, broker_rate, source).

    Separated 2026-10-21 because the two halves are paid at different
    MOMENTS, and a floor for stock that's already listed has to know the
    difference: the broker fee came out of your wallet when you posted
    (and again on every reprice), so it is a sunk cost measured from the
    journal, not a fee still waiting ahead of the sale. Only the sales
    tax is still ahead. See get_breakeven_by_type.
    """
    import station_trading
    import app as _app_module
    return get_effective_fee_components(
        station_trading.HUB_STATIONS.get(_app_module.get_default_hub()))


def breakeven_price(avg_cost, sunk_buy_fee, qty, fee_fraction, sunk_sell_fee=0.0):
    """
    The price a unit has to clear to not lose money from here forward.

    Two kinds of fee, handled differently because they happen at
    different times:

    * SUNK (sunk_buy_fee, sunk_sell_fee) -- already out of your wallet.
      Added to what the unit cost. sunk_sell_fee is every broker fee
      charged for posting and then repricing this stock, read from the
      journal, so an order you have modified five times carries five
      charges and the floor has climbed each time.
    * STILL AHEAD (fee_fraction) -- taken out of the sale when it
      happens. Grossed up for, never added on.

    Divides by (1 - fee), it does not multiply by (1 + fee): you keep
    price x (1 - fee), so covering cost C needs C / (1 - fee). The other
    way is the classic off-by-a-bit that leaves every floor slightly too
    low, which is the dangerous direction.
    """
    if not qty or fee_fraction >= 1:
        return None
    sunk_per_unit = (sunk_buy_fee + sunk_sell_fee) / qty
    return (avg_cost + sunk_per_unit) / (1 - fee_fraction)


def get_cost_basis_by_type():
    """
    {type_id: average ISK actually paid per unit still held}.

    The raw cost basis, without the fee gross-up get_breakeven_by_type
    folds in. Standing-order economics needs both and they are different
    questions: breakeven is "what must I sell above to not lose money",
    while this is "how much of my capital is standing in this stock" --
    the denominator of return-per-day (see standing_orders).

    Same reconciled holdings behind both, so the two can't disagree
    about how much is held or what it cost.
    """
    holdings_by_type, _has_asset_data = _get_reconciled_holdings_by_type(
        include_listed=True)
    return {type_id: avg_cost
            for type_id, (_name, _qty, avg_cost, _value) in holdings_by_type.items()
            if avg_cost}


def get_breakeven_by_type(listed_only=False):
    """
    {type_id: breakeven_price} for everything still held, including
    stock sitting in your own sell orders.

    Exists so the orders page can show a floor next to each live price
    without re-deriving it (the maintainer, 2026-10-21 -- hunting for it on
    another page, item by item, was the complaint).

    What is still ahead of the sale depends on whether the stock is
    already listed, because the broker fee is charged when you POST, not
    when you sell (the maintainer, 2026-10-21: "Is there a way for the breakeven
    point to adjust if I modify the order and pay those fees after it
    has already been placed"):

    * listed_only=True -- the My Orders view. This stock is already up,
      so its broker fee is spent; only sales tax is still to come. Every
      broker fee it HAS been charged, listing plus each reprice, is
      added to its cost instead, measured from the journal.
    * listed_only=False -- the Holdings view, where a row can be part
      listed and part sitting in a hangar. The units not yet on the
      market will each still pay a listing fee, so the broker half is
      charged on exactly that fraction: tax + broker x (unlisted / held).
      That lands on tax-only when it is all listed and on the full
      tax + broker when none of it is, with no step in between.

    The fees already paid are the same number either way -- they
    happened.
    """
    holdings_by_type, _has_asset_data = _get_reconciled_holdings_by_type(include_listed=True)
    _sold, buy_fee_for_held = get_prorated_buy_fees(holdings_by_type=holdings_by_type)
    _sold_sell, sell_fee_for_held = get_prorated_sell_fees(holdings_by_type=holdings_by_type)
    sales_tax_rate, broker_rate, _source = listing_fee_components()
    listed_qty_by_type = get_listed_qty_by_type()

    out = {}
    for type_id, (_name, qty, avg_cost, _value) in holdings_by_type.items():
        sunk_sell_fee = sell_fee_for_held.get(type_id, 0.0)
        listed = min(listed_qty_by_type.get(type_id, 0), qty)
        if listed_only:
            fee_fraction = sales_tax_rate
            # The floor of a unit that IS listed. sell_fee_for_held is
            # the bill for the listed units only (see
            # get_prorated_sell_fees), and breakeven_price spreads what
            # it is given over all `qty` held -- right for a Holdings row
            # that averages listed and unlisted together, but here it
            # would let stock in a hangar pay part of a listed unit's
            # fee and set the floor too low.
            if listed:
                sunk_sell_fee *= qty / listed
        else:
            unlisted_fraction = (qty - listed) / qty if qty else 1.0
            fee_fraction = sales_tax_rate + broker_rate * unlisted_fraction
        price = breakeven_price(
            avg_cost, buy_fee_for_held.get(type_id, 0.0), qty, fee_fraction,
            sunk_sell_fee=sunk_sell_fee)
        if price is not None:
            out[type_id] = price
    return out


def get_listed_qty_by_type(issued_since=None):
    """
    How many units of each type are sitting in an open SELL order.
    issued_since keeps only orders posted or repriced on or after it.

    Holdings counts this stock as held (it is his, and it is capital tied
    up), so the Location column has to be able to say where it is --
    otherwise an item listed in its entirety showed "Unknown", which
    reads like missing data rather than "it's on the market".
    """
    conn = get_connection()
    since_sql, since_params = _since_clause("issued", issued_since, first=False)
    rows = conn.execute(f"""
        SELECT type_id, SUM(volume_remain) FROM character_orders
        WHERE is_buy_order = 0 {since_sql} GROUP BY type_id
    """, since_params).fetchall()
    conn.close()
    return {row[0]: row[1] or 0 for row in rows if row[1]}


def get_produced_type_ids():
    """
    type_ids you still hold at least some of that came from a job you
    RAN rather than something you bought.

    manufactured_lots.py records a delivered manufacturing job as a
    synthetic transaction with a NEGATIVE id (transaction_id = -job_id),
    so "did I make this" needs no new column -- the sign is the flag.

    A type can be both: minerals you bought and minerals you refined, a
    module built and another bought cheap. Any manufactured lot still
    holding stock counts it as produced, because the question being
    answered is "is this something I make", not "is every unit homemade".
    """
    conn = get_connection()
    rows = conn.execute("""
        SELECT DISTINCT type_id FROM lots
        WHERE quantity_remaining > 0 AND transaction_id < 0
    """).fetchall()
    conn.close()
    return {row[0] for row in rows}


def get_prorated_buy_fees(buy_fees_by_type_id=None, holdings_by_type=None):
    """
    Splits each type_id's sunk buy-side broker fee (from
    get_broker_fees_by_type_id()'s buy_fees_by_type_id) between the units
    already sold via flips and the units still in inventory.

    Why prorate instead of an all-or-nothing split: a buy order's broker
    fee is a ONE-TIME cost for the whole order, not a per-unit cost paid
    again for each unit. Buy 100 units in one order (one 1,000 ISK fee),
    sell 60, still hold 40: the true fee-load is 10 ISK/unit, spread
    evenly, so 600 ISK belongs against the realized 60 and 400 ISK
    belongs against the still-held 40.

    "Spread evenly" means over every unit BOUGHT (2026-12-22), not over
    sold + held. Those differ whenever some of a purchase was used up
    outside the market -- built with, fitted, plugged in, lost -- and
    dividing by sold + held made whatever was left carry the fee for the
    units that were gone: buy a stockpile of a mineral, build with all but
    two units, sell those two, and the two were charged the whole
    stockpile's fee. The used-up units' share is in neither returned dict; it
    still counts in get_total_broker_fees()'s account-wide total and
    shows on the Overview's "other broker fees" line.

    qty_held comes from the same character_assets-reconciled figure
    get_holdings_with_cost_basis() shows (passed in as holdings_by_type
    when the caller already has it, to avoid computing it twice on the
    same page load).

    Returns (buy_fee_for_sold_by_type_id, buy_fee_for_held_by_type_id),
    each {type_id: isk}, together never more than buy_fees_by_type_id.
    """
    if buy_fees_by_type_id is None:
        _, _, buy_fees_by_type_id, _ = get_broker_fees_by_type_id()

    # include_listed=False: unchanged from before the sell side existed.
    held = _held_qty_by_type(holdings_by_type, include_listed=False)
    matched, _unmatched = _sold_units_by_type()
    conn = get_connection()
    # Negative transaction_ids are delivered manufacturing jobs, not
    # purchases (see manufactured_lots.py) -- no buy order, no fee.
    bought = dict(conn.execute("""
        SELECT type_id, SUM(quantity) FROM transactions
        WHERE is_buy = 1 AND transaction_id > 0 GROUP BY type_id
    """).fetchall())
    conn.close()

    # max(): a purchase older than ESI's wallet history leaves stock
    # behind with no transaction to count, and the shares must never add
    # up to more than the fee.
    covered = {type_id: max(bought.get(type_id, 0),
                            matched.get(type_id, 0) + held.get(type_id, 0))
               for type_id in buy_fees_by_type_id}
    return _share_fees(buy_fees_by_type_id, covered, matched, held)


def _held_qty_by_type(holdings_by_type, include_listed):
    """{type_id: units held}, from holdings the caller already has or
    looked up here."""
    if holdings_by_type is None:
        holdings_by_type, _ = _get_reconciled_holdings_by_type(
            include_listed=include_listed)
    return {type_id: row[1] for type_id, row in holdings_by_type.items()}


def _sold_units_by_type(since=None):
    """
    (matched, unmatched) units sold per type_id: matched to a purchase
    (flips), and sold with no purchase on record (unmatched_sales).

    Two dicts because every caller needs both, for different things: only
    MATCHED units have a row in Profit by Item, but BOTH kinds went
    through a sell order and share its broker fee.
    """
    conn = get_connection()
    since_sql, since_params = _since_clause("closed_date", since)
    matched = dict(conn.execute(
        f"SELECT type_id, SUM(quantity) FROM flips {since_sql} GROUP BY type_id",
        since_params).fetchall())
    since_sql, since_params = _since_clause("date", since)
    unmatched = dict(conn.execute(
        f"SELECT type_id, SUM(quantity) FROM unmatched_sales {since_sql} GROUP BY type_id",
        since_params).fetchall())
    conn.close()
    return matched, unmatched


def _share_fees(fees_by_type_id, covered, sold, held):
    """
    Give `sold` and `held` units their per-unit share of each fee, where
    `covered` is every unit the fee was paid for. The one place fee
    division happens, for both sides and every time range.

    Units in `covered` that are in neither group keep their share, so it
    comes back in neither dict. That is the point: before 2026-12-22 the
    divisor was sold + held, and any unit missing from both silently
    pushed its fee onto the ones that were there.
    """
    fee_for_sold = {}
    fee_for_held = {}
    for type_id, fee in fees_by_type_id.items():
        units = covered.get(type_id, 0)
        if units <= 0:
            continue
        if sold.get(type_id):
            fee_for_sold[type_id] = fee * sold[type_id] / units
        if held.get(type_id):
            fee_for_held[type_id] = fee * held[type_id] / units
    return fee_for_sold, fee_for_held


def get_prorated_sell_fees(sell_fees_by_type_id=None, holdings_by_type=None,
                           since=None):
    """
    The SELL side of the same split (the maintainer, 2026-10-21: "Is there a way
    for the breakeven point to adjust if I modify the order and pay those
    fees after it has already been placed. This is something that is done
    quite frequently").

    Every reprice charges another broker fee -- CCP's formula is
    max(0, BR x (P2 - P1)) + (1 - RD) x BR x P2 on the order's total
    value, minimum 100 ISK -- and those land in the journal like any
    other brokers_fee, already attributed per item and per side by
    get_broker_fees_by_type_id(). So the fees are MEASURED, not modelled:
    however many times an order has been modified, what it actually cost
    is what shows up here.

    WHICH UNITS SHARE IT (2026-12-22). Every unit that was put on the
    market: sold with a known purchase, sold WITHOUT one (loot, mined,
    built, moved in), and still sitting in an open sell order.

    The maintainer reported an item showing a large loss "and that isn't true". He
    had bought about a hundred of it and sold them at a profit; he had
    also looted and sold fifty times as many. The fees for listing ALL of
    them were charged to the hundred that had a purchase on record,
    because the old divisor was flips + holdings and looted sales are in
    neither. The real share was a fiftieth of what the page said.

    Stock in a hangar is NOT in the divisor. It was before, which was
    wrong the other way: it paid no listing fee, so counting it moved
    fees off real sales and onto the breakeven of units that will pay
    their own fee later. Checked against the fee and volume of each
    individual order in order_change_log, summed over every item on a
    real account: the old split was off by seven times as much as this.

    since: the same split for one time range, where the fees passed in
    must be that range's. Units sold inside it, plus units in open orders
    that were posted or repriced inside it -- `issued` is reset by a
    reprice, so that is exactly the set of open orders with a fee in the
    range. Before this, a range charged the whole fee to whatever had
    sold: list 1,300, sell 3, and those 3 paid for all 1,300.

    Returns (sell_fee_for_sold_by_type_id, sell_fee_for_held_by_type_id).
    The second covers held units that are LISTED, so it is the bill for
    those units, not an average over everything held.
    """
    if sell_fees_by_type_id is None:
        _, _, _, sell_fees_by_type_id = get_broker_fees_by_type_id(since=since)
    covered, matched, listed_and_held = _sell_fee_units(
        sell_fees_by_type_id, holdings_by_type, since)
    return _share_fees(sell_fees_by_type_id, covered, matched, listed_and_held)


def get_untracked_sell_fee_shares(since=None):
    """
    {type_id: fraction of its sell fees paid for stock with no purchase
    on record} -- loot, mined or built stock, sold or still listed.

    It is what is LEFT of each fee after the sold and held units above
    have taken their share, not a second way of counting the same units.
    """
    _, _, _, sell_fees = get_broker_fees_by_type_id(since=since)
    covered, matched, listed_and_held = _sell_fee_units(sell_fees, None, since)
    return {type_id: 1 - (matched.get(type_id, 0) + listed_and_held[type_id]) / units
            for type_id, units in covered.items()
            if units > matched.get(type_id, 0) + listed_and_held[type_id]}


def get_untracked_sell_fees(since=None):
    """
    Broker fees paid to sell stock with no purchase on record.

    Left out of the Overview's "Net after fees" (the maintainer, 2026-12-22). The
    revenue from those sales is not in that figure, because the profit on
    them is unknown; taking the fee off anyway made the net read low by a
    cost whose income was nowhere on the card.

    Only fees matched to an order can be recognised, so any for loot
    among the unattributed ones are still subtracted.
    """
    _, _, _, sell_fees = get_broker_fees_by_type_id(since=since)
    return sum(sell_fees[type_id] * share
               for type_id, share in get_untracked_sell_fee_shares(since).items())


def _sell_fee_units(type_ids, holdings_by_type, since):
    """
    (covered, matched, listed_and_held) units per type_id, as
    get_prorated_sell_fees describes them.
    """
    matched, unmatched = _sold_units_by_type(since)
    listed = get_listed_qty_by_type(issued_since=since)
    held = _held_qty_by_type(holdings_by_type, include_listed=True)

    covered = {}
    listed_and_held = {}
    for type_id in type_ids:
        sold_units = matched.get(type_id, 0) + unmatched.get(type_id, 0)
        listed_units = listed.get(type_id, 0)
        held_units = held.get(type_id, 0)
        if sold_units + listed_units:
            covered[type_id] = sold_units + listed_units
            # Listed loot has no lot, so it isn't "held" here; its share
            # stays out of both dicts, the same as loot already sold.
            listed_and_held[type_id] = min(listed_units, held_units)
        else:
            # Posted, then cancelled with nothing sold: the fee is spent
            # and the stock it was spent on is back in the hangar.
            covered[type_id] = held_units
            listed_and_held[type_id] = held_units
    return covered, matched, listed_and_held


def get_net_profit_by_type_id(since=None):
    """
    {type_id: net_profit} -- realized profit per item, for ranking "what
    actually earns me money".

    The maintainer, 2026-10-25: the Build Plan's running-low panel should only
    consider his top ISK makers. That needs profit keyed by type_id, and
    get_profit_by_item returns rows keyed by display NAME for the table
    it feeds -- EVE reuses names across type_ids, so collapsing on name
    would merge two different items' earnings and rank a phantom.

    Summed from `flips`, which is the same closed buy/sell matching the
    profit table is built on, windowed on closed_date: a flip counts in
    the window it was REALIZED in, whatever the buy's date.

    This deliberately uses flips.net_profit as stored, without the later
    per-item broker-fee attribution get_profit_by_item layers on. That
    attribution shifts totals by a few percent; it cannot plausibly
    reorder a top-15 list, and depending on it would tie this ranking to
    the fee-matching machinery for no gain. A caller wanting the exact
    figure for DISPLAY should use get_profit_by_item.
    """
    conn = get_connection()
    cur = conn.cursor()
    where, params = _since_clause("closed_date", since)
    cur.execute(f"""
        SELECT type_id, SUM(net_profit) FROM flips
        {where}
        GROUP BY type_id
    """, params)
    rows = cur.fetchall()
    conn.close()
    return {type_id: (net or 0.0) for type_id, net in rows}


def get_profit_by_item(since=None):
    """
    (name, qty, gross, tax, broker_fee, net) per item, highest net first.

    A thin view over _profit_rows_with_type, which does the work. Split
    in two on 2026-10-30 because the realized return-per-day figure
    (standing_orders.realized_return_by_type) needs the same
    broker-fee-attributed net keyed by type_id -- and the one thing it
    must not do is compute its own, since the fee attribution below is
    the most carefully reasoned arithmetic in this file.
    """
    return [(name, qty, gross, tax, broker_fee, net)
            for name, _type_id, qty, gross, tax, broker_fee, net
            in _profit_rows_with_type(since)]


def get_net_profit_by_type(since=None):
    """{type_id: net profit after ALL attributed fees}, same window
    rules as get_profit_by_item."""
    return {type_id: net for _name, type_id, _qty, _gross, _tax, _fee, net
            in _profit_rows_with_type(since)}


def _profit_rows_with_type(since=None):
    """
    `since` restricts to flips CLOSED on or after that cutoff (see
    REPORT_RANGES) -- closed_date is the sell side, so a windowed row means
    "profit realized in this window", which is what the Overview cards
    above the table claim. A flip closed inside the window may well consume
    a buy from months earlier; that's correct, since the profit was realized
    when it sold.
    """
    conn = get_connection()
    cur = conn.cursor()
    # GROUP BY type_id, not items.name -- EVE genuinely reuses display names
    # across different type_ids (SKIN variants per hull, deprecated
    # duplicates, cosmetic "- Limited" paint jobs all sharing one name
    # across a dozen-plus type_ids). Grouping by name would silently merge
    # two unrelated items' quantities/profit into a single row if you ever
    # traded two of them. items.name is still safe to SELECT ungrouped
    # here since it's functionally dependent on type_id (exactly one name
    # per type_id via the join).
    since_sql, since_params = _since_clause("flips.closed_date", since)
    cur.execute(f"""
        SELECT items.name,
               flips.type_id,
               SUM(flips.quantity) AS total_quantity,
               SUM(flips.gross_profit) AS total_gross,
               SUM(flips.fees_total) AS total_tax,
               SUM(flips.net_profit) AS total_net
        FROM flips
        JOIN items ON flips.type_id = items.type_id
        {since_sql}
        GROUP BY flips.type_id
        ORDER BY total_net DESC
    """, since_params)
    rows = cur.fetchall()
    conn.close()

    # Layer in per-item broker fees on top of the flips-table numbers
    # above (which only ever covered sales tax -- see
    # get_broker_fees_by_type_id's docstring for why broker fees needed a
    # completely different attribution path). Returned rows keep the same
    # (name, qty, gross, tax, net) shape callers already expect, with
    # broker_fee inserted before net and net now reduced by it, so "net
    # profit" means ALL fees accounted for, not just sales tax.
    #
    # The buy-side portion of that fee is PRORATED by quantity (see
    # get_prorated_buy_fees docstring) rather than charged here in full --
    # a buy order's fee is a one-time cost for the whole order, and only
    # the fraction of it corresponding to units that actually sold
    # belongs against realized profit; the rest belongs to whatever's
    # still held, and shows up in get_holdings_with_cost_basis() instead.
    # The sell-side portion is split the same way, over every unit that was
    # put on the market (see get_prorated_sell_fees).
    # Same window as the flips above, so the Broker Fees column and the
    # cards can't disagree about which period they describe.
    _, _, buy_fees_by_type_id, sell_fees_by_type_id = get_broker_fees_by_type_id(since=since)

    # BUY-SIDE FEES ARE ONLY ATTRIBUTED ON THE ALL-TIME VIEW (2026-10-04).
    #
    # get_prorated_buy_fees splits a buy fee between "the stock that has
    # since sold" and "the stock still held", using a sold fraction taken
    # from ALL-TIME flips and CURRENT holdings. That ratio is a statement
    # about right now; it has no windowed counterpart, because the
    # purchase a fee paid for may have sold across many windows or not at
    # all. Multiplying a windowed fee by an all-time ratio pairs a
    # numerator and a denominator that describe different populations, and
    # the result is not a number about anything.
    #
    # Measured on a worked case: a 500-unit buy order charged 1,000 ISK of
    # broker fee two hours ago, of which 10 units had sold. The 24h view
    # charged the whole 1,000 ISK against those 10 units and reported a
    # trade that really cleared +45.00 ISK as **-955.00**. The distortion
    # runs both ways -- an item nearly sold out all-time dumps almost the
    # entire window's buy fee onto whatever trickle sold inside it, while a
    # large stockpile charges almost none of it.
    #
    # So on a windowed view each item carries only its SELL-side fees. The
    # buy-side portion still counts in the whole-account `broker_fees` card
    # and lands in the page's existing line for fees the per-item rows
    # can't claim -- so the page still foots exactly, and nothing is hidden.
    #
    # The sell side CAN be split in a window, and since 2026-12-22 it is:
    # units sold inside the window and orders posted inside it are both
    # dated, so the fees and the units describe the same population. Until
    # then this branch charged the whole window's fee to the units that
    # happened to have sold, which turned profitable sales negative.
    buy_fee_for_sold = {}
    if since is None:
        buy_fee_for_sold, _ = get_prorated_buy_fees(buy_fees_by_type_id)
    sell_fee_for_sold, _ = get_prorated_sell_fees(sell_fees_by_type_id, since=since)

    result = []
    for name, type_id, qty, gross, tax, net in rows:
        sell_fee = sell_fee_for_sold.get(type_id, 0.0)
        broker_fee = sell_fee + buy_fee_for_sold.get(type_id, 0.0)
        result.append((name, type_id, qty, gross, tax, broker_fee, net - broker_fee))
    # Highest net first, by the net that is SHOWN. The query sorts before
    # broker fees are taken off, so an item with heavy fees sat above ones
    # that had earned more (found 2026-12-22).
    result.sort(key=lambda row: -row[6])
    return result


def get_found_sales(since=None):
    """
    What he sold that was never bought and never built, as far as anybody
    knows: loot, event items, what he mined, was given or got by contract.
    See Schema.sql's unmatched_sales: with no cost on record the profit on
    them is unknown, not zero and not all of it, so none of this is in the
    profit figures. In December 2026 it was more than all the rest, and the
    Overview only had it as a list of gross sales for all time.

    {"rows": [(name, type_id, units, sold_for, fees, kept)], "sold_for",
    "fees", "kept"}, the one that brought in the most first. Exact in total:
    the fees are the sales tax and broker fees that are not on a sale with a
    cost, so the two halves of the Overview come to everything he paid. An
    item's share of the tax is by value.
    """
    conn = get_connection()
    since_sql, since_params = _since_clause("date", since)
    sales = conn.execute(f"""
        SELECT items.name, type_id, SUM(quantity), SUM(quantity * unit_price)
        FROM unmatched_sales JOIN items USING (type_id) {since_sql}
        GROUP BY type_id""", since_params).fetchall()
    since_sql, since_params = _since_clause("closed_date", since)
    tax_elsewhere = conn.execute(f"SELECT SUM(fees_total) FROM flips {since_sql}", since_params).fetchone()[0] or 0.0
    conn.close()
    sold_for = sum(row[3] for row in sales)
    tax = max(0.0, get_total_sales_tax(since) - tax_elsewhere) / sold_for if sold_for else 0.0
    _, _, _, sell_fees = get_broker_fees_by_type_id(since=since)
    broker = {type_id: sell_fees[type_id] * share for type_id, share in get_untracked_sell_fee_shares(since).items()}
    rows = []
    for name, type_id, units, value in sales:
        fees = value * tax + broker.pop(type_id, 0.0)
        rows.append((name, type_id, units, value, fees, value - fees))
    rows.sort(key=lambda row: -row[3])
    # Listed, and none of it sold yet.
    fees = sum(row[4] for row in rows) + sum(broker.values())
    return {"rows": rows, "sold_for": sold_for, "fees": fees, "kept": sold_for - fees}


def get_total_broker_fees(since=None):
    """
    Whole-account broker fees. `since` restricts to fees charged on or after
    that ISO-8601 UTC cutoff -- see REPORT_RANGES.

    Note what a windowed figure means: a broker fee is charged when an order
    is CREATED or repriced, not when it fills. So a short window's fees
    include fees on orders whose sales haven't closed yet, and exclude fees
    on orders that filled inside the window but were placed before it. Over
    all time those even out; over a day they don't. That's inherent to how
    EVE charges the fee, not an artefact of the filter -- but it's why the
    effective-fee-rate card is noisier on short ranges, and the page says so.

    This is EVERY broker fee, including the ones charged for creating BUY
    orders -- EVE charges the fee on any order that isn't an immediate
    fill, whichever side it's on. That makes it the right number for "what
    did the market cost me", which is what the card above uses it for, and
    the WRONG number to divide by sell value and call a sell-side rate.
    See arbitrage_calculator.get_effective_fee_components for why the
    forward-looking fee model deliberately doesn't do that.
    """
    conn = get_connection()
    cur = conn.cursor()
    since_sql, since_params = _since_clause("date", since, first=False)
    cur.execute(f"""
        SELECT SUM(ABS(amount))
        FROM journal_entries
        WHERE {BROKER_FEES_SQL} {since_sql}
    """, since_params)
    row = cur.fetchone()
    conn.close()
    return row[0] or 0.0


def get_total_sales_tax(since=None):
    """
    Whole-account sales tax. Unlike broker fees this is unambiguously
    sell-side -- EVE charges it to the seller when an order fills -- so
    sell value is genuinely its denominator.

    Added 2026-10-21 (the maintainer: "Can you double check and make sure fees are
    being calculated correctly"). The Overview's fee card counted broker
    fees alone and called the result "Effective fee rate", which left out
    sales tax entirely -- the larger of the two for most traders, and
    roughly 60% of the real market-fee burden on a character with trained
    Broker Relations.
    """
    conn = get_connection()
    cur = conn.cursor()
    since_sql, since_params = _since_clause("date", since, first=False)
    cur.execute(f"""
        SELECT SUM(ABS(amount))
        FROM journal_entries
        WHERE ref_type = 'transaction_tax' {since_sql}
    """, since_params)
    row = cur.fetchone()
    conn.close()
    return row[0] or 0.0


def effective_market_fee_rate(since=None):
    """
    Every market fee paid, as a percentage of sell revenue, for the
    Overview's fee card.

    Lives here rather than inline in the route so the card, the sparkline
    behind it and the tests all read one definition. It was inline, and
    counted broker fees alone while being labelled "Effective fee rate" --
    sales tax is the larger half for most traders, so the headline read
    roughly 40% of what the market actually costs (the maintainer, 2026-10-21).

    Note what the numerator is: every broker fee, including those charged
    for placing BUY orders. That makes this "what the market cost me per
    ISK of sales" rather than the rate on any one sale -- which is the
    honest reading of a number built from fees actually paid, and why the
    card says so.
    """
    sell_value = get_total_sell_value(since=since)
    if not sell_value:
        return 0.0
    return (get_total_broker_fees(since=since)
            + get_total_sales_tax(since=since)) / sell_value * 100


def get_total_sell_value(since=None):
    """
    Total market sell revenue -- the denominator for the effective fee rate.
    `since` restricts to sales on or after that cutoff (see REPORT_RANGES).
    """
    conn = get_connection()
    cur = conn.cursor()
    since_sql, since_params = _since_clause("date", since, first=False)
    cur.execute(f"""
        SELECT SUM(quantity * unit_price)
        FROM transactions
        WHERE is_buy = 0 {since_sql}
    """, since_params)
    row = cur.fetchone()
    conn.close()
    return row[0] or 0.0


def get_profit_timeseries(since=None, buckets=12):
    """
    The Overview's figures bucketed across the selected range, for the
    sparkline on each card. Returns a list of `buckets` dicts, oldest
    first: {start, end, gross, broker_fees, untracked_fees, net, found,
    fee_rate, sell_value}. net is gross - (broker_fees - untracked_fees), the
    same sum as the card (see get_untracked_sell_fees), and found what is kept
    of the sales with no cost on record, the same as get_found_sales.

    Twelve buckets regardless of range length, because that's the stat-tile
    sparkline contract -- the bucket WIDTH changes with the range (two hours
    each on 24h, a month each on a year) but the shape stays comparable
    between ranges, and a fixed count keeps the SVG geometry trivial.

    One pass per source table, bucketed in Python rather than in SQL. The
    three tables carry different date semantics and there is no join between
    them, so SQL grouping would mean three separate GROUP BY queries with
    hand-rolled bucket arithmetic in each; at this data's size (a few
    thousand rows per table) reading the columns and bucketing once is
    simpler and measurably fast. Only the columns needed are selected.

    On "all time" the range starts at the earliest dated row across the
    three tables, so the sparkline spans real data instead of padding the
    left edge with empty buckets.

    fee_rate per bucket is that bucket's own broker fees over that bucket's
    own sell value, NOT a running figure -- so the sparkline shows how the
    rate moved, which is the question a trend line answers. Buckets with no
    sales have fee_rate None (not 0), since "no sales" and "sold with no
    fees" are different facts and a 0 would draw a misleading dip.
    """
    conn = get_connection()
    cur = conn.cursor()

    start_iso = since
    if not start_iso:
        earliest = []
        for sql in (
            "SELECT MIN(closed_date) FROM flips",
            f"SELECT MIN(date) FROM journal_entries WHERE {BROKER_FEES_SQL}",
            "SELECT MIN(date) FROM transactions WHERE is_buy = 0",
        ):
            value = cur.execute(sql).fetchone()[0]
            if value:
                earliest.append(value)
        if not earliest:
            conn.close()
            return []
        start_iso = min(earliest)

    def parse(iso):
        """
        Every one of these columns is "YYYY-MM-DDTHH:MM:SSZ" from ESI --
        stored verbatim, never reformatted by this app. strptime rather
        than fromisoformat because Python 3.10 and earlier can't parse the
        trailing Z and this app still supports them.

        Returns None rather than raising on an unexpected shape. That
        matters for exactly one caller below: `start`, derived from a
        MIN() over stored data. A hard parse there took the whole Overview
        page to a 500 (and leaked the connection, since the close isn't in
        a finally) if ESI ever emitted fractional seconds or a +00:00
        offset. Degrading to "no sparklines" beats losing the page.
        """
        try:
            return datetime.strptime(iso, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            return None

    start = parse(start_iso)
    if start is None:
        conn.close()
        return []
    end = datetime.now(timezone.utc)
    if end <= start:
        conn.close()
        return []
    width = (end - start) / buckets

    series = []
    for i in range(buckets):
        b_start = start + width * i
        b_end = start + width * (i + 1)
        series.append({
            "start": b_start, "end": b_end,
            "gross": 0.0, "broker_fees": 0.0, "untracked_fees": 0.0, "sales_tax": 0.0, "net": 0.0, "found": 0.0,
            "sell_value": 0.0, "fee_rate": None,
        })

    # Bucket boundaries as STRINGS, compared lexicographically, so the hot
    # loop never parses a date (2026-10-04). These columns are fixed-width
    # "YYYY-MM-DDTHH:MM:SSZ", which sorts chronologically as text -- the
    # same property the `since` filters already rely on.
    #
    # Profiling the previous version showed 90% of this function's ~37ms
    # inside datetime.strptime, ~55,000 calls per Overview load on real
    # data. The SQL was never the cost (fetching all 1,828 flip rows takes
    # 1.7ms); the parsing was.
    #
    # bisect_right over the boundaries gives the same bucket the division
    # did, minus the parse. A row dated at or before the first boundary
    # lands in bucket 0; one at or past the end is clamped into the last,
    # which is what a sync landing mid-request produces.
    boundaries = [
        (start + width * (i + 1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for i in range(buckets - 1)
    ]

    def bucket_index(iso):
        return bisect.bisect_right(boundaries, iso)

    since_sql, since_params = _since_clause("closed_date", since)
    for closed_date, gross_profit, fees_total in cur.execute(
            f"SELECT closed_date, gross_profit, fees_total FROM flips {since_sql}", since_params):
        i = bucket_index(closed_date)
        if i is not None:
            series[i]["gross"] += (gross_profit or 0.0) - (fees_total or 0.0)
            series[i]["found"] += fees_total or 0.0     # tax that is not on the found ones

    untracked_shares = get_untracked_sell_fee_shares(since)
    for date, fee, type_id, is_buy in _attributed_broker_fees(since):
        i = bucket_index(date)
        series[i]["broker_fees"] += fee
        if type_id is not None and not is_buy:
            series[i]["untracked_fees"] += fee * untracked_shares.get(type_id, 0.0)

    since_sql, since_params = _since_clause("date", since, first=False)

    # Sales tax, so the sparkline measures the same thing as the card
    # above it. Kept in its own bucket key rather than folded into
    # broker_fees: "net" below subtracts broker fees only, because the
    # gross it starts from has already had tax taken out.
    for date, amount in cur.execute(
            f"SELECT date, ABS(amount) FROM journal_entries "
            f"WHERE ref_type = 'transaction_tax' {since_sql}", since_params):
        i = bucket_index(date)
        if i is not None:
            series[i]["sales_tax"] += amount or 0.0

    for date, value in cur.execute(
            f"SELECT date, quantity * unit_price FROM unmatched_sales WHERE 1 {since_sql}", since_params):
        series[bucket_index(date)]["found"] += value or 0.0

    for date, value in cur.execute(
            f"SELECT date, quantity * unit_price FROM transactions "
            f"WHERE is_buy = 0 {since_sql}", since_params):
        i = bucket_index(date)
        if i is not None:
            series[i]["sell_value"] += value or 0.0
    conn.close()

    for b in series:
        b["net"] = b["gross"] - (b["broker_fees"] - b["untracked_fees"])
        b["found"] -= b["sales_tax"] + b["untracked_fees"]
        if b["sell_value"]:
            b["fee_rate"] = (b["broker_fees"] + b["sales_tax"]) / b["sell_value"] * 100
    return series


def get_unsold_inventory():
    conn = get_connection()
    cur = conn.cursor()
    # Same reasoning as get_profit_by_item() above -- group by type_id, not
    # items.name, since EVE can assign the same display name to multiple
    # distinct type_ids.
    cur.execute("""
        SELECT items.name, SUM(lots.quantity_remaining) AS qty_remaining
        FROM lots
        JOIN items ON lots.type_id = items.type_id
        WHERE lots.quantity_remaining > 0
        GROUP BY lots.type_id
        ORDER BY qty_remaining DESC
    """)
    rows = cur.fetchall()
    conn.close()
    return rows


def get_holdings_with_cost_basis():
    """
    Same underlying data as get_unsold_inventory(), but grouped WITH a
    cost-basis value per item (qty * the price you actually paid, from the
    still-open lots) instead of just a bare quantity. This is what turns
    "Unsold Inventory" from a list nobody reads into an actual answer to
    "how much of my capital is currently tied up in stock I haven't sold
    yet" -- the single most useful thing that table can tell you without
    a live ESI price lookup on every page load.

    lots.quantity_remaining ("bought minus sold on the market") is only
    ever an upper bound on what's really still held -- it has zero
    visibility into anything that removes an item from inventory WITHOUT a
    market sell transaction: using it in an industry job, fitting it to a
    ship, injecting a skillbook, moving it into a contract, or losing it.
    Every one of those leaves the lot "open" forever even though the item
    is long gone, which is why raw lot totals can run far ahead of what's
    actually in the hangar.

    character_assets (populated by /refresh from the character's real ESI
    asset list, GET .../characters/{id}/assets/) is ground truth for how
    many of a given type_id are actually still owned right now -- but it
    carries no cost-basis info of its own (ESI doesn't expose what you
    paid for an asset). So: character_assets supplies the TRUE quantity,
    and the lots table supplies the cost basis for whichever units are
    still counted as held, consumed oldest-lot-first for the same reason
    matching.run_matching() already consumes lots oldest-first for market
    sells -- treating non-market consumption as following the same FIFO
    convention rather than picking an arbitrary lot to blame is the only
    defensible default without per-consumption timestamps to match against.

    If character_assets is empty (not synced yet -- e.g. an existing
    token predates the esi-assets.read_assets.v1 scope, so /refresh has
    been skipping the assets fetch), this falls back to the old
    transactions-only totals unchanged, so nothing regresses for a user
    who hasn't re-logged-in and re-synced yet.

    Each row also carries a breakeven_price: the price you'd need to list
    this item at (as your own new sell order) to walk away even, after
    EVE's sell-side costs. avg_unit_cost is a pure purchase price -- no
    fees baked in, see matching.run_matching() -- so simply matching it
    isn't enough; selling also costs sales tax (charged on every
    completed sell) plus a broker fee (charged for posting a new
    non-immediate order, which is what listing a sell order is). Both
    rates come from arbitrage_calculator.get_effective_fee_components(),
    which already prefers your actual trained skill levels over a
    journal-derived historical average over EVE's base rates -- reusing
    it here instead of a second implementation keeps this app's breakeven
    math and its arbitrage-scanner math from ever silently disagreeing.

    breakeven_price folds in the broker fee you already paid to CREATE
    the still-open buy order that got you this stock, PRORATED against
    however much of that order's quantity has already sold (see
    get_prorated_buy_fees's docstring for the full reasoning and the
    worked example). A type_id you haven't sold any of yet gets its
    entire sunk buy-side fee folded in here, since none of it belongs to
    a realized sale; a type_id that's partially sold only gets the
    fraction of the fee proportional to what's still held, with the rest
    already accounted for in get_profit_by_item()'s realized net -- so
    the same ISK is never counted against both a closed sale AND
    unrealized breakeven.

    Rows are split into trading inventory and "personal" holdings by
    get_personal_holdings_type_ids() -- items you've manually tagged as
    not for sale (a ship you fly, a fitted spare, a personal stash). The
    underlying reconciliation (actual qty, avg cost) is identical either
    way; only which bucket a row lands in, and whether it counts toward
    total_value ("Capital tied up"), changes. Personal rows still get a
    breakeven_price computed for reference (useful if you ever DO decide
    to sell), it's just not implied by anything on the page.

    Each row also carries a location summary -- see
    _get_holdings_location_breakdown's docstring for exactly how it's
    built and scaled. It's "Not synced yet" whenever is_reconciled is
    False (there's no character_assets data at all to build one from) and
    "Unknown" in the rare case asset data exists but this particular
    type_id's location couldn't be resolved from it.

    Returns (rows, total_value, is_reconciled, fee_rate_source,
    personal_rows, personal_value):
    - rows / personal_rows: each row is (type_id, name, qty_remaining,
      avg_unit_cost, value, breakeven_price, location_summary).
    - total_value: summed only over `rows` (trading inventory) -- personal
      holdings are deliberately excluded from "capital tied up," since
      that stock was never headed for a sale to unlock.
    - is_reconciled says whether the numbers were actually cross-checked
      against real inventory (True) or are still the old transactions-only
      estimate (False).
    - fee_rate_source is "skills", "history", or "default" (see
      get_effective_fee_components) so callers can show the user which
      one the breakeven prices are actually built on.
    - personal_value: summed over `personal_rows`, informational only.
    """
    # include_listed: stock sitting in a sell order is still his, still
    # capital tied up, and is the stock whose breakeven he actually needs.
    # Without it, anything fully listed reconciled to zero and vanished
    # from this table -- breakeven included.
    holdings_by_type, has_asset_data = _get_reconciled_holdings_by_type(include_listed=True)
    produced_type_ids = get_produced_type_ids()

    rows = [
        (type_id, name, qty, avg_cost, value)
        for type_id, (name, qty, avg_cost, value) in holdings_by_type.items()
    ]
    rows.sort(key=lambda r: r[4], reverse=True)

    sales_tax_rate, broker_rate, fee_rate_source = listing_fee_components()

    _, buy_fee_for_held = get_prorated_buy_fees(holdings_by_type=holdings_by_type)
    # Broker fees already charged for posting and repricing this stock
    # (2026-10-21). Measured from the journal, so an order modified five
    # times carries five charges; see get_prorated_sell_fees.
    _, sell_fee_for_held = get_prorated_sell_fees(holdings_by_type=holdings_by_type)
    personal_type_ids = get_personal_holdings_type_ids()
    location_summary_by_type = _get_holdings_location_breakdown(holdings_by_type, has_asset_data)
    location_placeholder = "Not synced yet" if not has_asset_data else "Unknown"
    listed_qty_by_type = get_listed_qty_by_type()

    # fee_fraction is always well under 1 in practice (the clamps in
    # get_effective_fee_components top out around 0.10-0.21 combined), but
    # guard the division anyway rather than trust that never changes.
    rows_with_breakeven = []
    personal_rows_with_breakeven = []
    for type_id, name, qty, avg_cost, value in rows:
        sunk_buy_fee = buy_fee_for_held.get(type_id, 0.0)
        listed_qty = listed_qty_by_type.get(type_id, 0)
        # Only the units NOT yet on the market still owe a listing fee --
        # the listed ones paid theirs when they were posted, and that
        # money is in sunk_sell_fee instead. A row that is part listed
        # and part in a hangar gets the broker half charged on exactly
        # the unlisted fraction; see get_breakeven_by_type.
        unlisted_fraction = (qty - min(listed_qty, qty)) / qty if qty else 1.0
        fee_fraction = sales_tax_rate + broker_rate * unlisted_fraction
        row_breakeven = breakeven_price(
            avg_cost, sunk_buy_fee, qty, fee_fraction,
            sunk_sell_fee=sell_fee_for_held.get(type_id, 0.0))
        location_summary = location_summary_by_type.get(type_id)
        if listed_qty:
            # Say "on the market" rather than leave it blank or
            # "Unknown": stock in a sell order has a real, useful
            # location, and an item listed in full has NO asset row at
            # all, so without this it looked like missing data.
            on_market = f"{listed_qty:,} on the market"
            location_summary = f"{location_summary}, {on_market}" if location_summary else on_market
        elif location_summary is None:
            location_summary = location_placeholder
        row = (type_id, name, qty, avg_cost, value, row_breakeven, location_summary,
               type_id in produced_type_ids)
        if type_id in personal_type_ids:
            personal_rows_with_breakeven.append(row)
        else:
            rows_with_breakeven.append(row)

    total_value = sum(r[4] for r in rows_with_breakeven)
    personal_value = sum(r[4] for r in personal_rows_with_breakeven)

    return (
        rows_with_breakeven,
        total_value,
        has_asset_data,
        fee_rate_source,
        personal_rows_with_breakeven,
        personal_value,
    )


def print_report():
    print("=" * 70)
    print("PROFIT BY ITEM (sorted by net profit)")
    print("=" * 70)
    print(f"{'Item':<40}{'Qty':>8}{'Net Profit':>18}")
    print("-" * 70)

    rows = get_profit_by_item()
    # grand_total_net mirrors app.py's / route exactly: gross - sales_tax
    # ONLY (gross - tax), NOT the already-fee-adjusted net column (net,
    # which already has this item's attributed broker fee subtracted --
    # see get_profit_by_item's docstring). Summing the fee-adjusted net
    # here and then subtracting broker_fees again below double-counted
    # every attributed broker fee: "TOTAL (before broker fees)" was
    # mislabeled (fees were already partly baked in) and "TOTAL (after
    # broker fees)" came out too low by that same amount.
    grand_total_net = 0.0
    for name, qty, gross, tax, broker_fee, net in rows:
        print(f"{name:<40}{qty:>8}{net:>18,.2f}")
        grand_total_net += gross - tax

    print("-" * 70)
    print(f"{'TOTAL (before broker fees)':<48}{grand_total_net:>20,.2f}")

    broker_fees = get_total_broker_fees()
    total_sell_value = get_total_sell_value()
    effective_fee_rate = (broker_fees / total_sell_value * 100) if total_sell_value else 0.0

    print(f"{'Total broker fees paid':<48}{-broker_fees:>20,.2f}")
    untracked_fees = get_untracked_sell_fees()
    print(f"{'  of which on stock with no purchase record':<48}{-untracked_fees:>20,.2f}")
    print(f"{'TOTAL (after the other broker fees)':<48}"
          f"{grand_total_net - (broker_fees - untracked_fees):>20,.2f}")
    print(f"{'Effective broker fee rate (of sell volume)':<48}{effective_fee_rate:>19.2f}%")

    print()
    print("=" * 70)
    print("UNSOLD INVENTORY (unrealized position)")
    print("=" * 70)
    inventory = get_unsold_inventory()
    if not inventory:
        print("None — everything bought has been sold.")
    else:
        for name, qty in inventory:
            print(f"{name:<40}{qty:>8}")


if __name__ == "__main__":
    print_report()