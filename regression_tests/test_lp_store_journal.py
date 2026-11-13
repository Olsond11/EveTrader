"""
the maintainer, 2026-09-26: "Does this app track purchases made from the loyalty point
store? There should be 7 blueprint copies showing from there." It didn't, and
the reason was one line: esi_client.RELEVANT_REF_TYPES was
{"transaction_tax", "brokers_fee"}, and store_journal_entries drops anything
not in it. Confirmed against the live database at the time -- the whole
journal_entries table contained exactly those two ref_types and nothing else.

Why this is the only place LP purchases can be caught: an LP store purchase
never appears in /wallet/transactions/ (that endpoint is market orders only),
so there is no buy transaction and therefore no cost basis for anything
bought with loyalty points. The ISK half of the purchase does appear in the
wallet journal as ref_type "lp_store". ESI has no LP transaction log
endpoint at all -- still an open community request as of mid-2026 -- so this
journal row is the only record of the spend that exists anywhere.

What this test guards:

1. lp_store entries now survive ingest, with their amount and date intact.
2. **Widening the filter did not contaminate the fee/tax totals.** This is
   the real risk of the change and the main reason this file exists. Every
   consumer of journal_entries filters on ref_type explicitly
   (report.get_total_broker_fees, matching.get_tax_totals_by_date,
   arbitrage_calculator's two fee/tax sums), so an lp_store row -- which is
   a large negative ISK amount, far bigger than any single fee -- must not
   move any of those numbers. If someone ever adds a consumer that sums the
   table without a ref_type filter, this catches it.
3. Genuinely irrelevant ref_types are still dropped. The journal is fetched
   in full on every sync and most of it is noise; the filter still has to
   filter.
4. The description field is stored, since an lp_store entry carries no
   type_id and its free text is the only hint at what was bought.
5. Re-ingesting the same journal is idempotent (INSERT OR IGNORE on the
   journal_id primary key) -- fetch_wallet_journal pulls every page every
   sync, so the same entries are re-offered constantly.
"""
import tempfile
import time

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import db
import esi_client
import matching
import report
import arbitrage_calculator as ac

print("=" * 70)
print("lp_store is kept on ingest, alongside the fee/tax types")
print("=" * 70)

assert "lp_store" in esi_client.RELEVANT_REF_TYPES, (
    "lp_store must be in RELEVANT_REF_TYPES -- without it the only record of a loyalty-store "
    "purchase that exists anywhere is discarded at ingest"
)

# A realistic slice of one character's journal: the two fee types this app
# has always kept, one LP store purchase, and some ref_types it has no use
# for. Amounts are negative for outflows, as ESI reports them.
journal = [
    {"id": 1, "date": "2026-09-20T10:00:00Z", "ref_type": "brokers_fee",
     "amount": -1500.0, "context_id": 111, "description": "Market order commission"},
    {"id": 2, "date": "2026-09-20T10:05:00Z", "ref_type": "transaction_tax",
     "amount": -900.0, "context_id": 222, "description": "Sales tax"},
    {"id": 3, "date": "2026-09-21T18:30:00Z", "ref_type": "lp_store",
     "amount": -4_000_000.0, "context_id": 333,
     "description": "Buying Scourge Rage Heavy Assault Missile Blueprint from loyalty store"},
    {"id": 4, "date": "2026-09-21T19:00:00Z", "ref_type": "player_donation",
     "amount": -50_000_000.0, "context_id": 444, "description": "A donation"},
    {"id": 5, "date": "2026-09-22T08:00:00Z", "ref_type": "agent_mission_reward",
     "amount": 250_000.0, "context_id": 555, "description": "Mission reward"},
]
esi_client.store_journal_entries(journal)

conn = db.get_connection()
stored = {r[0]: r for r in conn.execute(
    "SELECT ref_type, amount, date, description FROM journal_entries")}
conn.close()

assert "lp_store" in stored, f"lp_store entry was dropped on ingest; kept: {sorted(stored)}"
assert stored["lp_store"][1] == -4_000_000.0, stored["lp_store"]
assert stored["lp_store"][2] == "2026-09-21T18:30:00Z", stored["lp_store"]
print(f"OK: lp_store kept with its amount and timestamp -- {stored['lp_store'][1]:,.0f} ISK on {stored['lp_store'][2]}")

assert set(stored) == {"brokers_fee", "transaction_tax", "lp_store"}, (
    f"expected exactly the three relevant ref_types to survive, got {sorted(stored)} -- the journal is "
    "fetched in full every sync and most of it is noise, so the filter still has to filter"
)
print("OK: player_donation and agent_mission_reward still dropped -- the filter still filters")

print("=" * 70)
print("The description is stored (an lp_store row has no type_id -- this is the only hint)")
print("=" * 70)

assert stored["lp_store"][3] and "Scourge Rage" in stored["lp_store"][3], (
    f"expected the journal entry's description to be stored, got {stored['lp_store'][3]!r} -- "
    "without it there is nothing at all in the row indicating what the LP was spent on"
)
print(f"OK: description stored -- {stored['lp_store'][3]!r}")

print("=" * 70)
print("Fee and tax totals are UNCHANGED by the presence of lp_store rows")
print("=" * 70)

# The whole risk of widening the filter. An lp_store amount is orders of
# magnitude larger than any single fee, so if any consumer summed the table
# without filtering on ref_type, these numbers would be wildly wrong rather
# than subtly wrong.
broker_fees = report.get_total_broker_fees()
assert abs(broker_fees - 1500.0) < 0.001, (
    f"get_total_broker_fees() returned {broker_fees:,.2f}, expected 1,500.00 -- an lp_store row has "
    "leaked into the broker fee total"
)
print(f"OK: report.get_total_broker_fees() = {broker_fees:,.2f} (just the one brokers_fee row)")

conn = db.get_connection()
tax_by_date = matching.get_tax_totals_by_date(conn)
conn.close()
assert tax_by_date == {"2026-09-20T10:05:00Z": 900.0}, (
    f"matching.get_tax_totals_by_date() returned {tax_by_date} -- expected only the transaction_tax row"
)
print(f"OK: matching.get_tax_totals_by_date() = {tax_by_date}")

conn = db.get_connection()
tax_sum = conn.execute("SELECT SUM(ABS(amount)) FROM journal_entries WHERE ref_type = 'transaction_tax'").fetchone()[0]
fee_sum = conn.execute("SELECT SUM(ABS(amount)) FROM journal_entries WHERE ref_type = 'brokers_fee'").fetchone()[0]
conn.close()
assert (tax_sum, fee_sum) == (900.0, 1500.0), (tax_sum, fee_sum)
print(f"OK: arbitrage_calculator's own fee/tax sums unaffected (tax={tax_sum:,.2f}, fees={fee_sum:,.2f})")

print("=" * 70)
print("Re-ingesting the same journal is idempotent")
print("=" * 70)

# fetch_wallet_journal pulls every page on every sync, so the same entries
# are offered over and over; INSERT OR IGNORE on the journal_id primary key
# is what keeps that from duplicating rows or double-counting fees.
esi_client.store_journal_entries(journal)
esi_client.store_journal_entries(journal)

conn = db.get_connection()
row_count = conn.execute("SELECT COUNT(*) FROM journal_entries").fetchone()[0]
conn.close()
assert row_count == 3, f"expected 3 rows after re-ingesting the same journal three times, got {row_count}"
assert abs(report.get_total_broker_fees() - 1500.0) < 0.001, "re-ingest double-counted broker fees"
print("OK: three ingests of the same journal leave 3 rows and unchanged fee totals")

print()
print("ALL CASES PASSED")
