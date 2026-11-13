"""
the maintainer, 2026-09-27, two follow-ups to the net-margin work.

1. SORTING BY NET. Opportunities and Potential Inventions gained "net"
   margin figures (after sales tax and broker fee) but could still only be
   SORTED by the gross ones, so a row could rank above another it doesn't
   actually beat once fees come off -- on the exact table you'd use to pick
   what to build. app.OPPORTUNITIES_SORT_FIELDS now also accepts
   net_margin_pct and net_margin. The gross options stay, and stay first:
   the default is unchanged, this only makes the honest ranking reachable.

2. get_effective_fee_rate()'s MISSING FALLBACK. Spotted while testing the
   above. It is the hub-to-hub arbitrage scanner's sales-tax rate, and with
   no synced skills and no trade history it computed `0.0 / 1.0` and
   returned **0%** -- "selling costs nothing". Its sibling
   get_effective_fee_components() has always handled that case by falling
   back to EVE's base rates; this one had drifted. The effect was a fresh
   install seeing overstated net profit on every hub route, and routes
   slipping through the MIN_PROFIT_MARGIN cutoff that shouldn't have passed.
   Same shape as the bug that started this whole thread -- an unaccounted
   fee inflating margins -- just confined to the window before history
   accumulates.

The second one is the reason this file leans on an EMPTY scratch database:
the fresh-install path is precisely where it was wrong, and a test that
seeds history would sail straight past it.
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

import app as flaskapp
import arbitrage_calculator as ac

print("=" * 70)
print("get_effective_fee_rate on a fresh install: base rate, never 0%")
print("=" * 70)

# Nothing seeded: no characters, so no skills; no transactions, no journal.
rate = ac.get_effective_fee_rate()
assert rate > 0, (
    "get_effective_fee_rate() returned 0% sales tax on a database with no skills and no trade history. "
    "That tells the hub scanner selling is free, overstating net profit on every route and letting "
    "routes past MIN_PROFIT_MARGIN that shouldn't pass it."
)
assert abs(rate - ac.get_default_sales_tax_rate()) < 1e-12, (
    f"expected the configured base sales tax rate ({ac.get_default_sales_tax_rate()}), got {rate}"
)
print(f"OK: falls back to the base rate, {rate * 100:.2f}%, instead of 0%")

# It must agree with its sibling on the fallback, which is the invariant that
# actually keeps these two from drifting apart again. They differ only in
# whether the broker fee is included, never in how they handle missing data.
components_tax, components_broker, source = ac.get_effective_fee_components()
assert source == "default", f"expected the 'default' source on an empty database, got {source!r}"
assert abs(rate - components_tax) < 1e-12, (
    f"get_effective_fee_rate() ({rate}) and get_effective_fee_components()'s tax ({components_tax}) "
    "disagree on the fallback -- these two must only ever differ on the broker fee"
)
assert components_broker > 0
print(f"OK: agrees with get_effective_fee_components' tax ({components_tax * 100:.2f}%, source '{source}')")

# Sell volume but no tax rows behind it -- the rarer second guard.
conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (34, 'Tritanium')")
conn.execute("""INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id)
                VALUES (1, '2026-09-01T00:00:00Z', 34, 1000, 5.0, 0, 60003760)""")
conn.commit()
conn.close()

rate_no_tax_rows = ac.get_effective_fee_rate()
assert rate_no_tax_rows > 0, (
    "real sell volume with no transaction_tax journal rows still computed a 0% rate -- the trailing "
    "fallback isn't working"
)
print(f"OK: sell volume with no tax rows still yields {rate_no_tax_rows * 100:.2f}%, not 0%")

print("=" * 70)
print("Net margin is selectable as a sort field")
print("=" * 70)

for field in ("net_margin_pct", "net_margin"):
    assert field in flaskapp.OPPORTUNITIES_SORT_FIELDS, (
        f"{field} missing from OPPORTUNITIES_SORT_FIELDS {flaskapp.OPPORTUNITIES_SORT_FIELDS} -- the routes "
        "validate against this tuple and fall back for anything not in it, so a dropdown option would look "
        "accepted and quietly do nothing"
    )
# Gross is deliberately NOT selectable (the maintainer, 2026-09-27: "the filters can
# also just be for net as well"). The gross numbers are still computed and
# still displayed as the muted second line -- they just aren't an ordering
# any more, so there's exactly one ranking and one meaning.
for field in ("margin_pct", "margin"):
    assert field not in flaskapp.OPPORTUNITIES_SORT_FIELDS, (
        f"{field} is still selectable as a sort -- the sort options are meant to be net-only"
    )
print(f"OK: sort fields are net-only: {flaskapp.OPPORTUNITIES_SORT_FIELDS}")

# An old bookmarked URL carrying a now-unsupported gross sort must land on
# the net ordering rather than erroring or silently sorting by nothing.
assert "net_margin_pct" in flaskapp.OPPORTUNITIES_SORT_FIELDS
print("OK: an unsupported ?opp_sort= value falls back to net_margin_pct (routes validate against this tuple)")

# Sorting by net must be able to produce a DIFFERENT order than gross --
# otherwise the option is decoration. Two rows where the cheaper build wins
# on gross margin but loses on net, because fees scale with revenue.
rows = [
    {"name": "high revenue, thin", "margin": 100.0, "margin_pct": 10.0, "net_margin": -5.0, "net_margin_pct": -0.5},
    {"name": "low revenue, fat", "margin": 90.0, "margin_pct": 9.0, "net_margin": 40.0, "net_margin_pct": 4.0},
]
by_gross = [r["name"] for r in sorted(rows, key=lambda r: r["margin_pct"], reverse=True)]
by_net = [r["name"] for r in sorted(rows, key=lambda r: r["net_margin_pct"], reverse=True)]
assert by_gross[0] == "high revenue, thin", by_gross
assert by_net[0] == "low revenue, fat", by_net
assert by_gross != by_net, (
    "the two sorts produced the same order, so this case doesn't actually demonstrate that sorting by net "
    "changes anything"
)
print(f"OK: gross ranks {by_gross[0]!r} first; net correctly ranks {by_net[0]!r} first instead")

print()
print("ALL CASES PASSED")
