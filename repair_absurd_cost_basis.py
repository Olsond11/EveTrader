"""
repair_absurd_cost_basis.py -- remove manufactured cost-basis rows that
are wildly out, so the next refresh can re-price them.

The maintainer, 2026-11-02: the Overview reported -1,277,679,115 of gross trading
profit over 24 hours. One job did all of it.

WHAT WENT WRONG. manufactured_lots.sync_manufactured_lots prices a
delivered job's materials and writes the result as a synthetic
cost-basis transaction (transaction_id = -job_id). Job 677586723 -- ten
Stasis Webifier II, the first he ever built -- was priced at
179,104,400.30 a unit. Re-pricing the same job through the same
functions gives 647,284.30. The materials are six ordinary components
worth about 6.2M in total; the stored figure claims 1.79 BILLION.

The arithmetic was never wrong. An INPUT was. On a first-ever build
nothing is held, so every material falls back to the market, and the
market fallback takes an order book at face value -- one absurd order
on a thin T2 component is enough. Eight of those ten units then sold at
847,800 each, netting -178,256,600 apiece against a cost basis that was
never real.

WHY IT NEEDS A REPAIR. sync_manufactured_lots skips any job that already
has a synthetic transaction and never re-prices it, so the figure is
permanent. It feeds lots -> Holdings -> capital tied up -> breakeven ->
realized profit on flips.

HOW THIS FIXES IT. Exactly as repair_corp_cost_basis.py did on
2026-10-03: delete the affected synthetic transactions. The next refresh
re-creates them with current pricing -- now behind
manufactured_lots.MAX_COST_TO_ADJUSTED_RATIO, which refuses to store a
figure this far out at all -- and matching.run_matching() rebuilds
lots, flips and unmatched_sales from the full transaction history, so
every downstream number corrects itself.

WHICH ROWS, and why this one needs no marker. Synthetic rows
(transaction_id < 0) whose unit_price exceeds the product's own CCP
adjusted price by more than the ratio. That is a property of the ROW,
not a date -- so once a row is fixed it no longer matches, and running
this twice is harmless. The 2026-10-03 repair selected by date and
needed a marker to stop it deleting the corrected rows on a second run;
selecting by the fault itself avoids that whole class of problem.

Rows whose product has no adjusted price on file are LEFT ALONE. No
yardstick means no verdict, and deleting a cost basis on a guess is the
same mistake in the other direction.

USAGE, with the app CLOSED:
    python repair_absurd_cost_basis.py            # dry run, changes nothing
    python repair_absurd_cost_basis.py --apply
"""
import sys

import db
import industry_calculator as ic
from manufactured_lots import MAX_COST_TO_ADJUSTED_RATIO
from matching import run_matching


def find_affected(cur, adjusted_prices, ratio=MAX_COST_TO_ADJUSTED_RATIO):
    """
    [(transaction_id, date, name, type_id, quantity, unit_price, adjusted,
      multiple)] -- synthetic rows priced further out than `ratio`,
    worst first.
    """
    cur.execute("""
        SELECT t.transaction_id, t.date, COALESCE(i.name, 'type ' || t.type_id),
               t.type_id, t.quantity, t.unit_price
        FROM transactions t
        LEFT JOIN items i ON t.type_id = i.type_id
        WHERE t.transaction_id < 0 AND t.unit_price IS NOT NULL
    """)
    affected = []
    for txn_id, date, name, type_id, quantity, unit_price in cur.fetchall():
        adjusted = adjusted_prices.get(type_id)
        if not adjusted or unit_price <= adjusted * ratio:
            continue
        affected.append((txn_id, date, name, type_id, quantity, unit_price,
                         adjusted, unit_price / adjusted))
    affected.sort(key=lambda row: -row[7])
    return affected


def main(apply_changes=False):
    try:
        adjusted_prices = ic.get_adjusted_prices()
    except Exception as exc:
        print(f"Could not read CCP's adjusted prices ({exc}).")
        print("Without them there is no yardstick, and guessing which cost")
        print("bases are wrong is how you delete the right ones. Stopping.")
        return 1

    conn = db.get_connection()
    cur = conn.cursor()
    affected = find_affected(cur, adjusted_prices)

    if not affected:
        print(f"No synthetic cost-basis row is more than "
              f"{MAX_COST_TO_ADJUSTED_RATIO}x its product's adjusted price.")
        print("Nothing to repair.")
        conn.close()
        return 0

    print(f"{len(affected)} synthetic cost-basis row(s) priced more than "
          f"{MAX_COST_TO_ADJUSTED_RATIO}x the product's adjusted price:")
    print(f"  {'job':>12}{'item':<34}{'qty':>6}{'stored/unit':>18}"
          f"{'adjusted':>14}{'out by':>10}")
    total_fiction = 0.0
    for txn_id, date, name, type_id, quantity, unit_price, adjusted, multiple in affected:
        # What the stored basis claims this stock cost, against what it
        # plausibly cost -- the size of the hole in the profit figures.
        total_fiction += (unit_price - adjusted) * (quantity or 0)
        print(f"  {-txn_id:>12}{str(name)[:32]:<34}{quantity:>6}"
              f"{unit_price:>18,.2f}{adjusted:>14,.2f}{multiple:>9,.0f}x")
    print()
    print(f"Overstated cost basis across those rows: ~{total_fiction:,.0f} ISK")
    print("(adjusted price is a rough yardstick, not the true cost -- the")
    print(" re-priced figure after the next refresh is the real one.)")
    print()

    if not apply_changes:
        print("DRY RUN -- nothing changed. Re-run with --apply to delete these")
        print("rows, then start the app and let it refresh: the jobs get")
        print("re-priced, matching rebuilds lots and flips, and the Overview")
        print("corrects itself.")
        conn.close()
        return 0

    # DEPENDENT ROWS FIRST. lots, flips and unmatched_sales all carry a
    # FOREIGN KEY to transactions and db.get_connection() enforces them,
    # so deleting a transaction out from under a lot fails outright --
    # which is exactly what it did on the maintainer's data on 2026-11-02:
    # "sqlite3.IntegrityError: FOREIGN KEY constraint failed". The
    # 2026-10-03 repair already did this correctly and I did not copy
    # it; the test only ever exercised find_affected, so nothing caught
    # the omission.
    #
    # Removing them costs nothing: all three are derived data, rebuilt
    # wholesale by run_matching() below from the transaction history.
    txn_ids = tuple(row[0] for row in affected)
    placeholders = ",".join("?" * len(txn_ids))
    removed = {}
    try:
        cur.execute(
            f"DELETE FROM flips WHERE buy_transaction_id IN ({placeholders}) "
            f"OR sell_transaction_id IN ({placeholders})", txn_ids + txn_ids)
        removed["flips"] = cur.rowcount
        cur.execute(f"DELETE FROM lots WHERE transaction_id IN ({placeholders})",
                    txn_ids)
        removed["lots"] = cur.rowcount
        cur.execute(
            f"DELETE FROM unmatched_sales WHERE transaction_id IN ({placeholders})",
            txn_ids)
        removed["unmatched_sales"] = cur.rowcount
        cur.execute(
            f"DELETE FROM transactions WHERE transaction_id IN ({placeholders})",
            txn_ids)
        removed["transactions"] = cur.rowcount
        conn.commit()
    finally:
        # Without this an exception leaves the connection open; the work
        # is uncommitted either way, so the database is never left half
        # repaired -- that part did hold when it failed.
        conn.close()

    print("Deleted: " + ", ".join(f"{count} {table}"
                                  for table, count in removed.items()))

    # Rebuild from the full transaction history, exactly as the 2026-10-03
    # repair did -- run_matching is the one thing that knows how.
    print("Rebuilding lots, flips and unmatched sales from transactions...")
    run_matching()
    print("Done. Start the app and refresh: the affected jobs will be")
    print("re-priced, now behind the sanity gate in manufactured_lots.py.")
    return 0


if __name__ == "__main__":
    sys.exit(main(apply_changes="--apply" in sys.argv))
