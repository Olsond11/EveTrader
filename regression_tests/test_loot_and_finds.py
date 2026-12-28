"""
What he sells and never bought or built has a figure of its own on the
Overview (2026-12-25). In the month before it was 5.3 billion, against half a
billion of profit, and the page had it as a list of gross sales for all time.
Not in the profit: nobody knows what it cost him.
"""
import test_support
test_support.install_stubs()
test_support.new_scratch_db()
test_support.block_location_lookups()

import re
import time
from datetime import datetime, timedelta, timezone

import app as flaskapp
import db
import matching
import report

ANN, STATION, REGION = 1, 60011866, 10000032
db.register_character(ANN, "Ann", is_primary=True)
conn = db.get_connection()
now = datetime.now(timezone.utc)
stamp = lambda days_ago: (now - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
for n, name in {1: "Bought", 2: "Loot", 3: "Old loot", 4: "Still up", 5: "Some of each"}.items():
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (n, name))


def trade(number, days_ago, type_id, units, price, buy=False):
    """And the tax on it, a tenth."""
    conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (number, stamp(days_ago), type_id, units, price, int(buy), STATION))
    if not buy:
        conn.execute("INSERT INTO journal_entries (journal_id, date, ref_type, amount) VALUES (?, ?, 'transaction_tax', ?)", (number, stamp(days_ago), -units * price / 10))


def listed(number, days_ago, type_id, units, fee, still=0):
    conn.execute("INSERT INTO order_change_log (order_id, type_id, detected_at, new_price, new_volume_remain, new_issued, is_buy_order) VALUES (?, ?, ?, 1, ?, ?, 0)",
                 (number, type_id, stamp(days_ago), units, stamp(days_ago)))
    conn.execute("INSERT INTO journal_entries (journal_id, date, ref_type, amount) VALUES (?, ?, 'brokers_fee', ?)", (number, stamp(days_ago), -fee))
    if still:
        conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, volume_remain, issued, duration, location_id, region_id) "
                     "VALUES (?, ?, 0, 1, ?, ?, 90, ?, ?)", (number, type_id, still, stamp(days_ago), STATION, REGION))

trade(1, 20, 1, 10, 100.0, buy=True)
listed(101, 6, 1, 10, 30.0), trade(2, 5, 1, 10, 200.0)
listed(102, 5.5, 2, 4, 50.0), trade(3, 4, 2, 4, 1000.0)
trade(4, 60, 3, 1, 9000.0)
listed(103, 3, 4, 5, 25.0, still=5)
trade(5, 20, 5, 10, 10.0, buy=True), trade(6, 2, 5, 30, 20.0)      # ten he bought, and twenty from somewhere
conn.commit()
matching.run_matching()

month, always = report.get_found_sales(report.range_cutoff("30d")), report.get_found_sales()
close = lambda a, b: abs(a - b) < 0.01
print("1. What he kept of it")
assert [row[0] for row in month["rows"]] == ["Loot", "Some of each"] and [row[0] for row in always["rows"]] == ["Old loot", "Loot", "Some of each"]
loot, some = month["rows"]
assert loot[1:4] == (2, 4, 4000.0) and close(loot[4], 400 + 50) and close(loot[5], 3550)
assert some[2:4] == (20, 400.0) and close(some[4], 40), "only the twenty"
assert close(month["sold_for"], 4400) and close(month["fees"], 440 + 50 + 25) and close(month["kept"], 4400 - 515), "with the fee for what is up and hasn't sold"
assert close(always["kept"], month["kept"] + 8100)

print("2. The two halves come to everything")
items = report.get_profit_by_item(report.range_cutoff("30d"))
paid = report.get_total_sales_tax(report.range_cutoff("30d")) + report.get_total_broker_fees(report.range_cutoff("30d"))
assert close(sum(row[3] + row[4] for row in items) + month["fees"], paid), (items, month, paid)
for days in ("7d", "30d", "all"):
    since = report.range_cutoff(days)
    assert close(sum(b["found"] for b in report.get_profit_timeseries(since)), report.get_found_sales(since)["kept"]), "the line under it adds up to it"
nothing = report.get_found_sales("2999-01-01T00:00:00Z")
assert nothing == {"rows": [], "sold_for": 0, "fees": 0, "kept": 0}, nothing

print("3. The page")
flaskapp.app.config["TESTING"] = True
flaskapp.get_or_refresh_character_data = flaskapp.refresh_in_background = lambda *a, **k: None
client = flaskapp.app.test_client()
flat = lambda url: " ".join(client.get(url).get_data(as_text=True).split())
html = flat("/?profit_range=30d")
card = html.split("<small>Loot and finds</small>")[1].split("</div>")[0]
assert ">3,885</strong>" in card and "It is not in the net" in card and "<svg" in card
assert "You kept <strong>3,885</strong> of <strong>4,400</strong>" in html and "Old loot" not in html, "the same range as the rest"
adds_up = re.findall(r"<tr><td>([^<]+)</td><td[^>]*>([^<]+)</td></tr>", html.split('class="adds-up"')[1].split("</table>")[0])
figure = {name: float(value.replace(",", "")) for name, value in adds_up}
assert close(figure["Both together, if those cost you nothing"], figure["Total (after broker fees)"] + 3885)
assert "Old loot" in flat("/") and "What you sold at any time without ever buying" in flat("/")
conn.execute("DELETE FROM unmatched_sales")
conn.commit()
html = flat("/")
assert 'data-pane="unmatched"' not in html and "Both together" not in html
print("\nALL CASES PASSED")
