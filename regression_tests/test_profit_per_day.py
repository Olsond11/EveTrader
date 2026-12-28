"""
Ranking Production by profit per day (2026-12-23).

The margin on one, times how many of the day's sales are usually his. What it
must not do: treat sales nobody has looked up as none, put a row it can't
answer for above one it can, or count a run of a hundred as one.
"""
import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import app
import market_share
import standing_orders
from app_routes import production_routes

FORGE = 10000002
shares = {"items": {(FORGE, 1, 0): [0.32] * 6}, "typical": {0: (0.08, 12), (FORGE, 0): (0.08, 12)}}

own = standing_orders.earning_rate(FORGE, 1, 100.0, 20.0, shares)
assert abs(own["yours_per_day"] - 3.2) < 1e-9 and abs(own["profit_per_day"] - 320.0) < 1e-9, own
other = standing_orders.earning_rate(FORGE, 2, 100.0, 10.0, shares)
assert abs(other["profit_per_day"] - 80.0) < 1e-9, other
loss = standing_orders.earning_rate(FORGE, 1, -100.0, 20.0, shares)
assert abs(loss["profit_per_day"] + 320.0) < 1e-9
for nothing in (None, 0):
    assert standing_orders.earning_rate(FORGE, 1, 100.0, nothing, shares)["profit_per_day"] is None
print("OK: margin on one, times his part of the day's sales, and nothing without sales to go by")

SELLS, NOT_CHECKED, NO_SALES = (standing_orders.SELLABILITY_SELLS, standing_orders.SELLABILITY_UNCHECKED,
                                standing_orders.SELLABILITY_NO_SALES)
rows = [
    {"n": "fat and slow", "sellability": SELLS, "net_margin_pct": 300.0, "net_margin": 9e6, "profit_per_day": 1e5},
    {"n": "thin and fast", "sellability": SELLS, "net_margin_pct": 4.0, "net_margin": 1e4, "profit_per_day": 5e6},
    {"n": "a loss", "sellability": SELLS, "net_margin_pct": -5.0, "net_margin": -1e4, "profit_per_day": -2e4},
    {"n": "never looked, thin", "sellability": NOT_CHECKED, "net_margin_pct": 10.0, "net_margin": 1.0, "profit_per_day": None},
    {"n": "never looked, fat", "sellability": NOT_CHECKED, "net_margin_pct": 900.0, "net_margin": 1.0, "profit_per_day": None},
    {"n": "dead", "sellability": NO_SALES, "net_margin_pct": 999.0, "net_margin": 1.0, "profit_per_day": None},
]
order = [r["n"] for r in production_routes._sort_by_band_then(rows, "profit_per_day")]
assert order == ["thin and fast", "fat and slow", "a loss", "never looked, fat", "never looked, thin", "dead"], order
assert [r["n"] for r in production_routes._sort_by_band_then(rows, "net_margin_pct")][:2] == [
    "fat and slow", "thin and fast"], "the other two rankings are as they were"
print("OK: it ranks inside the bands, and a row with no answer goes last by margin")

assert "profit_per_day" in app.OPPORTUNITIES_SORT_FIELDS
with app.app.test_request_context():
    macros = app.app.jinja_env.from_string(
        '{% from "_production_macros.html" import earns_a_day, earns_a_day_title with context %}'
        "{{ earns_a_day(r) }}|{{ earns_a_day_title(r) }}")
    text = lambda r: macros.render(r=r).split("|")
    cell, title = text(own)
    assert "320.00" in cell and "good" in cell and "About 3 of them a day" in title, (cell, title)
    assert "your 6 sell orders for it" in title, title
    cell, title = text(standing_orders.earning_rate(FORGE, 2, 100.0, 0.5, shares))
    assert "one every 25 days" in title, title
    cell, title = text(standing_orders.earning_rate(FORGE, 2, 100.0, None, shares))
    assert "&mdash;" in cell and "No sales on record" in title, (cell, title)
print("OK: the page says how many a day that is, and what it goes by")

# A run that makes a hundred earns a hundredth of its margin on each.
import industry_calculator as ic
standing_orders.sellability = lambda region, item, **k: {"band": SELLS, "volume": 1000.0, "checked": True, "days": 30}
ic.get_sell_fee_rate = lambda station=None: (0.1, 0.07, 0.03, "skills")
book = {"liquid": True, "sell": [{"price": 5.0, "location_id": 60003760}]}
run = ic.selling("Jita", 1, book, 100, 350.0, shares)
assert (run["revenue"], run["margin"], run["net_margin"]) == (500.0, 150.0, 100.0) and abs(run["yours_per_day"] - 160.0) < 1e-9, run
assert abs(run["profit_per_day"] - 160.0) < 1e-9, ("one ISK on each, not a hundred", run)
assert ic.selling("Jita", 1, {"liquid": True, "sell": []}, 100, 350.0, shares) is None is ic.selling("Jita", 1, None, 100, 350.0, shares)
print("OK: a run's margin is divided by what the run makes")

print("\nALL CASES PASSED")
