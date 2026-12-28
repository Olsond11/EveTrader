"""
How old an order is, and how long it has left.

The maintainer, 2026-10-30, opening the standing-order work: "ESI gives you
`issued` and `duration` on every order, so you can store expires_at =
issued + duration and show age and days left... Flag anything expiring
within a couple of days."

Step 1 of his sketch. It matters more for standing orders than it ever
did for flipping: an order quietly lapsing is capital that stopped
working with nothing going wrong -- no fill, no undercut, no alert, just
a line that is no longer on the market.

`duration` was in every ESI orders payload and thrown away, which is why
none of this was computable before.

WHAT THIS HOLDS

  * `issued` is NOT the creation date -- ESI resets it on every
    modification, which the maintainer's own change log settled within the hour of
    shipping this: 998 of 998 logged reprices also moved it. So the
    column reports how long an order has really been UP (from the
    earliest issue date ever recorded, as a lower bound) alongside how
    long the current PRICE has stood.
  * expires_at is DERIVED from issued + duration, never stored, so it
    can't drift from its own inputs -- and because issued resets, an
    order's life genuinely restarts when you reprice it.
  * An order with no duration on record reports None rather than a
    guess. Those are precisely the oldest orders -- synced before the
    column existed -- so a confident wrong date would land on the ones
    nearest the end.
  * "Expiring soon" is a flag the page can colour, not a sentence the
    reader has to work out from a date.
"""
import tempfile
import time
from datetime import datetime, timedelta, timezone

import test_support
test_support.install_stubs()
# No ESI from the suite -- see test_support.block_location_lookups.
test_support.block_location_lookups()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA, FORGE, CHAR = 60003760, 10000002, 1001
FRESH, ENDING, LAPSED, UNKNOWN = 6001, 6002, 6003, 6004

conn = db.get_connection()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
conn.execute("INSERT INTO items (type_id, name) VALUES (34, 'Tritanium')")


def iso(days_ago):
    return (datetime.now(timezone.utc)
            - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


# issued N days ago, running for D days.
ORDERS = [
    (FRESH, iso(3), 90),     # 3 days old, 87 left
    (ENDING, iso(89), 90),   # 89 days old, 1 left -- the one to flag
    (LAPSED, iso(95), 90),   # already past its end
    (UNKNOWN, iso(40), None),  # synced before duration was captured
]
for order_id, issued, duration in ORDERS:
    conn.execute(
        "INSERT INTO character_orders (order_id, type_id, is_buy_order, price, "
        "volume_remain, issued, duration, location_id, region_id) "
        "VALUES (?, 34, 0, 5.0, 100, ?, ?, ?, ?)",
        (order_id, issued, duration, JITA, FORGE))
conn.commit()
conn.close()

import undercut_check

print("=" * 72)
print("1. Age and time left, derived from issued + duration")
print("=" * 72)

statuses = [{"order_id": order_id, "issued": issued, "duration": duration}
            for order_id, issued, duration in ORDERS]
undercut_check._attach_order_age(statuses)
by_id = {s["order_id"]: s for s in statuses}

fresh = by_id[FRESH]
assert abs(fresh["on_market_days"] - 3) < 0.1, fresh
assert abs(fresh["repriced_days_ago"] - 3) < 0.1, (
    "never repriced, so the two dates agree", fresh)
assert abs(fresh["days_left"] - 87) < 0.1, fresh
assert fresh["expiring_soon"] is False, fresh
assert fresh["expires_at"], fresh
print(f"   fresh order : on market {fresh['on_market_days']:.0f}d, "
      f"{fresh['days_left']:.0f}d left")

# The derivation has to agree with its own inputs -- that is the whole
# reason expires_at isn't a stored column.
issued_at = datetime.fromisoformat(fresh["issued"].replace("Z", "+00:00"))
expected = issued_at + timedelta(days=fresh["duration"])
assert fresh["expires_at"][:16] == expected.isoformat()[:16], (
    fresh["expires_at"], expected.isoformat())
print(f"   expires_at == issued + duration ({fresh['duration']}d)")

print("=" * 72)
print("2. The one about to lapse is flagged; the healthy one isn't")
print("=" * 72)

ending = by_id[ENDING]
assert abs(ending["days_left"] - 1) < 0.1, ending
assert ending["expiring_soon"] is True, (
    "an order a day from lapsing is the whole point of the flag", ending)
assert undercut_check.EXPIRING_SOON_DAYS == 2, (
    "the maintainer asked for 'within a couple of days'", undercut_check.EXPIRING_SOON_DAYS)
print(f"   ending order: {ending['days_left']:.0f}d left -> flagged")
print(f"   fresh order : {fresh['days_left']:.0f}d left -> not flagged")

lapsed = by_id[LAPSED]
assert lapsed["days_left"] < 0, lapsed
assert lapsed["expiring_soon"] is True, lapsed
print(f"   lapsed order: {lapsed['days_left']:.0f}d (negative = already gone)")

print("=" * 72)
print("3. No duration on record -> no expiry claimed")
print("=" * 72)

unknown = by_id[UNKNOWN]
assert abs(unknown["on_market_days"] - 40) < 0.1, (
    "time on market only needs `issued`, so it still works", unknown)
assert unknown["expires_at"] is None and unknown["days_left"] is None, (
    "with no duration there is no knowable expiry. Guessing the usual 90 days "
    "would put a confident wrong date on exactly the oldest orders -- the ones "
    "nearest the end, where being wrong costs most", unknown)
assert unknown["expiring_soon"] is False, (
    "and it must not be flagged on the strength of a date it doesn't have",
    unknown)
print(f"   unknown duration: on market {unknown['on_market_days']:.0f}d, "
      "expiry None, not flagged")

print("=" * 72)
print("3b. A REPRICED order: on-market and last-touched diverge")
print("=" * 72)

# The case the first version of this feature got wrong. ESI resets
# `issued` on modification, so an order up for 30 days and repriced
# yesterday reports issued = yesterday. Printed as "age", that is a
# month of capital commitment reported as one day.
#
# The maintainer's own data settled the mechanic: 998 of 998 logged reprices moved
# `issued` (diagnose_blueprint.py --orders). order_change_log's earliest
# old_issued is the only surviving record of when the order really went
# up.
REPRICED = 6005
conn = db.get_connection()
conn.execute(
    "INSERT INTO character_orders (order_id, type_id, is_buy_order, price, "
    "volume_remain, issued, duration, location_id, region_id) "
    "VALUES (?, 34, 0, 5.0, 100, ?, 90, ?, ?)", (REPRICED, iso(1), JITA, FORGE))
# Two logged reprices: the oldest remembers the original issue date.
for detected, old_issued, new_issued in [
        (iso(20), iso(30), iso(20)),
        (iso(1), iso(20), iso(1))]:
    conn.execute(
        "INSERT INTO order_change_log (order_id, type_id, detected_at, old_price, "
        "new_price, old_issued, new_issued, is_buy_order) "
        "VALUES (?, 34, ?, 5.5, 5.0, ?, ?, 0)",
        (REPRICED, detected, old_issued, new_issued))
conn.commit()
conn.close()

repriced = [{"order_id": REPRICED, "issued": iso(1), "duration": 90}]
undercut_check._attach_order_age(repriced)
repriced = repriced[0]

assert abs(repriced["repriced_days_ago"] - 1) < 0.1, (
    "last touched yesterday -- that part was never wrong", repriced)
assert abs(repriced["on_market_days"] - 30) < 0.1, (
    "it has been up for a MONTH. Reading `issued` as the creation date "
    "reports one day, which is the error this case exists to catch",
    repriced)
assert repriced["on_market_days"] > repriced["repriced_days_ago"] * 10, repriced
print(f"   on market {repriced['on_market_days']:.0f}d, "
      f"repriced {repriced['repriced_days_ago']:.0f}d ago")

# And expiry really does restart from the reprice -- 90 days from
# yesterday, not from when it first went up.
assert abs(repriced["days_left"] - 89) < 0.1, (
    "repricing resets the order's clock, so its life restarts", repriced)
print(f"   {repriced['days_left']:.0f}d left (the clock restarted on the reprice)")

print("=" * 72)
print("4. ESI's duration is stored in the first place")
print("=" * 72)

# The WHOLE payload, not just the new order: store_character_orders
# prunes anything ESI didn't return, so syncing one order here would
# delete the four above and leave case 5 rendering an empty table. (It
# did exactly that on the first run of this test.)
payload = [{"order_id": order_id, "type_id": 34, "is_buy_order": False,
            "price": 5.0, "volume_remain": 100, "issued": issued,
            "duration": duration, "location_id": JITA, "region_id": FORGE}
           for order_id, issued, duration in ORDERS]
payload.append({
    "order_id": 7001, "type_id": 34, "is_buy_order": False, "price": 6.0,
    "volume_remain": 50, "issued": iso(1), "duration": 30,
    "location_id": JITA, "region_id": FORGE,
})
undercut_check.store_character_orders(payload)
conn = db.get_connection()
stored = conn.execute("SELECT duration FROM character_orders WHERE order_id = 7001"
                      ).fetchone()[0]
conn.close()
assert stored == 30, (
    "duration arrives in every orders payload and was being dropped on the "
    "floor -- without it stored, nothing downstream can know when an order "
    "ends", stored)
print("   a synced order keeps its 30-day duration")

print("=" * 72)
print("5. It reaches the My Orders page")
print("=" * 72)

import station_trading as st
st.peek_full_hub_caches = lambda: None
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0,
                                   "ttl_seconds": 300}
undercut_check.get_order_book_for_check = lambda region_id, type_id: None

import app as flaskapp                  # before app_routes: they import `app`
import app_routes.settings_and_orders   # noqa: F401
import app_routes.character_data as cd
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
cd.top_up_sales_figures = lambda: None      # asks EVE, in the background
cd.get_or_refresh_character_data = lambda *a, **k: None
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()

flat = " ".join(client.get("/orders").get_data(as_text=True).split())
# Shown in the strip under the list for the selected order, not in a
# column of its own (2026-12-22).
assert "on market" in flat, flat[flat.find("Tritanium"):][:300]
assert "87d left" in flat, (
    "the healthy order's remaining life has to be on the page",
    flat[flat.find("Tritanium"):][:400])
assert "1d left" in flat, flat[flat.find("Tritanium"):][:400]
assert "expiry unknown" in flat, (
    "and the one with no duration says so, rather than showing a blank where a "
    "date should be", flat[flat.find("Tritanium"):][:600])
print("   the table shows age, days left, and 'expiry unknown' where it applies")

print()
print("ALL CASES PASSED")
