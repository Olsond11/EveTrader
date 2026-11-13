import sys
import types
import tempfile
import time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA = 60003760

conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (34, 'Tritanium')")
conn.execute("INSERT INTO stations (location_id, name, is_structure) VALUES (?, ?, 0)", (JITA, "Jita IV - Moon 4 - Caldari Navy Assembly Plant"))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (time.time(),))
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (1, '2026-08-01T00:00:00Z', 34, 100, 5.0, 1, ?)", (JITA,))
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) VALUES (34, 1, 100, 5.0, '2026-08-01T00:00:00Z')")
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, location_type, quantity) VALUES (1001, 1001, 34, ?, 'Hangar', 'station', 100)", (JITA,))
conn.commit()
conn.close()

import report
rows, total_value, is_reconciled, fee_rate_source, personal_rows, personal_value = report.get_holdings_with_cost_basis()
assert len(rows) == 1, rows
row = rows[0]
# 8 since 2026-10-21: an is_produced flag rides along so the Holdings
# table can filter down to things he manufactured.
assert len(row) == 8, f"expected an 8-tuple (location_summary + is_produced), got {len(row)}: {row}"
type_id, name, qty, avg_cost, value, breakeven_price, location_summary, is_produced = row
assert location_summary == "Jita IV - Moon 4 - Caldari Navy Assembly Plant", location_summary
print(f"OK: get_holdings_with_cost_basis() row includes location_summary={location_summary!r}")

# --- Full route render, through Flask, to catch any Jinja mismatch ---
import app as app_module
client = app_module.app.test_client()
resp = client.get("/")
assert resp.status_code == 200, resp.status_code
html = resp.get_data(as_text=True)
assert "<th>Location</th>" in html, "Location column header missing from rendered Overview page"
assert "Jita IV - Moon 4 - Caldari Navy Assembly Plant" in html, "resolved location name missing from rendered holdings row"
print("OK: / (Overview) renders the new Location column header and a resolved station name with no Jinja/template errors")

print("ALL CASES PASSED")
