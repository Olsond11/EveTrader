"""
repair_corp_cost_basis.py -- one-off repair for the 2026-10-02 corp
cost-basis contamination. The maintainer, 2026-10-03: "Please correct the
contaminated transactions".

WHAT WENT WRONG. manufactured_lots.sync_manufactured_lots prices a
delivered job's materials and writes the result as a synthetic cost-basis
transaction (transaction_id = -job_id). It used to call price_materials
with no character_id, so "already have it" pooled across every synced
character -- and from 2026-10-02, when corp hangars were added, across
every CORPORATION's stock too. Corp material displaced market-priced
quantity in the line cost, so the job's unit_price came out understated.
Measured against the real code, a job that should have carried a 20,000 ISK
unit cost recorded 11,000 -- a 45% understatement.

WHY IT NEEDS A REPAIR AT ALL. sync_manufactured_lots skips any job that
already has a synthetic transaction and never re-prices it, so the wrong
figure is permanent. It feeds lots -> Holdings, capital tied up, breakeven
prices, and realized profit on flips.

HOW THIS FIXES IT. It deletes the affected synthetic transactions. On the
next refresh the app re-creates them with the corrected pricing (the code
fix is already in manufactured_lots.py), and matching.run_matching()
rebuilds lots/flips/unmatched_sales from the full transaction history, so
every downstream figure comes right on its own.

WHICH ROWS. Only synthetic rows (transaction_id < 0) whose job ended on or
after CONTAMINATION_CUTOFF -- the day corp data first synced. Jobs are
picked up within a refresh cycle of delivery, so end_date is a close proxy
for when the row was written. Anything older was priced before corp data
existed and is untouched.

NOT IDEMPOTENT BY DATE, so it records a marker in app_settings and refuses
to run twice. Without that, a second run would delete the freshly-created
CORRECT rows (they carry the same dates), and keep doing so forever.

USAGE, with the app CLOSED:
    python repair_corp_cost_basis.py            # dry run, changes nothing
    python repair_corp_cost_basis.py --apply
"""
import sys

import db
from matching import run_matching

# The day corp assets/blueprints first synced. Nothing priced before this
# could have seen corp stock.
CONTAMINATION_CUTOFF = "2026-10-02"

REPAIR_MARKER_KEY = "corp_cost_basis_repair_2026_10_03"


def find_affected(cur):
    cur.execute("""
        SELECT t.transaction_id, t.date, COALESCE(i.name, 'type ' || t.type_id),
               t.quantity, t.unit_price
        FROM transactions t
        LEFT JOIN items i ON i.type_id = t.type_id
        WHERE t.transaction_id < 0 AND t.date >= ?
        ORDER BY t.date, t.transaction_id
    """, (CONTAMINATION_CUTOFF,))
    return cur.fetchall()


def main():
    apply_changes = "--apply" in sys.argv
    force = "--force" in sys.argv

    already_done = db.get_setting(REPAIR_MARKER_KEY)
    if already_done and not force:
        print(f"This repair has already been run ({already_done}).")
        print("Re-running would delete the correctly-priced rows the app has since created,")
        print("which carry the same dates. Pass --force only if you know you need to.")
        return 0

    conn = db.get_connection()
    try:
        cur = conn.cursor()
        affected = find_affected(cur)

        if not affected:
            print(f"No synthetic job transactions dated on/after {CONTAMINATION_CUTOFF}. Nothing to repair.")
            return 0

        print(f"Synthetic manufactured-lot transactions dated on/after {CONTAMINATION_CUTOFF}:\n")
        for txn_id, date, name, qty, unit_price in affected:
            print(f"   job {-txn_id:<12} {date[:16]}  {name[:36]:<36} x{qty:<6} @ {unit_price:,.2f}")
        print(f"\n   {len(affected)} transaction(s) to delete and let the app re-create correctly.")

        if not apply_changes:
            print("\nDRY RUN -- nothing changed. Re-run with --apply to carry it out.")
            return 0

        txn_ids = tuple(row[0] for row in affected)
        placeholders = ",".join("?" * len(txn_ids))

        # Dependent rows first: lots, flips and unmatched_sales all have a
        # FOREIGN KEY to transactions, and get_connection() enforces them, so
        # deleting a transaction out from under a lot would fail. All three are
        # rebuilt wholesale by run_matching() below, so removing these rows
        # costs nothing -- they are derived data, not a record of anything.
        removed = {}
        cur.execute(f"DELETE FROM flips WHERE buy_transaction_id IN ({placeholders}) "
                    f"OR sell_transaction_id IN ({placeholders})", txn_ids + txn_ids)
        removed["flips"] = cur.rowcount
        cur.execute(f"DELETE FROM lots WHERE transaction_id IN ({placeholders})", txn_ids)
        removed["lots"] = cur.rowcount
        cur.execute(f"DELETE FROM unmatched_sales WHERE transaction_id IN ({placeholders})", txn_ids)
        removed["unmatched_sales"] = cur.rowcount
        cur.execute(f"DELETE FROM transactions WHERE transaction_id IN ({placeholders})", txn_ids)
        removed["transactions"] = cur.rowcount
        conn.commit()
    finally:
        conn.close()

    print("\nDeleted: " + ", ".join(f"{n} {t}" for t, n in removed.items()))

    # Rebuild the derived tables so the database is consistent right now,
    # rather than only after the next refresh.
    run_matching()
    print("Rebuilt lots/flips/unmatched_sales from the remaining transaction history.")

    db.set_setting(REPAIR_MARKER_KEY, "done")
    print("\nRepair complete. Start the app and hit Refresh: it will re-price those")
    print("jobs against your own stock only, and Holdings/profit will settle correctly.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
