"""
the maintainer, 2026-09-27: "does the opportunities and manufacturing tab take initial
broker fee's and tax into the margin calculation?" They didn't. Every margin
in industry_calculator was `sell_price - build_cost` with no fee of any kind
subtracted -- grepping the whole package for sales tax or broker fee returned
nothing -- while the arbitrage/station-trading side has had a careful,
skill-aware fee model the entire time.

That gap is not cosmetic. On a character with Accounting IV and Broker
Relations IV it's 6% of revenue, so the breakeven point sits at roughly 6.4%
gross margin: every row showing less than that was a loss being displayed as
a profit, on a table sorted by margin %.

The fix adds net_margin/net_margin_pct ALONGSIDE the existing gross fields
rather than redefining them -- sorting, the "Shop for" live rescale and
combine_opportunities_by_blueprint all key off margin/margin_pct.

What this guards:

1. Gross is untouched. The whole change is additive, and anything that reads
   `margin` today must keep seeing exactly what it saw before.
2. Net is gross minus the fee applied to REVENUE (not to margin, and not to
   build cost) -- the arithmetic that's easy to get subtly wrong.
3. **The sign flip.** A blueprint whose gross margin is thin but positive
   must come out negative once fees land. This is the case the whole feature
   exists for, and it's the one a reader would most want to trust.
4. Both fee components are included. arbitrage_calculator deliberately
   exposes a sales-tax-only rate for the hub scanner (immediate fills pay no
   broker fee); a manufactured item you list yourself pays both, so using the
   wrong one here would silently understate the drag.
"""
import json
import tempfile
import time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA_STATION, JITA_SYSTEM = 60003760, 30000142
now = time.time()

conn = db.get_connection()
for type_id, name in [(100, "Widget I Blueprint"), (300, "Widget"), (400, "Widget Parts")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) VALUES (1001, 'the maintainer Prime', 1, 1, ?)", (now,))
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) VALUES (?, 'Jita IV - Moon 4', ?, 0)", (JITA_STATION, JITA_SYSTEM))
conn.execute("""
    INSERT INTO character_blueprints (item_id, character_id, type_id, location_id, quantity, material_efficiency, time_efficiency, runs)
    VALUES (9001, 1001, 100, ?, -1, 0, 0, -1)
""", (JITA_STATION,))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, product_type_id, quantity, probability) VALUES (100, 1, 300, 1, NULL)")
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, material_type_id, quantity) VALUES (100, 1, 400, 10)")
conn.execute("INSERT INTO industry_cost_indices (system_id, activity_name, cost_index, fetched_at) VALUES (?, 'manufacturing', 0.0, ?)", (JITA_SYSTEM, now))
conn.commit()
conn.close()

import industry_calculator as ic
import arbitrage_calculator as ac

tmp_prices = tempfile.NamedTemporaryFile(suffix=".json", delete=False)
tmp_prices.close()
with open(tmp_prices.name, "w") as f:
    json.dump({"built_at": now, "adjusted_price_by_type_id": {"400": 0.0}}, f)
ic.MARKET_PRICES_CACHE_PATH = tmp_prices.name

print("=" * 70)
print("get_sell_fee_rate combines BOTH components, unlike the hub scanner's rate")
print("=" * 70)

combined, tax, broker, source = ic.get_sell_fee_rate()
assert abs(combined - (tax + broker)) < 1e-12, (combined, tax, broker)
assert tax > 0 and broker > 0, (
    f"expected both a sales tax and a broker fee, got tax={tax} broker={broker} -- a manufactured item you "
    "list yourself pays the broker fee on order creation AND sales tax on the fill"
)
# The rate must come from get_effective_fee_components (tax AND broker), not
# from get_effective_fee_rate, which is deliberately sales-tax-only because
# the hub scanner models immediate fills that never pay a broker fee. Picking
# the wrong one here would silently understate the drag on every row.
assert combined > tax, (
    f"combined rate {combined} is not above the sales tax alone ({tax}) -- the broker fee is missing, "
    "which is what using arbitrage_calculator.get_effective_fee_rate() by mistake would look like"
)
components_tax, components_broker, _ = ac.get_effective_fee_components()
assert abs(tax - components_tax) < 1e-12 and abs(broker - components_broker) < 1e-12, (
    (tax, broker), (components_tax, components_broker)
)
print(f"OK: tax {tax * 100:.2f}% + broker {broker * 100:.2f}% = {combined * 100:.2f}% (source: {source}), "
      "sourced from get_effective_fee_components")

print("=" * 70)
print("apply_sell_fees takes the fee off REVENUE, and passes None through")
print("=" * 70)

assert abs(ic.apply_sell_fees(1_000_000.0, 0.06) - 940_000.0) < 1e-6
assert ic.apply_sell_fees(None, 0.06) is None, "unknown revenue must stay unknown, not become 0"
print("OK: 1,000,000 at a 6% fee -> 940,000; None passes through")

print("=" * 70)
print("get_build_vs_buy: gross unchanged, net below it, fee applied to revenue")
print("=" * 70)

# 10 material units at 100 each = 1,000,000 build cost is overkill; keep it
# simple and readable: material priced so build_cost is exactly 1,000.
def fake_order_book(type_id, hub_name):
    prices = {400: 100.0, 300: 1500.0}
    price = prices.get(type_id)
    orders = [] if price is None else [{"price": price, "location_id": JITA_STATION, "volume_remain": 99999}]
    return {"best_sell": price, "sell_orders": orders, "buy_orders": []}
ic.market_browser.get_item_order_book = fake_order_book
ic.esi_client.fetch_industry_cost_indices = lambda: []

fee_asked_for, at_hub = [], ic.get_sell_fee_rate
ic.get_sell_fee_rate = lambda location_id=None: fee_asked_for.append(location_id) or at_hub(location_id)
result = ic.get_build_vs_buy(9001, 1, "Jita")
ic.get_sell_fee_rate = at_hub
assert result is not None
assert fee_asked_for == [JITA_STATION], ("sold at Jita, so Jita's broker fee", fee_asked_for)

rate = result["sell_fee_rate"]
assert abs(rate - combined) < 1e-12, (rate, combined)

# Gross is exactly what it always was.
assert abs(result["margin"] - (result["revenue"] - result["build_cost"])) < 1e-6, result["margin"]
# Net takes the fee off REVENUE -- not off the margin, and not off build cost.
expected_net = result["revenue"] * (1 - rate) - result["build_cost"]
assert abs(result["net_margin"] - expected_net) < 1e-6, (result["net_margin"], expected_net)
assert result["net_margin"] < result["margin"], (result["net_margin"], result["margin"])
# The difference is precisely the fee on revenue.
assert abs((result["margin"] - result["net_margin"]) - (result["revenue"] * rate)) < 1e-6
print(f"OK: revenue {result['revenue']:,.2f}, build {result['build_cost']:,.2f} -> "
      f"gross {result['margin']:,.2f} ({result['margin_pct']:+.1f}%), "
      f"net {result['net_margin']:,.2f} ({result['net_margin_pct']:+.1f}%)")

print("=" * 70)
print("The sign flip: a thin but positive gross margin is a real loss")
print("=" * 70)

# Price the product just above build cost, by less than the fee takes.
# build_cost here is materials only (cost index 0), i.e. 10 x 100 = 1,000.
build_cost = result["build_cost"]
thin_sell_price = build_cost * (1 + rate / 2)  # gross positive, but only half the fee

def thin_order_book(type_id, hub_name):
    prices = {400: 100.0, 300: thin_sell_price}
    price = prices.get(type_id)
    orders = [] if price is None else [{"price": price, "location_id": JITA_STATION, "volume_remain": 99999}]
    return {"best_sell": price, "sell_orders": orders, "buy_orders": []}
ic.market_browser.get_item_order_book = thin_order_book

thin = ic.get_build_vs_buy(9001, 1, "Jita")
assert thin["margin"] > 0, f"test setup wrong -- gross should be positive, got {thin['margin']}"
assert thin["net_margin"] < 0, (
    f"gross margin {thin['margin']:,.2f} ({thin['margin_pct']:+.1f}%) is positive but net is "
    f"{thin['net_margin']:,.2f} -- this is exactly the case the feature exists to expose, and it must "
    "come out negative"
)
print(f"OK: gross {thin['margin']:+,.2f} ({thin['margin_pct']:+.1f}%) is shown as profit; "
      f"net is {thin['net_margin']:+,.2f} ({thin['net_margin_pct']:+.1f}%) -- an actual loss")

print("=" * 70)
print("scan_manufacturing_opportunities carries both, gross identical to the old formula")
print("=" * 70)

ic.market_browser.get_item_order_book = fake_order_book
import station_trading as st
st.peek_full_hub_caches = lambda: {
    "Jita": {
        300: {"liquid": True, "sell": [{"price": 1500.0, "location_id": JITA_STATION, "volume_remain": 99999}], "buy": []},
        400: {"liquid": True, "sell": [{"price": 100.0, "location_id": JITA_STATION, "volume_remain": 99999}], "buy": []},
    }
}

opps = ic.scan_manufacturing_opportunities("Jita")
assert opps, "expected at least one opportunity row"
o = opps[0]
# units_per_run (2026-10-03): revenue is a whole RUN's output, not one unit.
# This assertion used to read `sell_price - build_cost`, which is only right
# when a run makes exactly one item -- as this fixture's blueprint does. That
# made it silently lock in the per-unit bug for every multi-output blueprint;
# see test_opportunities_per_run_revenue.py for the case that exposed it.
assert abs(o["margin"] - (o["sell_price"] * o["units_per_run"] - o["build_cost"])) < 1e-6, (
    "gross margin must still be exactly revenue - build_cost -- the change is additive, and sorting, "
    "the Shop-for rescale and combine_opportunities_by_blueprint all still read this field"
)
assert abs(o["net_margin"] - (o["sell_price"] * o["units_per_run"] * (1 - combined) - o["build_cost"])) < 1e-6
assert o["net_margin"] < o["margin"]
assert abs(o["net_margin_pct"] - (o["net_margin"] / o["build_cost"] * 100)) < 1e-6
print(f"OK: gross {o['margin']:,.2f} ({o['margin_pct']:+.1f}%), net {o['net_margin']:,.2f} ({o['net_margin_pct']:+.1f}%)")

# combine_opportunities_by_blueprint copies the whole row, so the new fields
# have to survive it -- the Opportunities table renders combined rows.
combined_rows = ic.combine_opportunities_by_blueprint(opps)
assert combined_rows and "net_margin" in combined_rows[0] and "net_margin_pct" in combined_rows[0], (
    f"combine_opportunities_by_blueprint dropped the net fields: {sorted(combined_rows[0])}"
)
assert abs(combined_rows[0]["net_margin"] - o["net_margin"]) < 1e-6
print("OK: the net fields survive combine_opportunities_by_blueprint (what the table actually renders)")

print()
print("ALL CASES PASSED")
