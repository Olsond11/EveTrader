"""
Fee arithmetic, audited end to end.

The maintainer, 2026-10-21: "Can you double check and make sure fees are being
calculated correctly."

GROUND TRUTH, from EVE's own support article and the EVE University
wiki, re-checked while writing this:

  * sales tax base 7.5%, reduced by Accounting: 7.5% x (1 - 0.11 x level),
    so 3.375% at V -- the article's own worked example;
  * broker fee base 3%, reduced by Broker Relations 0.3 PERCENTAGE POINTS
    per level, floor 1% at an NPC station with max skills and standings;
  * the broker fee is charged on creating ANY order that isn't an
    immediate fill -- BUY orders included;
  * an immediate fill pays no broker fee at all;
  * sales tax is charged to the SELLER, on the fill.

The two defects this file pins down, both found by that audit:

  1. THE OVERVIEW CARD counted broker fees alone and called it
     "Effective fee rate". Sales tax is the larger half for most
     traders, so the headline number was roughly 40% of what the market
     actually costs.

  2. THE JOURNAL-DERIVED BROKER RATE divided total broker fees by SELL
     value. The numerator includes fees for buy orders, the denominator
     doesn't -- close to double the real sell-side rate for a margin
     trader. That rate feeds every forward-looking margin on the
     Production and Arbitrage pages, so it understates profit and hides
     viable trades.
"""
import sys
import tempfile
import time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import arbitrage_calculator as arb
import report

# Item volume is an ESI lookup; this file is about fee arithmetic, not
# cargo, so pin it rather than reaching for the network.
arb.get_item_volume = lambda type_id: 0.01

CHAR, JITA, TRIT = 1001, 60003760, 34

conn = db.get_connection()
cur = conn.cursor()
cur.execute("INSERT INTO items (type_id, name) VALUES (?, 'Tritanium')", (TRIT,))
cur.execute("INSERT INTO items (type_id, name) VALUES (?, 'Accounting')",
            (arb.ACCOUNTING_SKILL_TYPE_ID,))
cur.execute("INSERT INTO items (type_id, name) VALUES (?, 'Broker Relations')",
            (arb.BROKER_RELATIONS_SKILL_TYPE_ID,))
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
            "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
conn.commit()
conn.close()

print("=" * 72)
print("1. The skill formulas match EVE's own worked example")
print("=" * 72)

conn = db.get_connection()
cur = conn.cursor()
for skill_type_id, level in [(arb.ACCOUNTING_SKILL_TYPE_ID, 5),
                             (arb.BROKER_RELATIONS_SKILL_TYPE_ID, 5)]:
    cur.execute("INSERT INTO character_skills (character_id, skill_type_id, "
                "trained_skill_level, skillpoints_in_skill, active_skill_level) "
                "VALUES (?, ?, ?, 0, ?)", (CHAR, skill_type_id, level, level))
conn.commit()
conn.close()

tax, broker = arb.get_skill_based_fee_components()
assert abs(tax - 0.03375) < 1e-9, (
    f"Accounting V should give 7.5% x (1 - 0.55) = 3.375%; got {tax * 100:.4f}%. EVE's support "
    f"article states 3.37% for max Accounting, which is this formula."
)
assert abs(broker - 0.015) < 1e-9, (
    f"Broker Relations V subtracts 0.3 percentage points per level from 3%, so 1.5%; got "
    f"{broker * 100:.4f}%. If this comes out multiplicative instead, it would read 0.24%."
)
print(f"   Accounting V -> {tax * 100:.3f}% tax; Broker Relations V -> {broker * 100:.2f}% broker")

print("=" * 72)
print("2. A broker fee is charged on BOTH orders of a margin trade")
print("=" * 72)

# Station trading's margin play places a buy order AND a sell order, so
# the broker fee is paid twice; sales tax once, on the sell.
buy_price, sell_price = 100.0, 120.0
expected_broker = (buy_price + sell_price) * broker
expected_tax = sell_price * tax
expected_net = sell_price - buy_price - expected_broker - expected_tax

import station_trading
source = station_trading.__file__
with open(source, encoding="utf-8") as handle:
    station_source = handle.read()
assert "(my_buy_price + my_sell_price) * broker_rate" in station_source, (
    "the margin-trade net no longer charges a broker fee on both orders. EVE charges it on every "
    "non-immediate order, so a buy order costs one too -- leaving it out overstates every margin."
)
print(f"   buy {buy_price} + sell {sell_price}: broker {expected_broker:.2f} on both orders, "
      f"tax {expected_tax:.2f} on the sell, net {expected_net:.2f}")

print("=" * 72)
print("3. An immediate fill pays no broker fee")
print("=" * 72)

rows = arb.calculate_arbitrage_from_cache(
    TRIT,
    # Prices chosen to clear MIN_FILL_VALUE_ISK; this file is about which
    # fees apply, not about the route filters.
    sell_orders=[{"price": 1_000.0, "volume_remain": 10_000, "location_id": JITA}],
    buy_orders=[{"price": 1_400.0, "volume_remain": 10_000, "location_id": JITA}],
    cargo_m3=100_000, fee_rate=tax,
    exit_mode=arb.EXIT_INSTANT, broker_fee_rate=broker,
)
assert rows is not None, "the instant route didn't price"
instant_fees = rows["estimated_fees"]
expected_instant = rows["gross_revenue"] * tax
assert abs(instant_fees - expected_instant) < 0.01, (
    f"the instant exit was charged {instant_fees:,.2f} against {expected_instant:,.2f} of sales "
    f"tax. Selling into an order already on the book is an immediate fill -- no broker fee is due, "
    f"and charging one here would hide profitable hauls."
)
print(f"   instant exit: {instant_fees:,.2f} = sales tax only")

listed = arb.calculate_arbitrage_from_cache(
    TRIT,
    sell_orders=[{"price": 1_000.0, "volume_remain": 10_000, "location_id": JITA}],
    buy_orders=[{"price": 1_400.0, "volume_remain": 10_000, "location_id": JITA}],
    cargo_m3=100_000, fee_rate=tax,
    dest_sell_orders=[{"price": 2_000.0, "volume_remain": 10_000, "location_id": JITA}],
    exit_mode=arb.EXIT_SELL_ORDER, broker_fee_rate=broker,
)
assert listed is not None
expected_listed = listed["gross_revenue"] * (tax + broker)
assert abs(listed["estimated_fees"] - expected_listed) < 0.01, (
    f"listing your own sell order pays BOTH the broker fee on creation and sales tax on the fill; "
    f"got {listed['estimated_fees']:,.2f} against {expected_listed:,.2f}"
)
print(f"   sell-order exit: broker + tax, {listed['estimated_fees']:,.2f}")

print("=" * 72)
print("4. The journal-derived rate doesn't charge buy-order fees to sales")
print("=" * 72)

# Drop the skills so the history branch is what answers.
conn = db.get_connection()
conn.execute("DELETE FROM character_skills")
# 1,000,000 of sales, 20,000 of tax (2%), and 45,000 of broker fees --
# most of them from BUY orders he placed. 45,000 is deliberately NOT 3%
# of sales: if it happened to equal the configured base rate, the
# contaminated ratio and the correct fallback would be the same number
# and this case would pass either way.
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, "
             "is_buy, location_id) VALUES (1, '2026-10-01T00:00:00Z', ?, 1000, 1000.0, 0, ?)",
             (TRIT, JITA))
conn.execute("INSERT INTO journal_entries (journal_id, date, ref_type, amount, description) "
             "VALUES (1, '2026-10-01T00:00:00Z', 'transaction_tax', -20000.0, '')")
conn.execute("INSERT INTO journal_entries (journal_id, date, ref_type, amount, description) "
             "VALUES (2, '2026-10-01T00:00:00Z', 'brokers_fee', -45000.0, '')")
conn.commit()
conn.close()

tax_rate, broker_rate, source_name = arb.get_effective_fee_components()
assert source_name == "history", source_name
assert abs(tax_rate - 0.02) < 1e-9, (
    f"sales tax divides cleanly by sell value -- 20,000 of 1,000,000 is 2%; got {tax_rate:.4%}"
)
assert abs(broker_rate - 0.03) < 1e-9, (
    f"the broker rate came back {broker_rate:.4%}. Dividing 45,000 of broker fees by sell value "
    f"alone gives 3% here, but those fees include BUY orders, so the real sell-side rate is lower "
    f"and unknowable from the journal. It must fall back to the configured base rate instead of "
    f"presenting a derived-looking number that is wrong."
)
assert broker_rate == arb.get_default_broker_fee_rate()
print(f"   tax {tax_rate:.2%} from history; broker falls back to the "
      f"{broker_rate:.2%} base rather than a contaminated ratio")

print("=" * 72)
print("5. The Overview's fee card counts sales tax too")
print("=" * 72)

broker_total = report.get_total_broker_fees()
tax_total = report.get_total_sales_tax()
sell_value = report.get_total_sell_value()
assert broker_total == 45000.0 and tax_total == 20000.0 and sell_value == 1_000_000.0, (
    broker_total, tax_total, sell_value)

# The card's own function, not arithmetic repeated here -- a test that
# recomputes the number it is checking cannot catch the card going wrong.
card_rate = report.effective_market_fee_rate()
assert abs(card_rate - 6.5) < 1e-9, (
    f"the card reads {card_rate:.2f}%; 45,000 of broker fees plus 20,000 of tax over 1,000,000 of "
    f"sales is 6.50%. Broker fees alone would read 4.50% -- the card has to include sales tax, "
    f"which is the larger half for most traders."
)
print(f"   broker {broker_total:,.0f} + tax {tax_total:,.0f} over {sell_value:,.0f} of sales "
      f"= {card_rate:.2f}%, not {broker_total / sell_value * 100:.2f}%")

series = report.get_profit_timeseries()
rated = [b for b in series if b["fee_rate"] is not None]
assert rated, "no bucket carried a fee rate at all"
for bucket in rated:
    expected = ((bucket["broker_fees"] + bucket["sales_tax"]) / bucket["sell_value"] * 100)
    assert abs(bucket["fee_rate"] - expected) < 1e-9, (
        f"a sparkline bucket reads {bucket['fee_rate']:.2f}% where the card's definition gives "
        f"{expected:.2f}%. The line under the card has to measure the same thing as the card."
    )
print(f"   and all {len(rated)} sparkline buckets use the same definition")

print("=" * 72)
print("6. A player structure's broker fee is the owner's rate + SCC, not skills")
print("=" * 72)

# The maintainer buys out of a structure advertising 0.3%. Broker Relations has NO
# effect there -- the owner's posted rate plus a fixed 0.5% SCC surcharge
# is the entire fee. Using the NPC rate overstated his cost, which hides
# trades that are genuinely worth doing.
BOTANE = 1044961079041
conn = db.get_connection()
cur = conn.cursor()
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Botane - Cheapest Market', 30003830, 1)", (BOTANE,))
conn.commit()
conn.close()

skill_rate = arb.get_broker_fee_rate_for(None, skill_broker_rate=0.015)
assert skill_rate["rate"] == 0.015 and skill_rate["source"] == "skills", skill_rate

db.set_market_venue(BOTANE, 0.003, note="advertises 0.3%")
venue = arb.get_broker_fee_rate_for(BOTANE, skill_broker_rate=0.015)
assert abs(venue["rate"] - 0.008) < 1e-12, (
    f"a structure posting 0.3% charges 0.3% + the 0.5% SCC surcharge = 0.8%; got "
    f"{venue['rate']:.4%}. If this came back 0.3% the surcharge is missing; if it came back near "
    f"1.5% the skill rate is still being applied, which is the bug."
)
assert venue["source"] == "typed" and venue["owner_rate"] == 0.003
assert venue["rate"] < skill_rate["rate"], (
    "the whole point is that the structure is CHEAPER than his NPC rate -- if it weren't, nothing "
    "would have been hidden"
)
print(f"   NPC {skill_rate['rate']:.2%} vs structure {venue['owner_rate']:.2%} + "
      f"{arb.SCC_BROKER_SURCHARGE:.2%} SCC = {venue['rate']:.2%}")

# Clearing it falls back rather than pinning a zero.
db.delete_market_venue(BOTANE)
assert arb.get_broker_fee_rate_for(BOTANE, skill_broker_rate=0.015)["source"] == "skills", (
    "an unconfigured structure has to fall back to the skill rate -- a missing setting must never "
    "read as a 0.5% fee"
)
print("   clearing it falls back to the skill-derived rate")

print("=" * 72)
print("7. The sell-side fee model uses the venue it's pricing for")
print("=" * 72)

import industry_calculator as ic
import station_trading

db.set_market_venue(BOTANE, 0.003)
conn = db.get_connection()
for skill_type_id, level in [(arb.ACCOUNTING_SKILL_TYPE_ID, 5),
                             (arb.BROKER_RELATIONS_SKILL_TYPE_ID, 5)]:
    conn.execute("INSERT OR REPLACE INTO character_skills (character_id, skill_type_id, "
                 "trained_skill_level, skillpoints_in_skill, active_skill_level) "
                 "VALUES (?, ?, ?, 0, ?)", (CHAR, skill_type_id, level, level))
conn.commit()
conn.close()

npc_combined, npc_tax, npc_broker, _npc_source = ic.get_sell_fee_rate(
    location_id=station_trading.HUB_STATIONS["Jita"])
venue_combined, venue_tax, venue_broker, venue_source = ic.get_sell_fee_rate(location_id=BOTANE)

assert abs(npc_broker - 0.015) < 1e-9, npc_broker
assert abs(venue_broker - 0.008) < 1e-9, (
    f"pricing a sale at the structure should use 0.8%, not {venue_broker:.4%}"
)
assert abs(npc_tax - venue_tax) < 1e-12, (
    "sales tax is the same everywhere -- only the broker half is venue-dependent"
)
assert venue_source == "typed"
assert venue_combined < npc_combined
print(f"   listing at Jita costs {npc_combined:.3%} of revenue; at the structure "
      f"{venue_combined:.3%}, and tax is {npc_tax:.3%} either way")

print()
print("ALL CASES PASSED")
