"""
the maintainer, 2026-12-23: "If a structure says it's fee you should assume that is
correct, but leave me the option to change it if needed".

So a player structure's broker rate comes from, in order: what he typed in
Settings, what EVE really charged him (test_charged_broker_rates.py), the
rate in the structure's own name, his NPC-station rate.

The names below are real ones from his database.
"""
import re
import time

import requests

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import db
import arbitrage_calculator as arb
import market_universe as mu

print("=" * 72)
print("1. Which names give a rate")
print("=" * 72)
for name, percent in (
        ("Botane - Cheapest Market BE SMART 0.3%", 0.3),
        ("Frarn - FUEGO Market - Lowest Tax - 0.2%", 0.2),
        ("Hek - UPDATED 0.3% CHEAPEST MARKET", 0.3),
        ("Perimeter - 0.0% Neutral States Market HQ", 0.0),
        ("Rasile - Camino 0.2% Stellar Market Hub", 0.2),
        ("X - Market 0,25 % fee", 0.25),
        ("X - Market .5%", 0.5),
        ("X - 1% market, still 1%", 1.0),
        ("Perimeter - repro rig 1%TAX", None),          # what refining costs
        ("Botane - IChooseYou Market and Industry", None),
        ("X - Market 0.3% Repro 1%", None),              # which one?
        ("X - 100% Market", None),
        ("X - Market 5% off Jita", None),
        ("X - Market 50%", None),                        # nobody advertises that
        ("Structure #1055290139938 (no access)", None),
        ("", None), (None, None)):
    found = arb.broker_rate_in_name(name)
    assert (found is None) == (percent is None), (name, found)
    assert found is None or abs(found * 100 - percent) < 1e-9, (name, found)
print("   five real rates read, and a refining tax, a sale and a guess left alone")

print("=" * 72)
print("2. His own figure, then the name, then his NPC rate")
print("=" * 72)
BOTANE, PLAIN, STATION = 1044961079041, 1025824394754, 60011866
conn = db.get_connection()
for location, name, structure in ((BOTANE, "Botane - Cheapest Market BE SMART 0.3%", 1),
                                  (PLAIN, "Botane - IChooseYou Market and Industry", 1),
                                  (STATION, "Dodixie IX - 0.3% Assembly Plant", 0)):
    conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure, last_attempted_at) "
                 "VALUES (?, ?, 30002661, ?, ?)", (location, name, structure, time.time()))
conn.execute("INSERT INTO items (type_id, name) VALUES (34, 'Tritanium')")
for order, location in ((1, BOTANE), (2, PLAIN)):
    conn.execute("INSERT INTO character_orders (order_id, type_id, is_buy_order, price, location_id, region_id, "
                 "volume_remain, issued, duration) VALUES (?, 34, 1, 5.0, ?, 10000032, 100, '2026-12-20T00:00:00Z', 90)",
                 (order, location))
conn.commit()
conn.close()


def rate(location):
    return round(arb.get_broker_fee_rate_for(location, skill_broker_rate=0.015)["rate"], 6)


assert (rate(BOTANE), rate(PLAIN), rate(STATION), rate(None)) == (0.008, 0.015, 0.015, 0.015), (
    "0.3% in the name and the 0.5% EVE adds; no rate in the name; an NPC station's fee is never in its name")
db.set_market_venue(BOTANE, 0.01)
assert rate(BOTANE) == 0.015, "1% typed in Settings, and the 0.5%"
db.set_market_venue(BOTANE, 0.0)
assert rate(BOTANE) == 0.005, "0 typed in Settings is a rate, not nothing"
db.delete_market_venue(BOTANE)
assert rate(BOTANE) == 0.008
print("   0.8% by its name, whatever he types instead, and back again when he clears it")

print("=" * 72)
print("3. In Settings")
print("=" * 72)
import app as flaskapp
import app_routes.character_data as cd

flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()


def row(location):
    """What is in the box, what he pays, and why."""
    html = " ".join(client.get("/settings").get_data(as_text=True).split())
    line = next(tr for tr in html.split("<tr>") if f'form="venue-{location}"' in tr)
    return (re.search(r'name="broker_fee_pct" [^>]*value="([^"]*)"', line)[1],
            re.search(r"<td>([\d.]+%)</td>", line)[1], re.search(r'why">([^<]*)<', line)[1].strip())


def save(location, typed, note=""):
    return client.post("/settings/market_venue", follow_redirects=True, data={
        "location_id": location, "broker_fee_pct": typed, "note": note}).get_data(as_text=True)


assert row(BOTANE) == ("0.3", "0.8%", "From its name"), row(BOTANE)
assert row(PLAIN)[0] == "" and row(PLAIN)[2].startswith("No rate known"), row(PLAIN)
save(BOTANE, "0.3")
assert db.get_market_venue(BOTANE) is None, "saving the name's own rate must not pin it there"
save(BOTANE, "0,4%")
assert row(BOTANE) == ("0.4", "0.9%", "Its name says 0.3%"), row(BOTANE)
for nonsense in ("cheap", "-1"):
    said = save(BOTANE, nonsense)
    assert "Nothing was changed" in said, nonsense
    assert row(BOTANE)[0] == "0.4", nonsense
save(BOTANE, "")
assert row(BOTANE) == ("0.3", "0.8%", "From its name"), row(BOTANE)
save(BOTANE, "0.3", note="asked the owner")
assert db.get_market_venue(BOTANE) == {"broker_fee_rate": 0.003, "note": "asked the owner"}
save(BOTANE, "")
print("   shows where the rate is from, takes his, says what the name says, and clears")

print("=" * 72)
print("4. The owner changes the rate, and the name with it")
print("=" * 72)
asked, answer = [], {}


def structure_info(location, token, timeout=10):
    asked.append(location)
    if isinstance(answer[location], Exception):
        raise answer[location]
    return {"name": answer[location], "solar_system_id": 30002661}


def refused(status):
    error = requests.exceptions.HTTPError(str(status))
    error.response = type("Reply", (), {"status_code": status})()
    return error


def read_long_ago():
    conn = db.get_connection()
    conn.execute("UPDATE stations SET last_attempted_at = ?", (time.time() - 25 * 3600,))
    conn.commit()
    conn.close()


mu._fetch_structure_info = structure_info
conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, is_structure) VALUES (1022167642188, 'Amamake - 1% Market', 1)")
conn.commit()
conn.close()
mu.reread_structure_names("token")
assert asked == [], "a name read today isn't asked for again"
answer.update({BOTANE: "Botane - Cheapest Market 0.4%", PLAIN: refused(403)})
read_long_ago()
mu.reread_structure_names("token")
assert sorted(asked) == sorted([BOTANE, PLAIN]), ("only the structures with his orders in them", asked)
assert rate(BOTANE) == 0.009, "the new rate, without him doing anything"
assert mu.known_structure_name(PLAIN) == "Botane - IChooseYou Market and Industry", "refused: the old name stays"
asked.clear()
mu.reread_structure_names("token")
assert asked == [], "once a day, refused or not"

read_long_ago()
answer[BOTANE] = answer[PLAIN] = requests.exceptions.ConnectionError("down")
flaskapp.sync_character_orders = lambda *a, **k: None
flaskapp.fetch_wallet_transactions = flaskapp.fetch_wallet_journal = lambda *a, **k: []
cd._refresh_trading_data(1001, "token")
assert len(asked) == 1 and rate(BOTANE) == 0.009, ("down: nothing lost, and no point asking for the rest", asked)
answer.update({BOTANE: "Botane - Cheapest Market", PLAIN: "Botane - Now 1% Market"})
cd._refresh_trading_data(1001, "token")
assert (rate(BOTANE), rate(PLAIN)) == (0.015, 0.015), "tried again at the next refresh; 1% and 0.5%, and no rate at all"
assert arb.get_broker_fee_rate_for(PLAIN, 0.02)["owner_rate"] == 0.01
print("   read again once a day in the background; a refusal or an outage keeps the old name")

print("\nALL CASES PASSED")
