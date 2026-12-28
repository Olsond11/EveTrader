"""
the maintainer, 2026-12-23. The app said a sell order at Dodixie costs him 1.5%. His
wallet said 1.155%, and 1.150% from the 19th: his standings, which the app
can't see. In a player structure his fee came out too LOW instead: EVE
charges the owner's share and the SCC's as two journal entries, and the app
threw the second one away. Told both: "Yes, please correct those".

1. The rate is worked out from what was charged, and noise is left out.
2. Which rate is believed.
3. Every page uses the one of the station the order goes up at.
4. The SCC's share counts as a broker fee.
"""
import datetime
import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import db
import arbitrage_calculator as arb
import esi_client
import market_universe as mu
import report

DODIXIE, JITA, HEK, RENS, AMARR = (mu.HUB_STATIONS[hub] for hub in ("Dodixie", "Jita", "Hek", "Rens", "Amarr"))
BOTANE = 1044961079041
SKILLS = 0.03 - 5 * 0.003       # Broker Relations 5, no standings
db.register_character(1001, "the maintainer Prime", is_primary=True)

conn = db.get_connection()
for skill, name in ((arb.ACCOUNTING_SKILL_TYPE_ID, "Accounting"), (arb.BROKER_RELATIONS_SKILL_TYPE_ID, "Broker Relations"),
                    (arb.ADVANCED_BROKER_RELATIONS_SKILL_TYPE_ID, "Advanced Broker Relations")):
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (skill, name))
    conn.execute("INSERT INTO character_skills (character_id, skill_type_id, trained_skill_level, skillpoints_in_skill, "
                 "active_skill_level) VALUES (1001, ?, 5, 0, 5)", (skill,))
conn.executemany("INSERT INTO items (type_id, name) VALUES (?, ?)", ((34, "Tritanium"), (35, "Pyerite")))
conn.executemany("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, ?, 1, ?)", (
    (DODIXIE, "Dodixie IX - Moon 20 - Federation Navy Assembly Plant", 0), (HEK, "Hek VIII - Moon 12 - Plant", 0),
    (RENS, "Rens VI - Moon 8 - Treasury", 0), (AMARR, "Amarr VIII - Academy", 0),
    (BOTANE, "Botane - Cheapest Market BE SMART 0.3%", 1)))
conn.commit()
conn.close()

RELIST = 1 - 0.80               # Advanced Broker Relations 5
clock = [datetime.datetime(2026, 12, 1)]
orders = iter(range(9000, 9999))


def charge(place, fee, order=None, price=1000.0, units=100, before=None, type_id=34, buying=False, units_before=None):
    """One line of the order log, the order it belongs to, and its fee in the wallet."""
    clock[0] += datetime.timedelta(minutes=1)
    when = clock[0].strftime("%Y-%m-%dT%H:%M:%SZ")
    order = order or next(orders)
    conn = db.get_connection()
    conn.execute("INSERT OR REPLACE INTO character_orders (order_id, type_id, is_buy_order, price, location_id, region_id, "
                 "volume_remain, issued, duration) VALUES (?, ?, ?, ?, ?, 10000032, ?, ?, 90)",
                 (order, type_id, buying, price, place, units, when))
    conn.execute("INSERT INTO order_change_log (order_id, type_id, detected_at, old_price, new_price, old_volume_remain, "
                 "new_volume_remain, old_issued, new_issued, is_buy_order) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 (order, type_id, when, before, price, None if before is None else units_before or units, units,
                  None if before is None else "2026-11-30T00:00:00Z", when, buying))
    conn.commit()
    conn.close()
    esi_client.store_journal_entries([{"id": int(clock[0].timestamp()), "date": when, "ref_type": "brokers_fee",
                                       "amount": -fee}])
    return order, when


def rate(place):
    arb.note_charged_broker_rates()
    return db.get_charged_broker_rate(place)


print("=" * 72)
print("1. From what was charged")
print("=" * 72)
order, _ = charge(DODIXIE, 1552.0)
assert rate(DODIXIE) is None, "one charge proves nothing"
charge(DODIXIE, 1155.2)
assert rate(DODIXIE) is None, "nor do two that disagree: the first had half sold before it was seen"
charge(DODIXIE, 100_000 * 0.011552 * RELIST, order, before=1100.0)
assert rate(DODIXIE) == 0.011552, "a new order and a cut, which pays the relist part alone"
charge(DODIXIE, (100_000 - 90_000 + RELIST * 100_000) * 0.011552, order, before=900.0)
charge(DODIXIE, 555.0, order, before=1000.0, units_before=140)    # some sold in between: can't tell on how many
charge(DODIXIE, 231.0)                                            # repriced before it was first seen: 0.231%
charge(DODIXIE, 100.0, price=10.0)                                # the least EVE charges, not a rate
assert rate(DODIXIE) == 0.011552, rate(DODIXIE)
charge(DODIXIE, 1149.7)
assert rate(DODIXIE) == 0.011552, "his standings went up; one charge says so"
for _ in range(4):
    charge(DODIXIE, 1149.7)
assert rate(DODIXIE) == 0.011497, "five do"
charge(HEK, 1373.2)
assert rate(HEK) is None and rate(DODIXIE) == 0.011497, "each station by itself"

for old in (900.0, 950.0):
    order, _ = charge(RENS, 100.0)
    charge(RENS, ((1000 - old) * 100 + RELIST * 100_000) * 0.0125, order, before=old)
assert rate(RENS) == 0.0125, "a raise pays the full rate on the rise"
for _ in range(2):      # the same mistake twice agrees with itself, and is still a mistake
    charge(AMARR, 100.0, price=50.0)
    charge(AMARR, 100_000 * 0.0151 * RELIST, order, before=1100.0, units_before=140)
    charge(AMARR, 231.0)
assert rate(AMARR) is None, rate(AMARR)

conn = db.get_connection()
conn.execute("DELETE FROM character_orders WHERE location_id = ?", (DODIXIE,))
conn.commit()
conn.close()
assert rate(DODIXIE) == 0.011497, "remembered once the orders are gone"

for _ in range(2):
    charge(BOTANE, 300.0, buying=True)
assert rate(BOTANE) == 0.003
for _ in range(2):
    charge(BOTANE, 400.0, buying=True)
assert rate(BOTANE) == 0.004, "two against two: the newest"
print("   Dodixie 1.1497%, Botane 0.4%, through half-sold orders, early reprices and the 100 ISK minimum")

print("=" * 72)
print("2. Which one is believed")
print("=" * 72)
place = lambda location: tuple(arb.get_broker_fee_rate_for(location)[k] for k in ("rate", "source"))
near = lambda found, rate, source: abs(found[0] - rate) < 1e-9 and found[1] == source
assert near(place(DODIXIE), 0.011497, "charged") and near(place(JITA), SKILLS, "skills") and near(place(None), SKILLS, "skills")
assert near(place(BOTANE), 0.009, "charged"), ("0.4% to the owner and 0.5% to the SCC, whatever the name says", place(BOTANE))
db.set_market_venue(BOTANE, 0.002)
assert near(place(BOTANE), 0.007, "typed"), "his own word is the last"
db.delete_market_venue(BOTANE)
print("   what he typed, what was charged, the name, the skills")

print("=" * 72)
print("3. Every page, by the station the order goes up at")
print("=" * 72)
import app as flaskapp
import app_routes.character_data as cd
import app_routes.production_routes as production
import industry_calculator as ic
import standing_orders
import station_trading

flaskapp.app.config["TESTING"] = True
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
client = flaskapp.app.test_client()
close = lambda a, b: abs(a - b) < 1e-9
assert close(ic.get_sell_fee_rate(DODIXIE)[2], 0.011497) and close(ic.get_sell_fee_rate(JITA)[2], SKILLS)
assert production._sell_fee_context("Dodixie")["source"] == "charged"
flaskapp.get_default_hub = lambda: "Dodixie"
assert close(report.listing_fee_components()[1], 0.011497), "breakeven, on Overview and My Orders"

seen = []
for module in (station_trading, arb):
    module.get_effective_fee_components = lambda location_id=None: seen.append(location_id) or (0.03375, 0.011497, "charged")
ic.get_sell_fee_rate = lambda location_id=None: seen.append(location_id) or (0.05, 0.03375, 0.01625, "stub")
import industry_calculator.pricing as pricing
pricing.get_sell_fee_rate = ic.get_sell_fee_rate
station_trading._verify_hub_station = lambda hub: None
station_trading.orders_at = lambda hub_name: {}
station_trading.peek_recent_hub_caches = lambda: {"Dodixie": {}}
station_trading.scan_margin_trades("Dodixie")
standing_orders.find_standing_candidates("Dodixie")
ic.scan_manufacturing_opportunities("Dodixie")
ic.scan_potential_inventions("Dodixie")
assert seen and set(seen) == {DODIXIE}, ("a scan of a hub must ask for that hub's fee", seen)
print("   Station Trading, Standing orders, Opportunities, Potential inventions, breakeven")

html = " ".join(client.get("/settings").get_data(as_text=True).split())
line = next(tr for tr in html.split("<tr>") if f'form="venue-{BOTANE}"' in tr)
assert 'value="0.4"' in line and "<td>0.9%</td>" in line and ">EVE last charged you 0.4%, its name says 0.3%</span>" in line, line
assert "what EVE last charged you: Dodixie 1.15%, Rens 1.25%." in html, "the NPC stations are named"
client.post("/settings/market_venue", data={"location_id": BOTANE, "broker_fee_pct": "0.4"})
assert db.get_market_venue(BOTANE) is None, "saving what the app found out is not typing one"
client.post("/settings/market_venue", data={"location_id": BOTANE, "broker_fee_pct": "0.3"})
assert "EVE last charged you 0.4%</span>" in " ".join(client.get("/settings").get_data(as_text=True).split())
client.post("/settings/market_venue", data={"location_id": BOTANE, "broker_fee_pct": ""})
print("   and Settings says where each rate is from")

flaskapp.sync_character_orders = lambda *a, **k: None
flaskapp.fetch_wallet_transactions = lambda *a, **k: []
clock[0] += datetime.timedelta(minutes=1)
later = []
for n in range(2):
    order, when = charge(HEK, 1373.2)
    later.append({"id": 10 ** 9 + n, "date": when, "ref_type": "brokers_fee", "amount": -1373.2})
conn = db.get_connection()
conn.execute("DELETE FROM journal_entries WHERE date >= ?", (later[0]["date"],))
conn.commit()
conn.close()
flaskapp.fetch_wallet_journal = lambda *a, **k: later
mu.reread_structure_names = lambda token: None
cd._refresh_trading_data(1001, "token")
assert db.get_charged_broker_rate(HEK) == 0.013732, "worked out at each refresh, after the fees are in"
print("   worked out again at every refresh")

print("=" * 72)
print("4. The SCC's share")
print("=" * 72)
before, by_item = report.get_total_broker_fees(), report.get_broker_fees_by_type_id()[2].get(35, 0.0)
order, when = charge(BOTANE, 400.0, type_id=35, buying=True)
esi_client.store_journal_entries([
    {"id": 5, "date": when, "ref_type": "market_provider_tax", "amount": -500.0},
    {"id": 6, "date": when, "ref_type": "market_provider_tax", "amount": 70.0},      # paid TO a structure's owner
    {"id": 7, "date": when, "ref_type": "bounty_prizes", "amount": 9.0}])
assert close(report.get_total_broker_fees() - before, 900.0), report.get_total_broker_fees() - before
fees, _left_over, buying, selling = report.get_broker_fees_by_type_id()
assert close(buying[35] - by_item, 900.0) and 35 not in selling, "on the item that was ordered, on the side that was"
assert close(sum(b["broker_fees"] for b in report.get_profit_timeseries()), report.get_total_broker_fees()), "and in the lines on the cards"
conn = db.get_connection()
assert conn.execute("SELECT COUNT(*) FROM journal_entries WHERE ref_type = 'bounty_prizes'").fetchone()[0] == 0
conn.close()
print("   0.4% and 0.5% on the same order, both his cost; what an owner is paid isn't")

print("\nALL CASES PASSED")
