"""
digest.py -- one message a day instead of a ping per undercut.

The maintainer, 2026-10-30, step 4 of his standing-order sketch: low-touch alerts,
with a daily or weekly digest of expiring and stale orders and new
candidates.

WHY A DIGEST AND NOT MORE ALERTS. The undercut alert is an interrupt: it
fires when something just happened and it wants a decision now. Most of
what matters about a slow order is the opposite kind of fact -- an order
that has been sitting for three weeks, one that lapses on Thursday, a
spread that opened up on an item he doesn't trade yet. None of those are
urgent and all of them are easy to never notice, which is exactly the
shape of thing a scheduled summary is for and an interrupt is not.

It is a STANDALONE entry point, like run_undercut_check, and for the
same reason: it costs ESI calls (an order book per open order, and a hub
scan if candidates are included), so it happens because something
scheduled it, never because the app happened to be running.

    python digest.py                 # orders only
    python digest.py --candidates    # ...plus a scan for new ones
    python digest.py --candidates Amarr

WHAT IT REFUSES TO DO. A section that could not be built says so and
names the reason. An empty section says it is empty. The one thing it
will not do is quietly leave a section out -- a digest that silently
drops "expiring soon" on the week something expires is worse than no
digest, because by then it is being trusted.
"""
import sys

import db

# An order that has been up this long without filling is worth a look,
# whatever its return figure says -- the estimate was wrong, or the
# market moved under it.
STALE_DAYS = 21.0

# How many of each section to list. A digest that runs to forty lines
# gets skimmed, which is the same as not being sent.
SECTION_LIMIT = 8
CANDIDATE_LIMIT = 5


def build_digest(include_candidates=False, hub_name=None, isk_budget=None):
    """
    {"expiring", "stale", "underwater", "candidates", "errors"} --
    the facts, with no formatting. Separate from format_digest so the
    content can be tested without parsing a string.
    """
    import undercut_check

    out = {"expiring": [], "stale": [], "underwater": [], "candidates": [],
           "errors": [], "orders_seen": 0, "candidates_checked": None}

    try:
        statuses = undercut_check.get_order_statuses()
    except Exception as exc:
        # Named, not swallowed. "No orders expiring" and "I could not
        # read your orders" are opposite messages and must never render
        # the same way.
        out["errors"].append(f"could not read your orders: {type(exc).__name__}: {exc}")
        statuses = []

    out["orders_seen"] = len(statuses)
    for status in statuses:
        if status.get("expiring_soon"):
            out["expiring"].append(status)
        if status.get("under_breakeven"):
            out["underwater"].append(status)
        on_market = status.get("on_market_days")
        if on_market is not None and on_market >= STALE_DAYS:
            out["stale"].append(status)

    # Soonest first, longest-standing first, worst underwater first --
    # each section ordered by the thing that makes it a section.
    out["expiring"].sort(key=lambda s: s.get("days_left") if s.get("days_left") is not None else 1e9)
    out["stale"].sort(key=lambda s: -(s.get("on_market_days") or 0))
    out["underwater"].sort(key=lambda s: s.get("breakeven_gap") or 0)

    if include_candidates:
        import standing_orders

        hub = hub_name or _default_hub()
        try:
            found = standing_orders.find_standing_candidates(
                hub, isk_budget=isk_budget)
            out["candidates"] = found["results"][:CANDIDATE_LIMIT]
            out["candidates_checked"] = found["pool_checked"]
            out["candidate_hub"] = hub
        except Exception as exc:
            out["errors"].append(
                f"candidate scan at {hub} failed: {type(exc).__name__}: {exc}")
    return out


# app.py's own fallback, duplicated deliberately -- see _default_hub.
_FALLBACK_HUB = "Dodixie"
_DEFAULT_HUB_SETTING_KEY = "default_hub"


def _default_hub():
    """
    The saved default hub, read WITHOUT importing app.

    This used to call app.get_default_hub(), which looks harmless and is
    not: importing app starts the background watchers. Its
    _START_BACKGROUND_WATCHERS is deliberately true whenever the module
    is merely imported rather than run (see the comment on it), so a
    one-shot `python digest.py` was quietly starting the alert watcher --
    which sweeps every hub pair against ESI every five minutes -- and the
    character-data watcher, in a process whose whole job is to print one
    message. Unattended ESI traffic nobody asked for, and a duplicate
    refresh racing the real app if it happened to be running too.

    So this reads the setting straight from db, with the same key and the
    same fallback app.get_default_hub uses. That IS a second copy of a
    three-line lookup, which this project normally refuses -- but the
    alternative is a module-level import with side effects, and the
    lookup is a settings read with a default rather than arithmetic that
    can silently disagree. If the key or the fallback ever changes in
    app.py, change it here.
    """
    # Guarded, as the version before it was: this runs before the first
    # try/except in build_digest, so an unreadable settings table here
    # would take the whole digest down rather than costing it one
    # section. Dropping that guard while fixing the import was caught by
    # the test's own probe, which runs with no database at all.
    try:
        from arbitrage_calculator import TRADE_HUBS

        saved = db.get_setting(_DEFAULT_HUB_SETTING_KEY)
        return saved if saved in TRADE_HUBS else _FALLBACK_HUB
    except Exception:
        return _FALLBACK_HUB


def _order_line(status, suffix=""):
    name = status.get("name") or f"type {status.get('type_id')}"
    return f"- {name}{suffix}"


def format_digest(digest, period="Daily"):
    """One Discord message. Markdown, because that is what the webhook
    renders and the undercut alert already uses it."""
    lines = [f"**{period} order digest** -- {digest['orders_seen']} open order(s)"]

    expiring = digest["expiring"]
    lines.append("")
    lines.append(f"__Expiring soon__ ({len(expiring)})")
    if not expiring:
        lines.append("- nothing lapsing in the next couple of days")
    for status in expiring[:SECTION_LIMIT]:
        days_left = status.get("days_left")
        when = f" -- {days_left:.1f}d left" if days_left is not None else " -- expiry unknown"
        lines.append(_order_line(status, when))

    stale = digest["stale"]
    lines.append("")
    lines.append(f"__Standing a long time__ ({len(stale)})")
    if not stale:
        lines.append(f"- nothing up longer than {STALE_DAYS:.0f} days")
    for status in stale[:SECTION_LIMIT]:
        days = status.get("on_market_days") or 0
        # "At least", always: ESI resets `issued` on every modification,
        # so the app's own earliest sighting is a lower bound and saying
        # otherwise would quote an estimate as a fact.
        suffix = f" -- up at least {days:.0f}d"
        standing = status.get("standing") or {}
        if standing.get("return_per_day") is not None:
            suffix += f", {standing['return_per_day'] * 100:.2f}%/day"
        lines.append(_order_line(status, suffix))

    underwater = digest["underwater"]
    if underwater:
        lines.append("")
        lines.append(f"__Below your floor__ ({len(underwater)})")
        for status in underwater[:SECTION_LIMIT]:
            gap = status.get("breakeven_gap")
            suffix = f" -- {gap:,.2f} under breakeven" if gap is not None else ""
            lines.append(_order_line(status, suffix))

    if digest["candidates"] or digest.get("candidate_hub"):
        hub = digest.get("candidate_hub", "")
        lines.append("")
        lines.append(f"__Worth a standing order at {hub}__ ({len(digest['candidates'])})")
        if not digest["candidates"]:
            lines.append("- nothing cleared the filters today")
        for row in digest["candidates"]:
            lines.append(
                f"- {row['name']} -- {row['return_per_day'] * 100:.2f}%/day, "
                f"{row['cycle_days']:.0f}d cycle, "
                f"{row['total_capital_required']:,.0f} ISK")

    # Errors last and never omitted: a digest that quietly drops a
    # section is a digest that lies by the time it is trusted.
    for error in digest["errors"]:
        lines.append("")
        lines.append(f"__Could not build a section__: {error}")

    return "\n".join(lines)


def send_digest(include_candidates=False, hub_name=None, period="Daily"):
    import undercut_check

    digest = build_digest(include_candidates=include_candidates, hub_name=hub_name)
    message = format_digest(digest, period=period)
    print(message)
    return undercut_check.post_to_discord(message)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:]]
    want_candidates = "--candidates" in args
    hub = next((a for a in args if not a.startswith("--")), None)
    weekly = "--weekly" in args
    send_digest(include_candidates=want_candidates, hub_name=hub,
                period="Weekly" if weekly else "Daily")
