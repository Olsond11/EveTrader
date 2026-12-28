"""
Is this still worth building, today?

The maintainer, 2026-10-26: "I want it to calculate the current cost to see if
they are profitable before adding them to the plan. If they are a top
selling and are currently unprofitable, show info on the loss."

The Build Plan priced nothing at all. Its running-low panel recommended
batches from how fast something sells and what it earned over ninety
days -- both historical -- and never asked whether building it tonight
makes money. See BUILD_PROFITABILITY_PLAN.md; the decisions it rests on
are the maintainer's, 2026-10-26:

  1. REPLACEMENT cost is the headline, cost basis shown underneath.
  2. Unprofitable is flagged, never blocked.
  3. T2 invention cost is charged.
  4. Shown on the suggestion rows and the plan lines.

Prices here are fixed by the fixture, so every number below is checkable
with a calculator -- which is the point. A profitability figure that is
wrong is worse than none, because it will be trusted.
"""
import tempfile
import time

import test_support
test_support.install_stubs()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA, CHAR = 60003760, 1001
BP, ITEM, TRIT, ISOGEN = 3001, 3002, 34, 37

conn = db.get_connection()
cur = conn.cursor()
cur.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
            "VALUES (?, 'Jita IV - Moon 4 - Caldari Navy Assembly Plant', 30000142, 0)",
            (JITA,))
cur.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
            "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
for type_id, name in [(BP, "Widget Blueprint"), (ITEM, "Widget"),
                      (TRIT, "Tritanium"), (ISOGEN, "Isogen")]:
    cur.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
cur.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
            "product_type_id, quantity) VALUES (?, 1, ?, 1)", (BP, ITEM))
# 100 Tritanium + 10 Isogen per run.
cur.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
            "material_type_id, quantity) VALUES (?, 1, ?, 100)", (BP, TRIT))
cur.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
            "material_type_id, quantity) VALUES (?, 1, ?, 10)", (BP, ISOGEN))
conn.commit()
conn.close()


def book(price, volume=10 ** 9, liquid=True):
    return {"liquid": liquid,
            "sell": [{"price": price, "location_id": JITA, "volume_remain": volume}],
            "buy": []}


# Tritanium at 5, Isogen at 100, the Widget selling for 3,000.
#   materials = 100*5 + 10*100 = 1,500
HUBS = {"Jita": {TRIT: book(5.0), ISOGEN: book(100.0), ITEM: book(3000.0)}}

import industry_calculator as ic
ic.esi_client.fetch_industry_cost_indices = lambda: []

from industry_calculator import build_economics, pricing

# Install cost and fees pinned, so the margin below is pure arithmetic
# rather than a hostage to his skills or the current cost indices.
# Scales with runs, like the real estimate_install_cost does -- a flat
# stub would quietly make case 5's per-unit breakeven check pass for the
# wrong reason.
def _install(blueprint_type_id, runs, system_id, *a, **k):
    return {"total": 100.0 * runs}


pricing.estimate_install_cost = _install
build_economics.estimate_install_cost = _install
build_economics.get_invention_amortization = lambda *a, **k: None   # T1 item
fee_asked_for = set()
pricing.get_sell_fee_rate = lambda location_id=None: fee_asked_for.add(location_id) or (0.10, 0.075, 0.025, "test")
build_economics._pricing.get_sell_fee_rate = pricing.get_sell_fee_rate


def economics(runs=1, hubs=HUBS, hub="Jita"):
    conn = db.get_connection()
    cur = conn.cursor()
    out = build_economics.product_build_economics(
        cur, ITEM, hub, runs=runs, hub_caches=hubs, character_id=CHAR)
    conn.close()
    return out


print("=" * 72)
print("1. The arithmetic, by hand")
print("=" * 72)

e = economics()
assert e["priced"] is True, e
assert e["material_cost"] == 1500.0, e["material_cost"]
assert e["install_cost"] == 100.0, e
assert e["build_cost"] == 1600.0, e
# 3,000 less 10% fees = 2,700 revenue; 2,700 - 1,600 = 1,100.
assert abs(e["revenue_net"] - 2700.0) < 0.01, e["revenue_net"]
assert abs(e["margin"] - 1100.0) < 0.01, e["margin"]
assert abs(e["margin_pct"] - 68.75) < 0.01, e["margin_pct"]
print(f"   build {e['build_cost']:,.0f} vs net revenue {e['revenue_net']:,.0f} "
      f"-> {e['margin']:,.0f} ({e['margin_pct']:.1f}%)")

# Breakeven: the price at which revenue after fees equals build cost.
# 1,600 / 0.9 = 1,777.78 -- and selling AT it must produce zero margin.
assert abs(e["breakeven_price"] - 1777.78) < 0.01, e["breakeven_price"]
assert abs((e["breakeven_price"] * (1 - e["fee_rate"])) - e["build_cost"]) < 0.01, e
print(f"   breakeven {e['breakeven_price']:,.2f}/unit -- selling there nets exactly cost")

print("=" * 72)
print("2. Fees are in, and they change the answer")
print("=" * 72)

# A 10% fee on 3,000 is 300 ISK -- more than a fifth of the whole build
# cost here. A pre-fee margin would read 1,400 and be a lie by 300.
gross = e["sell_price"] * e["units"] - e["build_cost"]
assert abs(gross - 1400.0) < 0.01, gross
assert e["margin"] < gross, (
    "the fee-inclusive margin has to be the smaller number -- quoting the gross "
    "one as profit is wrong in the direction that says build it", e["margin"], gross)
print(f"   gross {gross:,.0f} vs after fees {e['margin']:,.0f} -- a {gross - e['margin']:,.0f} difference")

print("=" * 72)
print("3. Replacement cost is the headline; cost basis sits underneath")
print("=" * 72)

# He is holding 1,000 Tritanium he bought at 1 ISK, a fifth of today's
# price. Out of pocket this batch is cheaper; the LINE is unchanged.
conn = db.get_connection()
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
             "unit_price, is_buy, location_id) VALUES (70001, '2026-09-01T00:00:00Z', "
             "?, 1000, 1.0, 1, ?)", (TRIT, JITA))
# The open FIFO lot that buy left behind -- this, not the transaction,
# is what the cost-basis plumbing reads (report._get_reconciled_
# holdings_by_type), reconciled against what he actually still holds.
conn.execute("INSERT INTO lots (type_id, transaction_id, quantity_remaining, unit_price, date) "
             "VALUES (?, 70001, 1000, 1.0, '2026-09-01T00:00:00Z')", (TRIT,))
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, "
             "location_flag, location_type, quantity) "
             "VALUES (70002, ?, ?, ?, 'Hangar', 'station', 1000)", (CHAR, TRIT, JITA))
conn.commit()
conn.close()

cheap = economics()
assert cheap["material_cost"] == 1500.0, (
    "the headline must NOT drop because he happens to hold cheap stock -- every "
    "unit he builds has to be replaced at today's price to keep selling, and "
    "pricing the decision off minerals bought in September is how a line stops "
    "being viable while still looking profitable", cheap["material_cost"])
assert cheap["material_cost_basis"] < cheap["material_cost"], (
    "...and the out-of-pocket number still has to be available, because "
    "'I already own the minerals' is sometimes the right reason to build",
    cheap["material_cost_basis"])
assert cheap["margin_basis"] > cheap["margin"], cheap
assert cheap["basis_below_replacement"] is True, (
    "and the gap itself is worth flagging -- it is the exact case where a line "
    "looks healthy and isn't", cheap)
print(f"   replacement {cheap['material_cost']:,.0f} (headline), "
      f"paid {cheap['material_cost_basis']:,.0f}, "
      f"margins {cheap['margin']:,.0f} / {cheap['margin_basis']:,.0f}")

print("=" * 72)
print("4. An underwater line says how far under, and what it would take")
print("=" * 72)

# Isogen spikes from 100 to 400: materials 100*5 + 10*400 = 4,500.
spiked = {"Jita": {**HUBS["Jita"], ISOGEN: book(400.0)}}
under = economics(hubs=spiked)
assert under["priced"] is True, under
assert under["material_cost"] == 4500.0, under["material_cost"]
assert under["underwater"] is True, under
assert under["margin"] < 0, under["margin"]
# 4,600 build vs 2,700 net revenue = -1,900.
assert abs(under["margin"] + 1900.0) < 0.01, under["margin"]
assert abs(under["breakeven_price"] - 5111.11) < 0.01, under["breakeven_price"]
assert under["breakeven_price"] > under["sell_price"], under
print(f"   margin {under['margin']:,.0f}; needs {under['breakeven_price']:,.0f}/unit, "
      f"selling at {under['sell_price']:,.0f}")

# It is FLAGGED, not withheld (decision 2) -- an unprofitable item he
# builds anyway is his call, and an app that refuses is one he works
# around.
assert under["priced"] is True and under["margin_pct"] < 0, (
    "the figures still have to be there. Refusing to price a loser would hide "
    "exactly the number he asked to see", under)

# And the material that moved is identifiable, because "underwater
# because Isogen quadrupled" is a decision where "-41%" is a mood.
isogen_line = next(m for m in under["material_lines"] if m["type_id"] == ISOGEN)
base_line = next(m for m in e["material_lines"] if m["type_id"] == ISOGEN)
assert isogen_line["line_cost"] > base_line["line_cost"] * 3, (
    isogen_line["line_cost"], base_line["line_cost"])
print(f"   Isogen line went {base_line['line_cost']:,.0f} -> {isogen_line['line_cost']:,.0f}")

print("=" * 72)
print("5. Scaling by runs doesn't change the per-unit verdict")
print("=" * 72)

ten = economics(runs=10)
assert ten["units"] == 10, ten
assert abs(ten["build_cost"] - 16000.0) < 0.01, ten["build_cost"]
assert abs(ten["margin"] - 11000.0) < 0.01, ten["margin"]
assert abs(ten["breakeven_price"] - e["breakeven_price"]) < 0.01, (
    "breakeven is per unit, so ten runs of the same thing break even at the same "
    "price -- if this moves, something is being charged per batch that should be "
    "per unit", ten["breakeven_price"], e["breakeven_price"])
assert abs(ten["per_unit_margin"] - e["per_unit_margin"]) < 0.01, ten
print(f"   10 runs: build {ten['build_cost']:,.0f}, margin {ten['margin']:,.0f}, "
      f"breakeven unchanged at {ten['breakeven_price']:,.2f}")

print("=" * 72)
print("6. What it can't price, it SAYS -- naming the item")
print("=" * 72)

# No Isogen on the market at all.
no_isogen = {"Jita": {TRIT: book(5.0), ITEM: book(3000.0)}}
missing = economics(hubs=no_isogen)
assert missing["priced"] is False, missing
assert "Isogen" in missing["reason"], (
    "an item that silently drops out of a profitability check reads exactly like "
    "one that passed it -- and the reason has to NAME the material, because "
    "'a material is unpriceable' is a shrug", missing["reason"])
print(f"   \"{missing['reason']}\"")

no_product = {"Jita": {TRIT: book(5.0), ISOGEN: book(100.0)}}
unlisted = economics(hubs=no_product)
assert unlisted["priced"] is False and "Jita" in unlisted["reason"], unlisted
print(f"   \"{unlisted['reason']}\"")

cold = economics(hubs=None)
assert cold["priced"] is False and cold["reason"], cold
print(f"   cold cache -> \"{cold['reason']}\"")

import market_universe
assert fee_asked_for == {market_universe.HUB_STATIONS["Jita"]}, (
    "every sale here is at Jita, so it is Jita's broker fee", fee_asked_for)

print()
print("ALL CASES PASSED")
