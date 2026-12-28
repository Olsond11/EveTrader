"""
app_routes.report_and_holdings -- The main overview/report page ("/") and the holdings tag/untag routes.

Pulled out of the original flat app.py during the 2026-09 package
split (see PACKAGING_PLAN.md) -- purely a physical move, no behavior
changed.
`import app as _app` below is NOT a normal cross-module import -- it is
how this file reaches back into app.py's own namespace for: (1) every
name regression tests monkeypatch directly on `app` (e.g.
`flaskapp.get_token = fake_get_token`, `flaskapp._refresh_industry_data =
fake_refresh_industry`) -- patching `app.X` only rewrites app.py's own
copy, not a bare reference living in a different file, so any such call
made from here has to go through `_app.X(...)`; (2) the two genuinely
REBOUND globals, ALERTS and SCAN_RESULTS (reassigned via `global ALERTS`/
`global SCAN_RESULTS` elsewhere in app.py) -- a plain `from app import
ALERTS` would only capture a stale one-time snapshot; and (3), for
simplicity and to avoid needing to prove case-by-case which references
are "safe" to import directly, every other name this file uses that's
defined in app.py itself or in a *different* app_routes file (shared
state, BackgroundJob instances, locks, and helper functions like
get_default_hub/_selected_character_context). This is the same
"self-import so a patch is always observed" discipline
industry_calculator.py's own split uses for its 9 monkeypatched names,
applied here to app.py's larger and more varied monkeypatch/shared-state
surface. Safe regardless of load order or whether app.py is run directly
(`python app.py`) or imported (`import app as flaskapp` in tests) --
app.py registers itself in `sys.modules["app"]` before importing any of
these files (see the comment there), so `import app as _app` here always
resolves to that one real, shared module object.
"""
import time
import traceback

import report as report_module
from report import get_broker_fees_by_type_id
from report import get_holdings_with_cost_basis
from undercut_check import known_order_statuses
from report import get_profit_by_item
from report import get_total_broker_fees
from report import get_total_sell_value
from report import get_found_sales
from flask import redirect
from flask import render_template
from flask import request
from report import tag_personal_holding
from report import untag_personal_holding
from flask import url_for
import app as _app




# Sparkline geometry for the four Overview cards (the maintainer, 2026-10-04).
#
# Built SERVER-SIDE into plain path strings so the template emits static
# inline SVG -- no client-side charting, nothing to go wrong if JS is slow,
# and the markup is inspectable. Each card gets one series, so there is no
# legend to draw and no categorical palette to validate: colour comes from
# a single --spark token that base.html defines per theme (both steps run
# through the palette validator -- light #0969da and dark #2e9ec9 pass the
# lightness band, chroma floor and 3:1 contrast against the card surface).
# The sparkline fills the card's width at a FIXED 28px height
# (preserveAspectRatio="none"), and every mark is drawn with
# vector-effect="non-scaling-stroke" so the non-uniform scale can't distort
# it. That combination is what makes both of the earlier attempts' problems
# go away at once:
#
#   - Stretching with a normal stroke squashed the end dot into an ellipse
#     and thickened the line horizontally (caught by screenshotting it).
#   - Scaling uniformly instead fixed the marks but made the band's HEIGHT
#     follow the card's width: measured 21.7px on a 1024px viewport and
#     51.3px at 2560px, a 2.4x spread, with the 2px stroke rendering at
#     3.7px -- the "deliberately quiet" trend became the loudest thing in
#     the card. The comment here used to claim it flexed "by a pixel or
#     two", which was simply wrong.
#
# With a non-scaling stroke the geometry is stretched but the INK isn't, so
# the line stays 2px and the end dot stays round at every viewport width.
# The dot is drawn as a zero-length round-capped segment rather than a
# <circle> for exactly that reason -- a circle's radius is geometry and
# would stretch; a stroke's width is not.
SPARK_WIDTH = 240
SPARK_HEIGHT = 28
SPARK_PAD = 3.0


def _spark_path(values, zero_based=True):
    """
    One sparkline's geometry: {line, area, last_x, last_y, zero_y, has_zero,
    min, max}, or None when there's nothing meaningful to draw.

    Returns None for fewer than two real points -- a one-point "trend" is
    not a trend, and drawing a flat line across a single value implies
    history that isn't there.

    `values` may contain None for gaps (the fee rate has no value in a
    bucket with no sales). Gaps BREAK the line rather than interpolating
    across them: joining the two sides would draw a slope through a period
    where nothing happened, inventing data. Each run of real points becomes
    its own subpath in the same `d` string.

    A zero baseline is emitted whenever the range spans zero, which net
    profit genuinely does on the maintainer's data (-77M in one bucket, +217M in
    another). Without it a negative stretch just looks like a low value.
    """
    real = [v for v in values if v is not None]
    if len(real) < 2:
        return None

    low, high = min(real), max(real)
    # Does the DATA cross zero? Decided before any scale clamping below, and
    # it's the only thing that gets a visible zero rule drawn -- on an
    # all-positive series that rule would just trace the bottom edge of the
    # box, which is ink carrying no information.
    crosses_zero = low < 0 < high

    if zero_based:
        # Magnitudes (ISK) are zero-based: the three money cards sit side by
        # side, so they should share an honest common footing, and net
        # profit genuinely goes negative on real data -- the crossing has to
        # be visible rather than rescaled away.
        low = min(low, 0.0)
        high = max(high, 0.0)
    # zero_based=False fits the scale to the data instead. Used for the
    # effective fee RATE, which lives in a narrow band (1.9%-3.2% over
    # The maintainer's last 30 days): forcing a 0% baseline there renders a dead-flat
    # line and hides the only thing the trend is for, which is whether the
    # rate is moving. A fitted scale on a LINE is not the truncated-axis
    # problem -- that rule is about bars, which encode magnitude by length
    # from a baseline. The band is named in the accessible caption so the
    # scale is never implied to be zero.
    span = high - low
    if span <= 0:
        # Every value identical. Draw it down the middle rather than
        # dividing by zero or spiking it to an edge -- EXCEPT for an
        # all-zero zero-based series, which belongs on its baseline.
        #
        # 2026-10-04: a quiet day (all buckets 0) drew its line at the
        # vertical centre while a steady-profit day drew near the top,
        # so "nothing happened" rendered HIGHER than "nothing happened"
        # should and lower than real profit, with no cue that the value
        # was zero -- and it contradicted this function's own promise that
        # ISK magnitudes are zero-based.
        span = 1.0
        if zero_based and high == 0:
            low = 0.0          # zero sits on the baseline, line along the bottom
        else:
            low = high - 0.5

    usable = SPARK_HEIGHT - 2 * SPARK_PAD
    step = SPARK_WIDTH / (len(values) - 1) if len(values) > 1 else SPARK_WIDTH

    def x_of(i):
        return round(i * step, 2)

    def y_of(v):
        return round(SPARK_HEIGHT - SPARK_PAD - ((v - low) / span) * usable, 2)

    # Break into runs of consecutive non-None points. A run of ONE point is
    # kept, not discarded (2026-10-04 fix): dropping it silently deleted
    # real data, and the most visible case was the newest bucket. On
    # The maintainer's own data a third of 24h page loads ended with an isolated
    # final bucket, so the fee-rate line stopped short of the right edge
    # and the end dot -- which reads as "where it is now" -- sat on a bucket
    # eight hours old. An alternating gapped series lost every point and
    # rendered "not enough history" despite having six.
    #
    # A single point is emitted as a zero-length segment ("M x y L x y"),
    # which with a round linecap draws as a dot: visible, correctly placed,
    # and honest that there's no slope to draw.
    runs, current = [], []
    for i, v in enumerate(values):
        if v is None:
            if current:
                runs.append(current)
            current = []
        else:
            current.append((x_of(i), y_of(v)))
    if current:
        runs.append(current)
    if not runs:
        return None

    def subpath(run):
        if len(run) == 1:
            x, y = run[0]
            return f"M {x} {y} L {x} {y}"
        return "M " + " L ".join(f"{x} {y}" for x, y in run)

    line = " ".join(subpath(run) for run in runs)
    # Area wash only under the LAST run, and only when the whole series is
    # gapless -- a shaded band under a broken line implies a filled period
    # that has no data.
    area = None
    if len(runs) == 1 and len(runs[0]) == len(values):
        base_y = y_of(0.0) if low <= 0 <= high else SPARK_HEIGHT - SPARK_PAD  # wash sits on zero when in scale
        pts = runs[0]
        area = (f"M {pts[0][0]} {base_y} L "
                + " L ".join(f"{x} {y}" for x, y in pts)
                + f" L {pts[-1][0]} {base_y} Z")

    last_x, last_y = runs[-1][-1]
    return {
        "line": line,
        "area": area,
        "last_x": last_x,
        "last_y": last_y,
        "zero_y": y_of(0.0) if crosses_zero else None,
        "has_zero": crosses_zero,
        # The DATA's own range, not the post-clamp scale bounds. The
        # fee-rate caption prints these, and the `span <= 0` clamp above
        # rewrites `low` -- which could announce an impossible negative
        # effective fee rate ("ranging -0.50% to 0.00%").
        "min": min(real),
        "max": max(real),
        "scale_min": low,
        "scale_max": high,
        "width": SPARK_WIDTH,
        "height": SPARK_HEIGHT,
    }


def _build_sparklines(series):
    """
    {metric_key: geometry-or-None} for the cards, from
    report.get_profit_timeseries' output.
    """
    if not series:
        return {}
    return {
        "gross": _spark_path([b["gross"] for b in series]),
        "broker_fees": _spark_path([b["broker_fees"] for b in series]),
        "net": _spark_path([b["net"] for b in series]),
        "found": _spark_path([b["found"] for b in series]),
        # Fitted scale, not zero-based -- see _spark_path's comment.
        "fee_rate": _spark_path([b["fee_rate"] for b in series], zero_based=False),
    }


@_app.app.route("/")
def report():
    # Auto-refreshes your wallet/transaction data from ESI when it's due
    # (see get_or_refresh_character_data below) instead of requiring the
    # "Refresh Data" button click this used to need -- that button still
    # exists as a manual "do it now" override.
    _app.refresh_in_background()

    # items rows are (name, qty, gross, sales_tax, broker_fee, net) --
    # net (row[5]) already has that item's attributed broker fees
    # subtracted (see report.get_profit_by_item). grand_total_net for the
    # "Gross trading profit" card below is deliberately reconstructed as
    # gross - sales_tax ONLY (row[2] - row[3], matching what this card
    # showed before broker-fee attribution existed) so it stays "before
    # broker fees" as its label says; broker_fees (the whole-account
    # total from get_total_broker_fees, NOT the sum of items' per-item
    # attributed fees), less the fees on stock with no purchase record,
    # is what actually gets subtracted for final_total
    # below -- using the authoritative whole-account figure there instead
    # of summing items' broker_fee column means the "Net after fees"
    # summary stays accurate even for the fee entries that couldn't be
    # matched to a specific item (see get_broker_fees_by_type_id's
    # unattributed_total) rather than silently under-counting them.
    # TIME RANGE for the realized-profit figures (the maintainer, 2026-10-04). Applies
    # to the four summary cards AND the Profit by Item table together, on
    # purpose: the reconciliation below is built so the table foots to
    # final_total exactly, and scoping the cards alone would have the page
    # showing a card and a table that describe different periods and don't
    # add up. See report.REPORT_RANGES.
    #
    # Deliberately NOT applied to Holdings, capital tied up, or the order
    # health counts further down -- those are "what I own / what's live right
    # now" figures, and a time window doesn't mean anything for them.
    profit_range = request.args.get("profit_range", report_module.DEFAULT_REPORT_RANGE)
    if profit_range not in dict((k, l) for k, l, _d in report_module.REPORT_RANGES):
        profit_range = report_module.DEFAULT_REPORT_RANGE
    since = report_module.range_cutoff(profit_range)

    items = get_profit_by_item(since=since)

    # What closed trades actually returned per ISK per day -- the
    # realized counterpart to the projections on My Orders and Station
    # Trading (the maintainer, 2026-10-30, step 5). Best-effort: this page's job
    # is the profit figures above, and a new table failing to build is
    # not a reason to take them down with it.
    try:
        import standing_orders
        realized_rows = standing_orders.realized_return_by_type(since=since)
        realized_total = standing_orders.realized_portfolio_return(realized_rows)
        realized_error = None
    except Exception as exc:
        realized_rows, realized_total = [], None
        realized_error = f"{type(exc).__name__}: {exc}"
    broker_fees = get_total_broker_fees(since=since)
    total_sell_value = get_total_sell_value(since=since)
    # ALL market fees over sell revenue, not broker fees alone -- see
    # report.effective_market_fee_rate for what that number means and why
    # it isn't computed here any more.
    effective_fee_rate = report_module.effective_market_fee_rate(since=since)
    grand_total_net = sum(row[2] - row[3] for row in items)

    # Twelve-bucket series behind each card's sparkline. Verified to sum
    # back to the card figures above for every range.
    profit_series = report_module.get_profit_timeseries(since=since)

    # Small second query (same table get_profit_by_item() already scanned)
    # just to surface how much of broker_fees above couldn't be pinned to a
    # specific item -- see get_broker_fees_by_type_id's docstring for why
    # that's expected (pre-tracking fees, side-ambiguous fees) rather than
    # a bug.
    _, unattributed_broker_fees, _, _ = get_broker_fees_by_type_id(since=since)

    # items_broker_fee_total is what the "Broker Fees" column above
    # actually adds up to; fees_not_reflected_in_items is EVERYTHING else
    # baked into broker_fees (the whole-account figure) that the per-item
    # rows can't show: unattributed_broker_fees (no match / side unknown)
    # PLUS the buy-side fee prorated onto stock you're still holding (see
    # get_prorated_buy_fees -- deliberately excluded from a realized
    # item's net, it belongs to get_holdings_with_cost_basis()'s cost
    # basis instead) PLUS the sell fee on stock still listed PLUS the buy
    # fee on stock used up outside the market. Computed as a
    # plain subtraction (not summed from those pieces) so it's exact by
    # construction and the table below always foots to final_total
    # exactly, with no drift possible between this and get_profit_by_item.
    # Without this line, "Total (after broker fees)" and the sum of the
    # Net Profit column above it can diverge by the full multi-hundred-
    # million-ISK size of the pre-tracking/unattributed gap with nothing
    # on the page explaining why -- see the accompanying paragraph.
    items_broker_fee_total = sum(row[4] for row in items)
    #
    # Fees on stock with NO purchase record are taken out first (the maintainer,
    # 2026-12-22): that revenue is not in grand_total_net, so its fees are
    # not subtracted from it either. They get their own line, so every
    # ISK of the whole-account figure is still accounted for on the page.
    untracked_sell_fees = report_module.get_untracked_sell_fees(since=since)
    counted_broker_fees = broker_fees - untracked_sell_fees
    fees_not_reflected_in_items = counted_broker_fees - items_broker_fee_total

    # Sold with no cost on record. Real money, so it has a figure of its own
    # next to the profit, and is in the net of neither.
    found = get_found_sales(since=since)

    (
        holdings,
        holdings_value,
        holdings_reconciled,
        holdings_fee_rate_source,
        personal_holdings,
        personal_holdings_value,
    ) = get_holdings_with_cost_basis()
    order_statuses = known_order_statuses()
    # status_unknown orders (ESI order-book fetch failed for just that one,
    # see undercut_check.get_order_statuses) default is_best=True so they
    # don't get flagged as false undercuts, but that also means they'd
    # silently inflate the "best" counts below if not excluded explicitly.
    known_statuses = [s for s in order_statuses if not s.get("status_unknown")]
    order_summary = {
        "sell_best": sum(1 for s in known_statuses if not s["is_buy_order"] and s["is_best"]),
        "sell_undercut": sum(1 for s in known_statuses if not s["is_buy_order"] and not s["is_best"]),
        "buy_best": sum(1 for s in known_statuses if s["is_buy_order"] and s["is_best"]),
        "buy_undercut": sum(1 for s in known_statuses if s["is_buy_order"] and not s["is_best"]),
        "unknown": sum(1 for s in order_statuses if s.get("status_unknown")),
    }
    order_alerts = [s for s in known_statuses if not s["is_best"]][:6]
    below_breakeven = [s for s in order_statuses if s.get("under_breakeven")]

    # The rest of the "needs attention" column. Local reads both, and
    # best-effort like realized_rows above: None leaves the section out
    # rather than taking the profit figures down with it.
    try:
        import build_plan
        running_low = build_plan.restock_suggestions()
    except Exception:
        traceback.print_exc()
        running_low = None
    selected_character_id = _app.get_selected_character_id()
    try:
        from app_routes.production_routes import _get_job_slots_for_active_characters
        job_slots = (_get_job_slots_for_active_characters(selected_character_id)
                     if selected_character_id else [])
    except Exception:
        traceback.print_exc()
        job_slots = []

    return render_template(
        "report.html",
        active_page="overview",
        profit_range=profit_range,
        profit_ranges=report_module.REPORT_RANGES,
        profit_range_label=dict((k, l) for k, l, _d in report_module.REPORT_RANGES)[profit_range],
        profit_series=profit_series,
        spark=_build_sparklines(profit_series),
        items=items,
        # The template needs to know whether a WINDOW is in force, not
        # which one: profit and broker fees are dated differently (sale
        # closed vs order posted), so a windowed view can show a sale
        # without the fee that paid for it. Passed as the cutoff rather
        # than compared against the string "all" in the template, so a
        # renamed range key cannot quietly switch the explanation off.
        since=since,
        realized_rows=realized_rows,
        realized_total=realized_total,
        realized_error=realized_error,
        realized_instant_hours=__import__("standing_orders").INSTANT_FLIP_HOURS,
        grand_total_net=grand_total_net,
        broker_fees=broker_fees,
        untracked_sell_fees=untracked_sell_fees,
        counted_broker_fees=counted_broker_fees,
        unattributed_broker_fees=unattributed_broker_fees,
        items_broker_fee_total=items_broker_fee_total,
        fees_not_reflected_in_items=fees_not_reflected_in_items,
        found=found,
        effective_fee_rate=effective_fee_rate,
        final_total=grand_total_net - counted_broker_fees,
        holdings=holdings,
        holdings_value=holdings_value,
        holdings_reconciled=holdings_reconciled,
        holdings_fee_rate_source=holdings_fee_rate_source,
        personal_holdings=personal_holdings,
        personal_holdings_value=personal_holdings_value,
        order_summary=order_summary,
        order_alerts=order_alerts,
        # False until any order has been compared with the market: a count
        # of zero undercuts would otherwise read as good news.
        prices_checked=bool(known_statuses) or not order_statuses,
        below_breakeven=below_breakeven,
        running_low=running_low,
        job_slots=job_slots,
        character_data_status=_app.get_character_data_status(),
    )


@_app.app.route("/contracts")
def contracts_page():
    """
    What the contract capture layer has got (the maintainer, 2026-11-30: "Where is
    the contract section in the app?").

    The capture has been running since the scope was granted and was
    readable only through `diagnose_blueprint.py --contracts` until now.
    This page shows the same figures from the same place --
    contracts.summary() -- rather than querying again here: the totals
    include a reconciliation check on each other, and two
    implementations of numbers that check each other is exactly the
    arrangement that lets them disagree.

    TIMESTAMPS ARE FORMATTED HERE, not in the template. Same reason the
    rest of this app formats server-side: a view that does its own
    arithmetic or date handling drifts from the code that produced the
    value, and the drift is invisible until someone reads two screens
    side by side.
    """
    import contracts as _contracts

    summary = _contracts.summary()

    # Epoch seconds to something readable, in local time, because that
    # is the clock the user is looking at when they ask "did this run?".
    for row in summary.get("sync") or []:
        synced = row.get("synced_at")
        row["synced_text"] = (
            time.strftime("%Y-%m-%d %H:%M", time.localtime(synced))
            if synced else None)

    kind = (request.args.get("kind") or "").strip() or None
    status = (request.args.get("status") or "").strip() or None
    # Filter values come from what is actually STORED, not a hardcoded
    # list: ESI can add a contract type or state, and a dropdown that
    # cannot select a row the table contains is worse than no dropdown.
    kinds = sorted({r["type"] for r in summary.get("by_type_status") or []
                    if r["type"] and r["type"] != "?"})
    statuses = sorted({r["status"] for r in summary.get("by_type_status") or []
                       if r["status"] and r["status"] != "?"})
    if kind and kind not in kinds:
        kind = None
    if status and status not in statuses:
        status = None

    limit = 200
    rows = _contracts.recent(limit=limit, kind=kind, status=status)

    return render_template(
        "contracts.html",
        active_page="contracts",
        summary=summary,
        rows=rows,
        limit=limit,
        kinds=kinds,
        statuses=statuses,
        selected_kind=kind,
        selected_status=status,
        any_copies=any(i.get("is_copy") or i.get("is_original")
                       for r in rows for i in r["items"]),
    )


@_app.app.route("/holdings/tag", methods=["POST"])
def holdings_tag():
    """
    Marks a type_id "Personal / Not for sale" -- see
    report.tag_personal_holding's docstring. Called by the "Mark as
    personal" button on a Current Holdings row; redirects straight back
    to the report, where that row will now show up in the Personal
    Holdings panel instead.
    """
    type_id = request.form.get("type_id", type=int)
    if type_id is not None:
        tag_personal_holding(type_id)
    if request.form.get("back") == "unlisted":
        return redirect(url_for("orders_unlisted", hub=request.form.get("hub")))
    # Carry the Overview's selected time range back with us (2026-10-04).
    # Without this, acting on the page -- Refresh Now, the auto-refresh
    # checkbox, Mark as personal -- silently dropped you back to All time,
    # which both loses the view and contradicts the feature's own point that
    # the range lives in the URL so a view is bookmarkable. Validated the
    # same way the Overview route validates it, so a junk value in the form
    # can't be bounced back into the redirect.
    return redirect(url_for("report", **report_module.profit_range_from_referrer(request.referrer)))


@_app.app.route("/holdings/untag", methods=["POST"])
def holdings_untag():
    """Moves a type_id back into trading inventory -- see
    report.untag_personal_holding's docstring."""
    type_id = request.form.get("type_id", type=int)
    if type_id is not None:
        untag_personal_holding(type_id)
    if request.form.get("back") == "unlisted":
        return redirect(url_for("orders_unlisted", hub=request.form.get("hub")))
    # Carry the Overview's selected time range back with us (2026-10-04).
    # Without this, acting on the page -- Refresh Now, the auto-refresh
    # checkbox, Mark as personal -- silently dropped you back to All time,
    # which both loses the view and contradicts the feature's own point that
    # the range lives in the URL so a view is bookmarkable. Validated the
    # same way the Overview route validates it, so a junk value in the form
    # can't be bounced back into the redirect.
    return redirect(url_for("report", **report_module.profit_range_from_referrer(request.referrer)))
