"""
Alerts worth waking up for -- step 4, 2026-10-30.

Two reasons the undercut alert should stay quiet, and they are different
claims about the same event:

  * The undercut is trivial. Somebody went 0.01 ISK under. The alert
    fired on that before today, and the maintainer's own objection to chasing it
    is the cost: "the cost of reposting orders will add up pretty
    quick." Defending a hundredth of an ISK costs a real broker fee.

  * You cannot profitably follow. Beating them would put the price under
    your own breakeven. Letting the stock sit is a decision, not an
    emergency, and a ping that doesn't distinguish the two reads as a
    call to action either way.

CASE 4 IS THE ONE THAT MATTERS MOST. Every suppression is counted and
reported. A channel that is quiet because nothing is happening and one
that is quiet because the thresholds are wrong are indistinguishable
otherwise -- and the second kind of quiet is the expensive one.
"""
import tempfile

import test_support
test_support.install_stubs()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA, FORGE, TRIT = 60003760, 10000002, 34

conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (?, 'Tritanium')", (TRIT,))
conn.execute(
    "INSERT INTO character_orders (order_id, type_id, is_buy_order, price, "
    "volume_remain, issued, location_id, region_id, last_alerted_price) "
    "VALUES (1, ?, 0, 100.0, 500, '2026-01-01T00:00:00Z', ?, ?, NULL)",
    (TRIT, JITA, FORGE))
conn.commit()
conn.close()

import undercut_check
import report

_book = []
undercut_check.get_order_book_for_check = lambda region_id, type_id: _book
# The floor is the other half of the rule; set it per case.
_breakeven = {}
report.get_breakeven_by_type = lambda listed_only=False: dict(_breakeven)


def competitor_at(price):
    global _book
    _book = [{"order_id": 999, "location_id": JITA, "is_buy_order": False,
              "price": price}]


def reset_marker():
    conn = db.get_connection()
    conn.execute("UPDATE character_orders SET last_alerted_price = NULL")
    conn.commit()
    conn.close()


print("=" * 72)
print("1. A 0.01 ISK undercut is not news")
print("=" * 72)

db.set_undercut_tolerance_pct(0.5)
competitor_at(99.99)                     # 0.01% under
reset_marker()
found = undercut_check.find_undercuts()
assert found == [], (
    "someone shaving a hundredth of an ISK is not worth a relist fee to "
    "answer, and it used to fire an alert", found)
assert undercut_check.LAST_SUPPRESSED["below_tolerance"] == 1, (
    undercut_check.LAST_SUPPRESSED)
print("   99.99 vs 100.00 -> silent, counted as below_tolerance")

competitor_at(99.0)                      # 1% under, over the 0.5% bar
reset_marker()
found = undercut_check.find_undercuts()
assert len(found) == 1, found
assert abs(found[0]["undercut_pct"] - 1.0) < 0.01, found
print(f"   99.00 vs 100.00 -> alerts, {found[0]['undercut_pct']:.1f}% under")

print("=" * 72)
print("2. The tolerance is a PERCENTAGE, not an ISK gap")
print("=" * 72)

# The same 1.00 ISK gap, on an order a thousand times the price. An ISK
# threshold would treat these as the same event; they are not.
conn = db.get_connection()
conn.execute("UPDATE character_orders SET price = 100000.0 WHERE order_id = 1")
conn.commit()
conn.close()
competitor_at(99_999.0)                  # 0.001% under
reset_marker()
assert undercut_check.find_undercuts() == [], (
    "1 ISK off a 100k order is noise; 1 ISK off a 100 ISK order is 1%")
print("   1 ISK under 100,000 -> silent (0.001%)")
conn = db.get_connection()
conn.execute("UPDATE character_orders SET price = 100.0 WHERE order_id = 1")
conn.commit()
conn.close()

print("=" * 72)
print("3. You can't follow below your own floor")
print("=" * 72)

_breakeven = {TRIT: 95.0}
competitor_at(90.0)                      # 10% under, but following lands at 89.99
reset_marker()
found = undercut_check.find_undercuts()
assert found == [], (
    "following to 89.99 is under the 95.00 floor -- that is a decision to "
    "take a loss, not an emergency to be pinged about", found)
assert undercut_check.LAST_SUPPRESSED["under_floor"] == 1, undercut_check.LAST_SUPPRESSED
print("   competitor 90.00, floor 95.00 -> silent, counted as under_floor")

# Not marked as handled: the undercut is real and unanswered, so if the
# floor later drops it has to alert then.
conn = db.get_connection()
marker = conn.execute(
    "SELECT last_alerted_price FROM character_orders WHERE order_id = 1").fetchone()[0]
conn.close()
assert marker is None, (
    "suppressing an alert must not record it as already alerted -- the "
    "undercut is still there and still unanswered", marker)
print("   ...and not silently marked as handled")

_breakeven = {TRIT: 80.0}
found = undercut_check.find_undercuts()
assert len(found) == 1, found
assert found[0]["can_follow"] is True and abs(found[0]["follow_price"] - 89.99) < 0.01, found
print(f"   same undercut, floor 80.00 -> alerts, can follow to "
      f"{found[0]['follow_price']:.2f}")

print("=" * 72)
print("4. Suppressions are counted and said out loud")
print("=" * 72)

sent = {}
undercut_check.requests = type("R", (), {
    "post": staticmethod(lambda url, json, **kw: sent.update(json) or type(
        "Resp", (), {"status_code": 204, "text": ""})())})()
undercut_check.DISCORD_WEBHOOK_URL = "https://example.invalid/hook"

undercut_check.LAST_SUPPRESSED = {"below_tolerance": 3, "under_floor": 2}
undercut_check.send_discord_alert([{
    "type_id": TRIT, "is_buy_order": False, "my_price": 100.0,
    "competing_price": 90.0, "undercut_pct": 10.0, "breakeven": 95.0,
    "follow_price": 89.99, "can_follow": False}])
message = sent.get("content", "")
assert "10.0% under" in message, message
assert "can't follow" in message, (
    "the alert has to say whether following is even possible, or the "
    "decision gets worked out at whatever hour it arrives", message)
assert "3 too small to matter" in message and "2 unfollowable" in message, (
    "a channel quiet because nothing is happening and one quiet because the "
    "thresholds are wrong look identical without this line", message)
print("   " + message.replace("\n", "\n   "))

print("=" * 72)
print("5. Tolerance 0 restores the old every-undercut behaviour")
print("=" * 72)

db.set_undercut_tolerance_pct(0)
_breakeven = {}
competitor_at(99.99)
reset_marker()
assert len(undercut_check.find_undercuts()) == 1, (
    "zero has to remain reachable -- it is the old behaviour and somebody "
    "may want it")
print("   0% tolerance -> every undercut alerts again")

for bad in (-5, 999):
    db.set_undercut_tolerance_pct(bad)
    assert 0.0 <= db.get_undercut_tolerance_pct() <= 50.0, db.get_undercut_tolerance_pct()
print("   and the setting is clamped to a sane range")

print("=" * 72)
print("6. Both knobs are reachable from the Settings page")
print("=" * 72)

import station_trading as st
st.peek_full_hub_caches = lambda: None
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0,
                                   "ttl_seconds": 300}
import app as flaskapp
import app_routes.settings_and_orders  # noqa: F401
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()

db.set_undercut_tolerance_pct(2.5)
db.set_alert_respect_floor(True)
page = " ".join(client.get("/settings").get_data(as_text=True).split())
assert 'name="undercut_tolerance_pct"' in page, "the tolerance has to be editable"
assert 'value="2.5"' in page, page[page.find("undercut_tolerance"):][:300]
assert 'name="alert_respect_floor"' in page and "checked" in page, page[
    page.find("alert_respect_floor"):][:300]
print("   both render, pre-filled with what is saved")

# A form that doesn't carry these fields must not quietly reset them --
# the rest of the Settings form predates them.
saved = client.post("/settings", data={
    "hauler_base_fee": "1000000", "hauler_collateral_pct": "1",
    "hauler_max_cargo_m3": "60000", "facility_tax_rate_pct": "1",
    "scc_surcharge_rate_pct": "0.5", "sales_tax_rate_pct": "7.5",
    "broker_fee_rate_pct": "3", "default_hub": "Jita"})
assert saved.status_code in (301, 302), saved.status_code
assert db.get_undercut_tolerance_pct() == 2.5, (
    "a submit that never showed these fields must leave them alone, not "
    "reset them to a blank", db.get_undercut_tolerance_pct())
assert db.get_alert_respect_floor() is True, db.get_alert_respect_floor()
print("   a partial submit leaves them untouched")

print()
print("ALL CASES PASSED")
