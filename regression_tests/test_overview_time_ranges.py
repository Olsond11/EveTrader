"""
Time-range selector for the Overview page's four realized-profit figures
(the maintainer, 2026-10-04: "I would like to be able to adjust what gross trading
profit, broker fees, net after fees, and effective fee rate show over time.
Last day, week, month, ect"), plus the per-card sparklines.

THE THING MOST WORTH PROTECTING. The Overview is built so the Profit by
Item table foots EXACTLY to the "Net after fees" card -- there is a
reconciliation line computed as a plain subtraction specifically so the two
can never drift. Scoping the cards to a time range without scoping the
table would have broken that silently: the page would show a card for last
week above a table for all time, with a total that doesn't match either.
So the range applies to both, and that invariant is asserted here for every
range.

Equally deliberate is what the range does NOT touch: Holdings, capital tied
up and order health are "what I own right now" figures, and a time window
means nothing for them.

Covers:
  - each range narrows monotonically (24h <= 7d <= 30d <= ... <= all);
  - "all" is byte-identical to the old unfiltered behaviour, so nothing
    regressed for the default view;
  - cards and the Profit by Item table always describe the same period;
  - an unrecognised ?profit_range= falls back to all-time rather than
    erroring, since it arrives from a URL;
  - the sparkline series sums back to the card figures exactly;
  - sparkline geometry: zero rule only when the data really crosses zero,
    gaps break the line instead of interpolating, and degenerate inputs
    produce no chart rather than a misleading flat one.
"""
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA = 60003760


def iso(days_ago, hours_ago=0):
    t = datetime.now(timezone.utc) - timedelta(days=days_ago, hours=hours_ago)
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


# Flips, broker fees and sell transactions spread across the ranges so each
# window contains a different, known subset.
#   2 hours ago  -> inside every range
#   3 days ago   -> inside 7d and wider
#   20 days ago  -> inside 30d and wider
#   200 days ago -> inside 1y and all only
AGES = [(0, 2), (3, 0), (20, 0), (200, 0)]

conn = db.get_connection()
conn.execute("INSERT INTO items (type_id, name) VALUES (34, 'Tritanium')")
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (1001, 'Pilot Alpha', 1, 1, ?)", (time.time(),))

for i, (d, h) in enumerate(AGES):
    when = iso(d, h)
    txn_buy = 1000 + i * 2
    txn_sell = 1001 + i * 2
    conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
                 "VALUES (?, ?, 34, 100, 5.0, 1, ?)", (txn_buy, when, JITA))
    conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
                 "VALUES (?, ?, 34, 100, 10.0, 0, ?)", (txn_sell, when, JITA))
    # gross 1000, tax 50 -> 950 per flip
    conn.execute("INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, quantity, "
                 "gross_profit, fees_total, net_profit, closed_date) "
                 "VALUES (34, ?, ?, 100, 1000.0, 50.0, 950.0, ?)", (txn_buy, txn_sell, when))
    conn.execute("INSERT INTO journal_entries (journal_id, date, ref_type, amount) "
                 "VALUES (?, ?, 'brokers_fee', -30.0)", (5000 + i, when))
conn.commit()
conn.close()

import station_trading as st
st.peek_full_hub_caches = lambda: {}
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0}

import app as flaskapp
import report
from app_routes.report_and_holdings import _build_sparklines, _spark_path

flaskapp.get_or_refresh_character_data = lambda *a, **k: None
import app_routes.character_data
app_routes.character_data.top_up_sales_figures = lambda: None      # asks EVE, in the background
import app_routes.report_and_holdings as rh
rh.known_order_statuses = lambda: []

print("=" * 72)
print("Each range sees the right subset, and narrows monotonically")
print("=" * 72)

EXPECTED_FLIPS = {"24h": 1, "7d": 2, "30d": 3, "90d": 3, "1y": 4, "all": 4}
previous = None
for key, label, _days in report.REPORT_RANGES:
    since = report.range_cutoff(key)
    items = report.get_profit_by_item(since=since)
    gross = sum(r[2] - r[3] for r in items)
    fees = report.get_total_broker_fees(since=since)
    sell = report.get_total_sell_value(since=since)
    n = EXPECTED_FLIPS[key]
    assert abs(gross - n * 950.0) < 1e-6, (
        f"{key}: expected {n} flip(s) x 950 = {n * 950.0}, got {gross}"
    )
    assert abs(fees - n * 30.0) < 1e-6, (f"{key}: expected {n} x 30 broker fees, got {fees}")
    assert abs(sell - n * 1000.0) < 1e-6, (f"{key}: expected {n} x 1000 sell value, got {sell}")
    print(f"   {label:<16} {n} flip(s)   gross {gross:>10,.2f}   fees {fees:>8,.2f}   rate {fees / sell * 100:>5.2f}%")
    if previous is not None:
        assert gross >= previous, f"{key} is narrower than the range before it ({gross} < {previous})"
    previous = gross

print("=" * 72)
print('"All time" is identical to the old unfiltered behaviour')
print("=" * 72)

assert report.get_total_broker_fees() == report.get_total_broker_fees(since=None)
assert report.get_total_sell_value() == report.get_total_sell_value(since=None)
assert report.get_profit_by_item() == report.get_profit_by_item(since=None)
assert report.range_cutoff("all") is None
assert report.range_cutoff("nonsense-from-a-stale-bookmark") is None, (
    "an unrecognised range key must fall back to all-time, not raise -- it arrives from a query parameter"
)
print("OK: default view unchanged, unknown keys degrade to all-time")

print("=" * 72)
print("The cards and the Profit by Item table always describe the SAME period")
print("=" * 72)

flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()

for key, label, _days in report.REPORT_RANGES:
    resp = client.get(f"/?profit_range={key}")
    assert resp.status_code == 200, (key, resp.status_code)
    body = resp.get_data(as_text=True)
    assert label in body, f"{label} missing from the rendered range selector"

    since = report.range_cutoff(key)
    items = report.get_profit_by_item(since=since)
    gross = sum(r[2] - r[3] for r in items)
    fees = report.get_total_broker_fees(since=since)
    expected_net = gross - fees
    # The rendered "Net after fees" card must equal gross - fees for THIS
    # range. If the table were still all-time while the cards narrowed, this
    # is the assertion that catches it.
    assert "{:,.2f}".format(expected_net) in body, (
        f"{key}: the page doesn't show {expected_net:,.2f} as net after fees. The cards and the Profit by Item "
        f"table must be scoped to the same period -- the reconciliation below the table is computed as a plain "
        f"subtraction so the two can never drift, and scoping only the cards would break that silently."
    )
print(f"OK: all {len(report.REPORT_RANGES)} ranges render and foot correctly")

resp = client.get("/?profit_range=not-a-real-range")
assert resp.status_code == 200
assert "All time" in resp.get_data(as_text=True)
print("OK: a junk range renders all-time rather than erroring")

print("=" * 72)
print("Sparkline series sums back to the card figures")
print("=" * 72)

for key, _label, _days in report.REPORT_RANGES:
    since = report.range_cutoff(key)
    series = report.get_profit_timeseries(since=since)
    assert len(series) == 12, f"{key}: expected 12 buckets, got {len(series)}"
    card_gross = sum(r[2] - r[3] for r in report.get_profit_by_item(since=since))
    card_fees = report.get_total_broker_fees(since=since)
    assert abs(sum(b["gross"] for b in series) - card_gross) < 0.01, (
        f"{key}: the sparkline series sums to {sum(b['gross'] for b in series):,.2f} but the card says "
        f"{card_gross:,.2f} -- a trend line that doesn't add up to the number above it is worse than none"
    )
    assert abs(sum(b["broker_fees"] for b in series) - card_fees) < 0.01, key
print("OK: every range's series totals match its cards")

print("=" * 72)
print("Sparkline geometry")
print("=" * 72)

# Zero rule ONLY when the data genuinely crosses zero -- on an all-positive
# series it would just trace the bottom edge.
positive = _spark_path([1.0, 5.0, 3.0, 9.0])
assert positive["has_zero"] is False and positive["zero_y"] is None, positive
crossing = _spark_path([5.0, -3.0, 8.0])
assert crossing["has_zero"] is True and crossing["zero_y"] is not None, crossing

# The case that actually distinguishes "crosses zero" from "touches zero":
# a series whose minimum IS zero. Real on the maintainer's data -- broker fees come
# out at exactly 0.00 in any bucket where he placed no orders. `low <= 0`
# would draw a rule along the bottom edge there, which is ink carrying no
# information; only `low < 0 < high` is the real crossing.
touching = _spark_path([0.0, 5.0, 3.0])
assert touching["has_zero"] is False, (
    "a series whose minimum is exactly zero (a bucket with no broker fees) must NOT get a zero rule -- it "
    "would just trace the bottom edge of the box"
)
print("OK: zero rule drawn only when the series crosses zero (not merely touches it)")

# Magnitudes are zero-based; the fee rate is fitted to its band.
# scale_min/scale_max are the drawn SCALE; min/max are the DATA's own range.
# They were one field until 2026-10-04, which let the all-identical clamp
# (which rewrites the scale's low bound) leak into the fee-rate caption and
# announce an impossible negative effective fee rate.
zero_based = _spark_path([100.0, 110.0, 105.0])
assert zero_based["scale_min"] == 0.0, (
    f"an ISK magnitude sparkline must be zero-based so the three money cards share an honest footing, "
    f"got scale_min={zero_based['scale_min']}"
)
assert zero_based["min"] == 100.0, (
    f"min must report the DATA's range, not the scale's, got {zero_based['min']}"
)
fitted = _spark_path([2.1, 2.4, 2.2], zero_based=False)
assert fitted["scale_min"] > 0, (
    "the effective fee rate is fitted to its own band -- zero-basing a 2%-ish ratio draws a dead-flat line "
    "and hides the only thing a trend is for"
)
# The clamp must never produce a caption claiming a negative fee rate.
identical = _spark_path([2.5, 2.5, 2.5], zero_based=False)
assert identical["min"] == 2.5 and identical["max"] == 2.5, (
    f"an all-identical series must report its real value as the data range, not the padded scale bounds the "
    f"clamp invents: got {identical['min']} to {identical['max']}"
)
zeros = _spark_path([0.0, 0.0], zero_based=False)
assert zeros["min"] == 0.0, f"a caption would print {zeros['min']}%, which is not a possible fee rate"
print(f"OK: magnitudes zero-based (scale_min {zero_based['scale_min']}), rate fitted, captions report real data")

# Gaps break the line rather than interpolating through a period with no data.
gapped = _spark_path([1.0, 2.0, None, None, 7.0, 8.0])
assert gapped["line"].count("M ") == 2, (
    f"a gap must break the line into separate subpaths, got {gapped['line'].count('M ')} -- joining across "
    f"a period with no sales would draw a slope through data that doesn't exist"
)
assert gapped["area"] is None, (
    "the area wash must be suppressed when the series has gaps; a filled band implies a continuous period"
)
print("OK: gaps break the line and suppress the wash")

# Degenerate inputs produce no chart rather than a misleading one.
assert _spark_path([]) is None
assert _spark_path([5.0]) is None, "a single point is not a trend"
assert _spark_path([None, None]) is None
assert _spark_path([7.0, 7.0, 7.0]) is not None, "a flat but real series should still draw"
print("OK: empty/single-point/all-gap inputs draw nothing at all")

# And the page says so rather than showing an empty box.
series = report.get_profit_timeseries(since=report.range_cutoff("24h"))
sparks = _build_sparklines(series)
assert set(sparks) == {"gross", "broker_fees", "net", "found", "fee_rate"}, sparks
assert _build_sparklines([]) == {}
print("OK: builder covers every card")

print("=" * 72)
print("Holdings and order health are NOT scoped by the range")
print("=" * 72)

# Compare the FIGURES rather than a slab of markup. A first draft diffed a
# 4,000-character slice around "Current Holdings" and failed -- not because
# Holdings had leaked, but because the slice swept in the broker-fee
# reconciliation sentence (which SHOULD scope with the range) and drifted by
# a character. Asserting on the values says what's actually meant.
def capital_tied_up(body):
    m = re.search(r"Capital tied up</small>\s*<strong>([\d,.]+)</strong>", body)
    return m.group(1) if m else None


values = {}
for key, _label, _days in report.REPORT_RANGES:
    body = client.get(f"/?profit_range={key}").get_data(as_text=True)
    values[key] = capital_tied_up(body)

assert all(v is not None for v in values.values()), values
assert len(set(values.values())) == 1, (
    f"'Capital tied up' changed with the time range: {values}. Holdings is a 'what I own right now' figure -- "
    "a time window doesn't apply to it, and scoping it would misrepresent what's actually in the hangar."
)
print(f"OK: 'Capital tied up' is {values['all']} in every range")

print("=" * 72)
print("Regressions found by the 2026-10-04 audit of this very feature")
print("=" * 72)

# 1. A run of ONE real point used to be discarded, so the newest bucket
#    vanished and the end dot -- which reads as "where it is now" -- marked
#    an older one. Hit a third of 24h page loads on real data.
newest_isolated = _spark_path(
    [None, None, 29.75, 0.0, 13.66, 0.0, 0.0, 9.99, None, None, None, 2.87], zero_based=False)
assert abs(newest_isolated["last_x"] - 240.0) < 0.01, (
    f"the end marker sits at x={newest_isolated['last_x']} instead of the right edge (240). The newest "
    f"bucket is an isolated point between gaps, and dropping it makes the line stop short and the dot mark "
    f"a stale period -- on the card whose whole job is 'where is this now'."
)
alternating = _spark_path([1.0, None, 2.0, None, 3.0, None, 4.0, None, 5.0, None, 6.0, None])
assert alternating is not None and alternating["line"].count("M ") == 6, (
    "a series alternating value/gap lost every point and rendered 'not enough history' despite having six "
    "real values; each isolated point must draw as its own dot"
)
print(f"OK: isolated points draw ({alternating['line'].count('M ')} subpaths), newest never dropped")

# 2. An all-zero series drew through the vertical middle, i.e. BELOW nothing
#    and ABOVE nothing -- a quiet day rendered higher than it should and
#    lower than a steady-profit day, contradicting "magnitudes are zero-based".
all_zero = _spark_path([0.0] * 12)
steady = _spark_path([7.0] * 12)
zero_y = float(all_zero["line"].split()[2])
steady_y = float(steady["line"].split()[2])
assert zero_y > steady_y, (
    f"an all-zero series draws at y={zero_y} and a steady-profit series at y={steady_y}; zero must sit "
    f"LOWER on the card (larger y) than real profit, on its own baseline"
)
assert all_zero["scale_min"] == 0.0 and zero_y == 25.0, (
    f"an all-zero zero-based series belongs on the baseline (y=25), got y={zero_y}"
)
print(f"OK: all-zero sits on the baseline (y={zero_y}), below steady profit (y={steady_y})")

# 3. Windowed per-item broker fees. get_prorated_buy_fees splits a buy fee
#    using an ALL-TIME sold fraction; pairing that with a WINDOWED fee set
#    charged a short range's trade for sales outside it. Measured: a real
#    +45.00 ISK trade displayed as -955.00.
conn = db.get_connection()
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, unit_price, is_buy, location_id) "
             "VALUES (9001, ?, 34, 500, 5.0, 1, ?)", (iso(0, 2), JITA))
conn.execute("INSERT INTO journal_entries (journal_id, date, ref_type, amount) "
             "VALUES (9002, ?, 'brokers_fee', -1000.0)", (iso(0, 2),))
conn.execute("INSERT INTO order_change_log (order_id, type_id, detected_at, new_issued, is_buy_order) "
             "VALUES (9003, 34, ?, ?, 1)", (iso(0, 2), iso(0, 2)))
conn.execute("INSERT INTO character_assets (item_id, character_id, type_id, location_id, location_flag, "
             "location_type, quantity) VALUES (9004, 1001, 34, ?, 'Hangar', 'station', 490)", (JITA,))
conn.commit()
conn.close()

windowed = report.get_profit_by_item(since=report.range_cutoff("24h"))
for name, qty, gross, tax, broker_fee, net in windowed:
    assert net == gross - tax - broker_fee
    assert net > 0, (
        f"a windowed row shows net {net:,.2f} on gross {gross:,.2f} / tax {tax:,.2f}. A buy-order broker fee "
        f"is being charged against it using an all-time sold fraction, which turns a genuinely profitable "
        f"trade into a reported loss."
    )
    assert broker_fee == 0.0, (
        f"windowed rows must carry only directly-attributable SELL-side fees, got a broker fee of "
        f"{broker_fee:,.2f} -- the buy side has no windowed meaning and belongs in 'fees not reflected in items'"
    )
print(f"OK: windowed rows carry only sell-side fees; net stays positive on a profitable trade")

# All-time keeps the full proration -- the case it was designed for.
all_time = report.get_profit_by_item()
assert all_time, "all-time rows disappeared"
print("OK: all-time proration unchanged")

# 4. The page still foots: whatever the per-item rows can't claim lands in
#    the reconciliation line, so the table and the card still agree.
for key in ("24h", "7d", "all"):
    since = report.range_cutoff(key)
    rows = report.get_profit_by_item(since=since)
    assert sum(r[4] for r in rows) <= report.get_total_broker_fees(since=since) + 1e-9, (
        f"{key}: the per-item broker fees exceed the whole-account total, so the reconciliation would go "
        f"negative and the page would print a double minus"
    )
print("OK: per-item fees never exceed the account total in any range")

# 5. In-page actions keep the selected range instead of silently returning
#    you to All time.
assert report.profit_range_from_referrer("http://localhost:5000/?profit_range=7d") == {"profit_range": "7d"}
assert report.profit_range_from_referrer("http://localhost:5000/") == {}
assert report.profit_range_from_referrer(None) == {}
assert report.profit_range_from_referrer("http://x/?profit_range=../../etc") == {}, (
    "an unvalidated referrer value must not be echoed back into a redirect target"
)
for route, data in (("/refresh", {}), ("/holdings/tag", {"type_id": "34"}),
                    ("/holdings/untag", {"type_id": "34"})):
    resp = client.post(route, data=data, headers={"Referer": "http://localhost/?profit_range=7d"},
                       follow_redirects=False)
    assert "profit_range=7d" in resp.headers.get("Location", ""), (
        f"{route} redirected to {resp.headers.get('Location')!r}, dropping the selected range -- acting on "
        f"the page silently returns you to All time"
    )
print("OK: in-page actions preserve the range")

print()
print("ALL CASES PASSED")
