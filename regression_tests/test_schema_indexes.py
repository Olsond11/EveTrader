import sys
import types
import tempfile

import test_support
test_support.install_stubs()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name

# First application
db.run_schema_migrations()

expected_indexes = {
    "idx_transactions_type_id_date",
    "idx_journal_entries_ref_type_date",
    "idx_lots_type_id_date_txn",
    "idx_flips_type_id",
    "idx_unmatched_sales_type_id",
    "idx_character_orders_type_id",
}

conn = db.get_connection()
rows = conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
found = {r[0] for r in rows}
conn.close()

missing = expected_indexes - found
assert not missing, f"Missing indexes after first migration: {missing}"
print(f"OK: all {len(expected_indexes)} expected indexes present after first migration")

# Idempotency check: re-run migrations, confirm no error and same set of indexes
db.run_schema_migrations()
conn = db.get_connection()
rows2 = conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
found2 = {r[0] for r in rows2}
conn.close()

assert found2 == found, f"Index set changed after re-running migrations: before={found}, after={found2}"
print("OK: re-running migrations is idempotent (identical index set, no error)")

print("ALL CASES PASSED")
