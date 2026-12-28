from datetime import datetime, timedelta

import used_up_stock
from db import get_connection


def get_all_transactions():
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT transaction_id, date, type_id, quantity, unit_price, is_buy
        FROM transactions
        ORDER BY type_id, date
    """)
    rows = cur.fetchall()
    conn.close()
    return rows


def get_tax_totals_by_date(conn):
    """Sum all transaction_tax journal amounts, grouped by exact timestamp."""
    cur = conn.cursor()
    cur.execute("""
        SELECT date, SUM(ABS(amount))
        FROM journal_entries
        WHERE ref_type = 'transaction_tax'
        GROUP BY date
    """)
    return {row[0]: row[1] for row in cur.fetchall()}


def _one_second_before(date):
    parsed = datetime.strptime(date, "%Y-%m-%dT%H:%M:%SZ")
    return (parsed - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _realign_late_tax(tax_totals_by_date, sale_dates):
    """
    Move a tax row onto the sale it belongs to when the journal stamped
    it one second later.

    Sales tax carries no reference to its sale, so the timestamp is the
    only link, and EVE occasionally writes the two either side of a
    second boundary. The sale then looked tax-free and its profit was
    overstated by the whole tax. Found in the 2026-12-22 profit sweep: a
    handful of sales in five months, every one exactly one second late.

    Moves a row only when both ends are otherwise unexplained: no sale at
    the tax's own second, and a sale one second earlier with no tax of
    its own. Anything else is left alone rather than guessed at.
    """
    realigned = dict(tax_totals_by_date)
    for date, amount in tax_totals_by_date.items():
        if date in sale_dates:
            continue
        try:
            earlier = _one_second_before(date)
        except ValueError:
            continue
        if earlier in sale_dates and earlier not in tax_totals_by_date:
            realigned[earlier] = realigned.pop(date)
    return realigned


def run_matching():
    conn = get_connection()
    cur = conn.cursor()

    # Deliberately NOT committed here -- this delete and the full rebuild
    # below must happen as one atomic transaction (single commit at the
    # end of the function). Committing the delete on its own used to leave
    # a window, for as long as the rebuild takes, where all three tables
    # sit genuinely empty: any concurrent read (another thread's own
    # connection) or a crash/kill partway through the rebuild would see
    # zero profit history, zero holdings, zero unmatched sales -- and a
    # crash would leave that empty state permanently, since there'd be no
    # later commit to finish the job. SQLite's default isolation already
    # keeps this delete invisible to other connections until commit, so
    # simply not committing early is sufficient -- no extra locking needed.
    cur.execute("DELETE FROM flips")
    cur.execute("DELETE FROM lots")
    cur.execute("DELETE FROM unmatched_sales")

    transactions = get_all_transactions()
    tax_totals_by_date = get_tax_totals_by_date(conn)

    # --- Pass 1: figure out each sell's share of tax at its timestamp ---
    # group all sells by date, sum their total sale value
    sell_value_by_date = {}
    for transaction_id, date, type_id, quantity, unit_price, is_buy in transactions:
        if not is_buy:
            sell_value_by_date.setdefault(date, 0.0)
            sell_value_by_date[date] += quantity * unit_price
    tax_totals_by_date = _realign_late_tax(tax_totals_by_date, sell_value_by_date)

    def get_tax_for_sell(date, sell_quantity, sell_unit_price):
        total_tax_at_date = tax_totals_by_date.get(date, 0.0)
        total_sell_value_at_date = sell_value_by_date.get(date, 0.0)
        if total_sell_value_at_date == 0:
            return 0.0
        this_sell_value = sell_quantity * sell_unit_price
        return total_tax_at_date * (this_sell_value / total_sell_value_at_date)

    # --- Pass 2: FIFO matching, using the properly allocated tax per sell ---
    # Stock that was used rather than sold comes out of the ledger at the
    # date it went, so a later sale is not matched to it.
    used_up = used_up_stock.update(conn, transactions)

    def remove_used_up(type_id, up_to=None):
        """Take used-up units out of the oldest lots bought by then."""
        pending = used_up.get(type_id, [])
        while pending and (up_to is None or pending[0][0] <= up_to):
            used_by, to_remove = pending.pop(0)
            for lot_id, lot_qty in cur.execute("""
                SELECT lot_id, quantity_remaining FROM lots
                WHERE type_id = ? AND quantity_remaining > 0 AND date <= ?
                ORDER BY date, transaction_id
            """, (type_id, used_by)).fetchall():
                if to_remove <= 0:
                    break
                removed = min(to_remove, lot_qty)
                cur.execute("UPDATE lots SET quantity_remaining = ? WHERE lot_id = ?",
                            (lot_qty - removed, lot_id))
                to_remove -= removed

    by_item = {}
    for t in transactions:
        by_item.setdefault(t[2], []).append(t)  # t[2] = type_id

    for type_id, txns in by_item.items():
        for transaction_id, date, _, quantity, unit_price, is_buy in txns:
            if is_buy:
                cur.execute("""
                    INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date)
                    VALUES (?, ?, ?, ?, ?)
                """, (type_id, transaction_id, quantity, unit_price, date))
            else:
                remove_used_up(type_id, up_to=date)
                remaining_to_sell = quantity
                sell_tax = get_tax_for_sell(date, quantity, unit_price)

                # ORDER BY date alone leaves ties (two+ buy lots recorded
                # at the EXACT same timestamp -- ESI's date field is only
                # second-resolution, and multiple fills can genuinely land
                # in the same second) to whatever order SQLite's query
                # plan happens to produce, which isn't guaranteed stable
                # across runs (a schema change, an added index, even a
                # different SQLite version could reorder them). Real FIFO
                # accounting needs a deterministic tie-break so which lot
                # gets consumed first is reproducible -- transaction_id is
                # ESI's own sequentially-assigned wallet transaction ID,
                # so within a same-second tie it still reflects the real
                # order these buys actually happened in.
                cur.execute("""
                    SELECT lot_id, transaction_id, quantity_remaining, unit_price
                    FROM lots
                    WHERE type_id = ? AND quantity_remaining > 0
                    ORDER BY date, transaction_id
                """, (type_id,))
                open_lots = cur.fetchall()

                for lot_id, lot_txn_id, lot_qty, lot_price in open_lots:
                    if remaining_to_sell <= 0:
                        break

                    consumed_qty = min(remaining_to_sell, lot_qty)
                    gross_profit = consumed_qty * (unit_price - lot_price)
                    tax_share = sell_tax * (consumed_qty / quantity)
                    net_profit = gross_profit - tax_share

                    cur.execute("""
                        INSERT INTO flips
                        (type_id, buy_transaction_id, sell_transaction_id,
                         quantity, gross_profit, fees_total, net_profit, closed_date)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        type_id, lot_txn_id, transaction_id,
                        consumed_qty, gross_profit, tax_share, net_profit, date
                    ))

                    new_remaining = lot_qty - consumed_qty
                    cur.execute("""
                        UPDATE lots SET quantity_remaining = ?
                        WHERE lot_id = ?
                    """, (new_remaining, lot_id))

                    remaining_to_sell -= consumed_qty

                if remaining_to_sell > 0:
                    # Ran out of open lots before the sell was fully
                    # accounted for -- this stock left inventory via the
                    # market but never entered it via the market (built,
                    # mined, looted, etc.), so there's no purchase price
                    # to match it against. Record it instead of letting
                    # it silently vanish (see Schema.sql's unmatched_sales
                    # comment) -- unit_price is the SAME sell transaction's
                    # price throughout this loop, so it's still correct
                    # for whatever quantity is left over here.
                    cur.execute("""
                        INSERT INTO unmatched_sales
                        (type_id, transaction_id, quantity, unit_price, date)
                        VALUES (?, ?, ?, ?, ?)
                    """, (type_id, transaction_id, remaining_to_sell, unit_price, date))
        remove_used_up(type_id)

    conn.commit()
    conn.close()
    print("Matching complete.")


if __name__ == "__main__":
    run_matching()