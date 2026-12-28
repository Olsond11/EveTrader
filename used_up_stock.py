"""
used_up_stock.py -- stock that left without being sold (2026-12-22).

The maintainer reported an Overview row showing a loss that was not one. He had
bought some rigs in September and fitted them, bought more in December
and sold those at a profit. Nothing ever told the ledger the September
rigs were gone, so first-in-first-out matched the December sale to the
dearer September purchase.

ESI has no event for "fitted", "used in a job", "lost" or "given away".
What it does have is what you hold right now, so the only evidence is a
shortfall: the ledger says 9, your hangars and sell orders say 0.

WHY THIS IS STORED rather than worked out fresh on every rebuild. The
shortfall is a fact about TODAY. Applying today's figure to old sales
each time would mean that using something up in March silently changed
the profit on a sale from January. So each shortfall is written down once
with a date, and matching.run_matching replays it at that date. Later
usage can only affect later sales.

WHAT DATE. Stock that goes missing was used at some point since the last
check, and nothing says when. It is assumed to have gone EARLY: before
the first sale in that gap that can spare it, meaning no sale is ever
left without a purchase to match. While the app is running the gap is
minutes. The first run has no previous check, so its gap is the whole
history; that is the one large estimate, and it is made once.

THE SHORTFALL CAN BE WRONG FOR A WHILE. Wallet, orders and assets are
cached separately by ESI, and goods in transit vanish from assets. If
stock comes back within REAPPEAR_DAYS the record is reduced to match.
After that it stands, because by then a surplus is far more likely to be
new loot than old stock returning.
"""

from datetime import datetime, timedelta, timezone

REAPPEAR_DAYS = 7
CHECKED_AT_KEY = "used_up_stock_checked_at"
_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def on_hand_by_type(conn):
    """
    {type_id: units you could still sell}, or None when no assets have
    been synced: "nobody has looked" must not read as "you own nothing",
    which would write off the entire ledger.

    Rigs in a rig slot are NOT on hand: they cannot be taken out, only
    destroyed. Other fitted modules can be unfitted and sold, so they
    count. Corporation hangars count whatever the corp-stock display
    toggle says, because a display choice must not change past profit.
    """
    if not conn.execute("SELECT EXISTS (SELECT 1 FROM character_assets)").fetchone()[0]:
        return None
    return dict(conn.execute("""
        SELECT type_id, SUM(quantity) FROM (
            SELECT type_id, quantity FROM character_assets
            WHERE location_flag NOT LIKE 'RigSlot%'
            UNION ALL
            SELECT type_id, quantity FROM corporation_assets
            WHERE location_flag NOT LIKE 'RigSlot%'
              AND item_id NOT IN (SELECT item_id FROM character_assets)
            UNION ALL
            SELECT type_id, volume_remain FROM character_orders WHERE is_buy_order = 0
            UNION ALL
            SELECT ci.type_id, ci.quantity
            FROM contract_items ci JOIN contracts c ON c.contract_id = ci.contract_id
            WHERE ci.is_included = 1 AND c.status IN ('outstanding', 'in_progress')
              AND c.issuer_id IN (SELECT character_id FROM characters)
        ) GROUP BY type_id
    """).fetchall())


def _replay_counts(trades, events):
    """
    Units left after each sale, and at the end, for one item.

    trades: [(date, quantity, is_buy)] oldest first.
    events: [(date, quantity)] oldest first.
    Returns ([(sale_date, units_left)], units_left_at_the_end).

    Counts only, in the same order matching.run_matching works: due
    events come out before a sale does, and an event can only take units
    bought by its own date.
    """
    buys = [(date, quantity) for date, quantity, is_buy in trades if is_buy]
    pending = list(events)
    acquired = gone = 0
    after_sales = []

    def take(event_date, quantity):
        bought_by_then = sum(q for d, q in buys if d <= event_date)
        return min(quantity, max(0, min(bought_by_then, acquired) - gone))

    for date, quantity, is_buy in trades:
        if is_buy:
            acquired += quantity
            continue
        while pending and pending[0][0] <= date:
            gone += take(*pending.pop(0))
        gone += min(quantity, acquired - gone)
        after_sales.append((date, acquired - gone))
    for event in pending:
        gone += take(*event)
    return after_sales, acquired - gone


def _date_shortfall(shortfall, after_sales, left_at_end, checked_at, now):
    """
    [(date, quantity)] for units missing since checked_at.

    By any moment, the most that can already have gone is the FEWEST
    units the ledger shows at any later point; taking more would leave a
    later sale short. Each sale in the gap gets whatever that allows, and
    anything left over is dated now.
    """
    fewest = left_at_end
    allowed = []
    for date, left in reversed(after_sales):
        fewest = min(fewest, left)
        allowed.append((date, fewest))
    events, placed = [], 0
    for date, most in reversed(allowed):
        if checked_at and date <= checked_at:
            continue
        quantity = min(shortfall, most) - placed
        if quantity > 0:
            events.append((date, quantity))
            placed += quantity
    if shortfall > placed:
        events.append((now, shortfall - placed))
    return events


def update(conn, transactions):
    """
    Bring the used_up_stock table up to date with what is on hand, then
    return {type_id: [(date, quantity)]} for the matcher, oldest first.

    transactions: matching.get_all_transactions() rows. Writes on the
    caller's connection and does not commit, so the record and the ledger
    rebuilt from it land together or not at all.
    """
    now_dt = datetime.now(timezone.utc)
    now = now_dt.strftime(_FORMAT)
    on_hand = on_hand_by_type(conn)

    if on_hand is not None:
        row = conn.execute("SELECT value FROM app_settings WHERE key = ?",
                           (CHECKED_AT_KEY,)).fetchone()
        checked_at = row[0] if row else None
        recent = (now_dt - timedelta(days=REAPPEAR_DAYS)).strftime(_FORMAT)

        trades_by_type = {}
        for _id, date, type_id, quantity, _price, is_buy in transactions:
            trades_by_type.setdefault(type_id, []).append((date, quantity, is_buy))
        known = events_by_type(conn)

        for type_id, trades in trades_by_type.items():
            after_sales, left = _replay_counts(trades, known.get(type_id, []))
            difference = left - on_hand.get(type_id, 0)
            if difference > 0:
                for date, quantity in _date_shortfall(
                        difference, after_sales, left, checked_at, now):
                    conn.execute("INSERT INTO used_up_stock (type_id, quantity, used_by, "
                                 "noticed_at) VALUES (?, ?, ?, ?)",
                                 (type_id, quantity, date, now))
            elif difference < 0 and type_id in known:
                _give_back(conn, type_id, -difference, recent)

        conn.execute("INSERT INTO app_settings (key, value) VALUES (?, ?) "
                     "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                     (CHECKED_AT_KEY, now))
    return events_by_type(conn)


def _give_back(conn, type_id, quantity, noticed_since):
    """Reduce recent records, newest first, by stock that has reappeared."""
    for row_id, recorded in conn.execute(
            "SELECT id, quantity FROM used_up_stock WHERE type_id = ? AND noticed_at >= ? "
            "ORDER BY used_by DESC, id DESC", (type_id, noticed_since)).fetchall():
        if quantity <= 0:
            return
        returned = min(quantity, recorded)
        quantity -= returned
        if returned == recorded:
            conn.execute("DELETE FROM used_up_stock WHERE id = ?", (row_id,))
        else:
            conn.execute("UPDATE used_up_stock SET quantity = ? WHERE id = ?",
                         (recorded - returned, row_id))


def events_by_type(conn):
    events = {}
    for type_id, date, quantity in conn.execute(
            "SELECT type_id, used_by, quantity FROM used_up_stock ORDER BY used_by, id"):
        events.setdefault(type_id, []).append((date, quantity))
    return events
