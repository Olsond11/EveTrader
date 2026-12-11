"""
contracts.py -- what the contract capture layer has got, as data.

EXTRACTED FROM diagnose_blueprint.py's --contracts, 2026-11-30, when the
same figures were needed on a page. The SQL used to live inline in that
CLI function; copying it into a route would have put two versions of
every total in the app, and the totals here are the kind that must
agree, because one of them is a reconciliation check on the others.

ESI SERVES ONLY THE LAST 30 DAYS, plus anything still in_progress, with
no way to ask for more. So the span this reports is the real answer to
"how far back does this go": it grows as the app keeps running and can
never be backfilled. A span shorter than the time since the scope was
granted means refreshes were missed, and those contracts are gone.

THE RECONCILIATION IS THE POINT OF THE SHAPE BELOW. Every contract
counted in the totals must appear in exactly one detail line, and
`reported` tallies them so that claim is checked rather than asserted.
The first version of the item-exchange section filtered finished
contracts to price > 0 and silently dropped free transfers -- one
contract in the summary, zero in the detail, and nothing saying why. A
figure that disappears without a stated reason is this codebase's most
expensive recurring bug, so the check ships with the figures.
"""
from db import get_connection


def _table_exists(cur, name):
    cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name=?",
                (name,))
    return cur.fetchone() is not None


def summary():
    """
    Every figure --contracts prints, as a dict.

    available is False when the table does not exist yet, which is a
    different thing from "no contracts" and must not be reported as an
    empty list of contracts -- the app simply has not migrated.
    """
    conn = get_connection()
    cur = conn.cursor()
    try:
        if not _table_exists(cur, "contracts"):
            return {"available": False, "total": 0}

        total = cur.execute("SELECT COUNT(*) FROM contracts").fetchone()[0]
        span = cur.execute("""
            SELECT MIN(date_issued), MAX(date_issued) FROM contracts
            WHERE date_issued IS NOT NULL
        """).fetchone()

        by_type_status = [
            {"type": r[0], "status": r[1], "count": r[2]}
            for r in cur.execute("""
                SELECT COALESCE(type, '?'), COALESCE(status, '?'), COUNT(*)
                FROM contracts GROUP BY type, status ORDER BY COUNT(*) DESC
            """).fetchall()]

        sold = cur.execute("""
            SELECT COUNT(*), COALESCE(SUM(price), 0), COALESCE(SUM(volume), 0)
            FROM contracts
            WHERE type = 'item_exchange' AND status = 'finished'
              AND COALESCE(price, 0) > 0
        """).fetchone()
        # price = 0 is not a non-event: moving stock between your own
        # characters is a free item exchange, and the m3 moved is the
        # whole point of it. Its own line rather than folded into the
        # sold total, which would invent revenue never earned.
        free_transfer = cur.execute("""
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

        courier = [
            {"status": r[0], "count": r[1], "reward": r[2],
             "collateral": r[3], "volume": r[4]}
            for r in cur.execute("""
                SELECT COALESCE(status, '?'), COUNT(*),
                       COALESCE(SUM(reward), 0), COALESCE(SUM(collateral), 0),
                       COALESCE(SUM(volume), 0)
                FROM contracts WHERE type = 'courier'
                GROUP BY status ORDER BY COUNT(*) DESC
            """).fetchall()]

        other_types = cur.execute("""
            SELECT COUNT(*) FROM contracts
            WHERE COALESCE(type, '?') NOT IN ('item_exchange', 'courier')
        """).fetchone()[0]

        items_unread = cur.execute("""
            SELECT COUNT(*) FROM contracts WHERE items_fetched_at IS NULL
        """).fetchone()[0]

        sync = [
            {"character_id": r[0], "name": r[1], "synced_at": r[2]}
            for r in cur.execute("""
                SELECT character_id, name, contracts_synced_at
                FROM characters WHERE is_active = 1
                ORDER BY is_primary DESC, name
            """).fetchall()] if _table_exists(cur, "characters") else []
    finally:
        conn.close()

    reported = (sold[0] + free_transfer[0] + outstanding[0] + other_ie
                + sum(c["count"] for c in courier) + other_types)
    return {
        "available": True,
        "total": total,
        "span": (span[0], span[1]) if span and span[0] else None,
        "by_type_status": by_type_status,
        "item_exchange": {
            "sold": {"count": sold[0], "isk": sold[1], "volume": sold[2]},
            "free_transfer": {"count": free_transfer[0],
                              "volume": free_transfer[1]},
            "outstanding": {"count": outstanding[0], "isk": outstanding[1]},
            "other": other_ie,
        },
        "courier": courier,
        "other_types": other_types,
        "items_unread": items_unread,
        "sync": sync,
        # Checked, not asserted. See the module docstring.
        "reported": reported,
        "reconciled": reported == total,
    }


def recent(limit=200, kind=None, status=None):
    """
    Contracts newest first, each with a short summary of its contents.

    The item summary is built from contract_items, which is populated by
    a budgeted background pass -- so a contract can legitimately have no
    items recorded yet. That is reported as items_read=False rather than
    as an empty contract, because "nothing in it" and "not read yet"
    would otherwise look identical and only one of them is worth
    worrying about.
    """
    conn = get_connection()
    cur = conn.cursor()
    try:
        if not _table_exists(cur, "contracts"):
            return []
        sql = """
            SELECT c.contract_id, c.type, c.status, c.title, c.price, c.reward,
                   c.collateral, c.volume, c.date_issued, c.date_completed,
                   c.items_fetched_at, c.for_corporation, c.seen_by_character_id,
                   ch.name
            FROM contracts c
            LEFT JOIN characters ch ON ch.character_id = c.seen_by_character_id
            WHERE 1 = 1
        """
        params = []
        if kind:
            sql += " AND c.type = ?"
            params.append(kind)
        if status:
            sql += " AND c.status = ?"
            params.append(status)
        sql += " ORDER BY COALESCE(c.date_issued, '') DESC LIMIT ?"
        params.append(int(limit))
        rows = cur.execute(sql, params).fetchall()

        out = []
        for r in rows:
            items = []
            if _table_exists(cur, "contract_items"):
                items = [
                    {"type_id": i[0],
                     "name": i[1] or f"type_id {i[0]}",
                     "quantity": i[2],
                     "included": bool(i[3]) if i[3] is not None else True,
                     # ESI marks a blueprint copy with raw_quantity -2 and
                     # an original with -1. Surfaced because a contract
                     # for a copy and one for an original are wildly
                     # different trades at similar-looking prices.
                     "is_copy": i[4] == -2,
                     "is_original": i[4] == -1}
                    for i in cur.execute("""
                        SELECT ci.type_id, it.name, ci.quantity, ci.is_included,
                               ci.raw_quantity
                        FROM contract_items ci
                        LEFT JOIN items it ON it.type_id = ci.type_id
                        WHERE ci.contract_id = ?
                        ORDER BY ci.is_included DESC, ci.quantity DESC
                    """, (r[0],)).fetchall()]
            out.append({
                "contract_id": r[0], "type": r[1], "status": r[2],
                "title": r[3], "price": r[4], "reward": r[5],
                "collateral": r[6], "volume": r[7],
                "date_issued": r[8], "date_completed": r[9],
                "items_read": r[10] is not None,
                "for_corporation": bool(r[11]),
                "character_id": r[12], "character_name": r[13],
                "items": items,
                "wanted": [i for i in items if not i["included"]],
                "given": [i for i in items if i["included"]],
            })
        return out
    finally:
        conn.close()
