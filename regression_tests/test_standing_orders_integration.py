"""
The five steps meeting each other -- QA pass, 2026-11-02.

The maintainer: "Can you go through and do QA and Testing... make sure everything
is working as expected with the last few issues we have ran into."

Every piece built over steps 2-5 has its own test and passes it. What
none of them cover is the SEAMS -- the combinations a real page actually
contains, where one feature's "no data" meets another's arithmetic. Most
of the faults this session lived exactly there: a missing region_id, a
cap that disagreed with the filter it fed, a verdict line that only ever
printed on failure.

So this builds ONE My Orders page carrying every awkward combination at
once and asserts the page survives all of them with no figure invented:

  * a sell order with cost basis, history and reprice log  -> full answer
  * a sell order with no cost basis                        -> named reason
  * a sell order with no market history                    -> named reason
  * a buy order                                            -> capital only
  * an order whose item has never been repriced            -> no drag
  * an expiring order and an underwater one together
"""
import contextlib
import io
import tempfile
import time
from datetime import datetime, timedelta, timezone

import test_support
test_support.install_stubs()
test_support.block_location_lookups()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA, FORGE, CHAR = 60003760, 10000002, 1001
FULL, NO_BASIS, NO_HIST, BUY_SIDE, NEVER_REPRICED = 2601, 2602, 2603, 2604, 2605

NAMES = {FULL: "Complete Widget", NO_BASIS: "Unbought Widget",
         NO_HIST: "Untraded Widget", BUY_SIDE: "Bid Widget",
         NEVER_REPRICED: "Untouched Widget"}

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, "
             "added_at) VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
for type_id, name in NAMES.items():
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))

now = datetime.now(timezone.utc)
# History for everything except NO_HIST, so "no history" is a real
# distinction rather than a property of the whole fixture.
for day in range(30):
    date = (now - timedelta(days=day + 1)).strftime("%Y-%m-%d")
    for type_id in (FULL, NO_BASIS, BUY_SIDE, NEVER_REPRICED):
        conn.execute(
            "INSERT INTO market_history (region_id, type_id, date, average_price, "
            "highest_price, lowest_price, order_count, volume) VALUES (?,?,?,?,?,?,?,?)",
            (FORGE, type_id, date, 1000.0, 1050.0, 950.0, 20, 400))
for type_id in (FULL, NO_BASIS, BUY_SIDE, NEVER_REPRICED):
    conn.execute("INSERT INTO market_history_sync (region_id, type_id, fetched_at) "
                 "VALUES (?,?,?)", (FORGE, type_id, time.time()))

# Twenty old orders for something else, each up for ten days and moved every day, are
# enough to say what any order of his will take.
stamp = lambda days: (now - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
for order_id in range(2000, 2020):
    for day in range(11):
        conn.execute("INSERT INTO order_change_log (order_id, type_id, detected_at, old_price, new_price, old_volume_remain, "
                     "new_volume_remain, old_issued, new_issued, is_buy_order) VALUES (?,?,?,?,?,100,100,?,?,0)",
                     (order_id, NO_HIST, stamp(40 - day), 1201.0 - day if day else None, 1200.0 - day,
                      stamp(41 - day) if day else None, stamp(40 - day)))

stamp_now = now.strftime("%Y-%m-%dT%H:%M:%SZ")
orders = [
    (3001, FULL, 0, 1200.0, 200, 90),
    (3002, NO_BASIS, 0, 1200.0, 200, 90),
    (3003, NO_HIST, 0, 1200.0, 200, 90),
    (3004, BUY_SIDE, 1, 900.0, 300, 90),
    (3005, NEVER_REPRICED, 0, 1200.0, 200, 3),      # lapses in ~2 days
]
for order_id, type_id, is_buy, price, volume, duration in orders:
    issued = (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        "INSERT INTO character_orders (order_id, type_id, is_buy_order, price, "
        "volume_remain, issued, duration, location_id, region_id) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (order_id, type_id, is_buy, price, volume, issued, duration, JITA, FORGE))
conn.commit()
conn.close()

import undercut_check
import report
import arbitrage_calculator

undercut_check.get_order_book_for_check = lambda region_id, type_id: None
# FULL and NEVER_REPRICED have a cost basis; NO_BASIS deliberately does
# not. NEVER_REPRICED is priced UNDER its cost, so the underwater path
# runs alongside everything else.
report.get_cost_basis_by_type = lambda: {FULL: 1000.0, NO_HIST: 1000.0,
                                         NEVER_REPRICED: 2000.0}
report.get_breakeven_by_type = lambda listed_only=False: {NEVER_REPRICED: 2100.0}
arbitrage_calculator.get_relist_discount = lambda character_id=None: (0.5, "test")
arbitrage_calculator.get_broker_fee_rate_for = lambda location_id=None, skill_broker_rate=None: {
    "rate": 0.02, "source": "test", "owner_rate": None, "surcharge": 0.0}

print("=" * 72)
print("1. Every combination lands on the page, none of them invented")
print("=" * 72)

statuses = undercut_check.get_order_statuses()
by_name = {s["name"]: s for s in statuses}
assert len(statuses) == 5, [s["name"] for s in statuses]

full = by_name["Complete Widget"]["standing"]
assert full["return_per_day"] is not None, full
assert full["reprice_drag"]["expected"] == 2, ("two and a half days to sell, at one a day", full)
print(f"   complete  -> {full['return_per_day'] * 100:.3f}%/day after "
      f"~{full['reprice_drag']['expected']:.0f} reprices")

no_basis = by_name["Unbought Widget"]["standing"]
assert no_basis["return_per_day"] is None and "cost basis" in no_basis["reason"], no_basis
print(f"   no basis  -> \"{no_basis['reason']}\"")

no_hist = by_name["Untraded Widget"]["standing"]
assert no_hist["return_per_day"] is None, no_hist
assert "history" in no_hist["reason"], no_hist
# It HAS a cost basis, so capital is knowable even though the rate isn't.
assert no_hist["capital_locked"], (
    "a missing fill time must not take the capital figure with it -- they "
    "are separate facts", no_hist)
print(f"   no history-> \"{no_hist['reason']}\", capital still "
      f"{no_hist['capital_locked']:,.0f}")

bid = by_name["Bid Widget"]["standing"]
assert bid["capital_locked"] == 900.0 * 300, bid
assert bid["return_per_day"] is None and "buy side" in bid["reason"], bid
print(f"   buy order -> {bid['capital_locked']:,.0f} committed, no return claimed")

untouched = by_name["Untouched Widget"]["standing"]
assert untouched["reprice_drag"]["expected"] == full["reprice_drag"]["expected"], (
    "an item he has never repriced goes by the same orders as the others", untouched["reprice_drag"])

print("=" * 72)
print("1b. Two missing inputs are BOTH named, not just the first")
print("=" * 72)

# Reporting one of two means fixing it changes nothing and the page
# still will not say why -- the same half-answer that made a recovered
# corp-sync failure read as a broken feature.
import standing_orders
both = standing_orders.order_economics(
    {"type_id": NO_HIST, "region_id": FORGE, "location_id": JITA,
     "is_buy_order": False, "my_price": 1200.0, "volume_remain": 200},
    cost_basis_by_type={}, share=0.2)
assert "history" in both["reason"] and "cost basis" in both["reason"], (
    "an item missing BOTH its history and its cost basis has to say so -- "
    "naming one sends you to fix half the problem", both["reason"])
print(f"   \"{both['reason']}\"")

print("=" * 72)
print("2. Age, expiry and underwater all coexist with the above")
print("=" * 72)

assert by_name["Untouched Widget"]["expiring_soon"] is True, (
    "a 3-day order issued yesterday lapses within the window",
    by_name["Untouched Widget"].get("days_left"))
assert by_name["Untouched Widget"]["under_breakeven"] is True, (
    "priced 1,200 against a 2,100 floor", by_name["Untouched Widget"])
assert statuses[0]["name"] == "Untouched Widget", (
    "underwater orders sort to the top, and adding four more columns must "
    "not have disturbed that", [s["name"] for s in statuses])
print("   expiring + underwater on one row, and it still sorts first")

print("=" * 72)
print("3. The page renders all five without a 500")
print("=" * 72)

import station_trading as st
st.peek_full_hub_caches = lambda: None
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0,
                                   "ttl_seconds": 300}
import app as flaskapp
import app_routes.settings_and_orders  # noqa: F401
import app_routes.character_data as cd
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
cd.top_up_sales_figures = lambda: None      # asks EVE, in the background
cd.get_or_refresh_character_data = lambda *a, **k: None
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()
resp = client.get("/orders")
assert resp.status_code == 200, resp.status_code
flat = " ".join(resp.get_data(as_text=True).split())

for name in NAMES.values():
    assert name in flat, (name, "missing from the rendered page")
assert "no cost basis on record" in flat, flat[flat.find("Unbought"):][:400]
assert "no market history" in flat, flat[flat.find("Untraded"):][:400]
assert "after ~" in flat, "the reprice count has to show for the measured item"
assert "ISK tied up" in flat and "Tied up" in flat
print("   all five rows render, each with its own answer or its own reason")

print("=" * 72)
print("4. The digest reads the same page without re-deriving any of it")
print("=" * 72)

import digest
built = digest.build_digest()
assert built["orders_seen"] == 5, built
assert {s["name"] for s in built["expiring"]} == {"Untouched Widget"}, built["expiring"]
assert {s["name"] for s in built["underwater"]} == {"Untouched Widget"}, built["underwater"]
assert not built["errors"], built["errors"]
text = digest.format_digest(built)
assert "Untouched Widget" in text
assert "Expiring soon" in text and "Below your floor" in text
print("   digest sections agree with the page they were built from")

print("=" * 72)
print("5. Realized return coexists with all of it on the Overview")
print("=" * 72)

resp = client.get("/")
assert resp.status_code == 200, resp.status_code
overview = " ".join(resp.get_data(as_text=True).split())
assert "Realized Return per Day" in overview
assert "No closed flips in this window" in overview, (
    "with no flips at all the table has to say so rather than vanish or "
    "show a zero", overview[overview.find("Realized Return"):][:500])
print("   Overview renders, and an empty realized table says it is empty")

print()
print("ALL CASES PASSED")
