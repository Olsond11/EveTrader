"""
event_calendar.py

A small, hand-curated calendar of EVE Online's recurring annual/seasonal
events, used by market_volatility.py to explain WHY an item might be
about to move: several of these events are well-documented drivers of
real player-market activity -- Alliance Tournament prize ships flooding
the market around broadcast weekends, Crimson Harvest's Blood Raider loot
and Halloween SKINs, seasonal gift/SKIN items during Yoiul Festival and
Guardian's Gala, and so on.

This is deliberately a plain, manually-maintained Python list rather than
anything pulled live from ESI (ESI has no "game events" endpoint) or
scraped from eveonline.com -- CCP's own announcement cadence for exact
dates (especially Alliance Tournament broadcast weekends, which move
around year to year) makes a scraper brittle. ALLIANCE_TOURNAMENT_XXII's
dates and prize ship names below were sourced from CCP's own AT XXII
announcement and prize posts on eveonline.com as of when this feature was
built (August 2026) -- update EVENTS by hand each year as CCP publishes
the next event's dev blogs, rather than trying to auto-detect it.

Every other event's `month_day_window` is a best-effort recurring range
based on past years' community/wiki accounts (see
https://wiki.eveuniversity.org/Events_and_Offers) -- these dates shift by
a week or two year to year at CCP's discretion, so treat them as
"roughly this time of year," not a guarantee. item_keywords are matched
as case-insensitive SQL LIKE substrings against the local `items` table
(and, for a couple of exact known names like this year's AT prize ships,
resolved directly via ESI if not already cached -- see
market_volatility.resolve_candidate_items). A keyword list that's empty or
turns up nothing just means market_volatility won't surface any
candidates for that event -- not an error.
"""

import datetime

EVENTS = [
    {
        "key": "alliance_tournament_xxii",
        "name": "Alliance Tournament XXII",
        "description": (
            "Prize ships (this year: the Herald and the Penitence) are awarded to "
            "participating teams by final placement, then largely end up on the "
            "player market -- new AT hulls are rare enough that both the runup to "
            "broadcast weekends and the period right after finals have historically "
            "seen sharp, high-volatility price action on AT ships specifically."
        ),
        # Sourced from CCP's AT XXII announcement + prize posts (eveonline.com,
        # August 2026). Explicit dated windows, not a recurring month/day range --
        # next year's tournament will need its own dates added by hand once CCP
        # announces them (the tournament's rough Aug-Nov slot is fairly stable
        # year to year, but exact weekends are not).
        "date_windows": [
            ("2026-08-29", "2026-08-30"),  # prelim broadcast weekend 1
            ("2026-09-05", "2026-09-06"),  # prelim broadcast weekend 2
            ("2026-09-12", "2026-09-13"),  # prelim broadcast weekend 3
            ("2026-10-31", "2026-11-01"),  # finals
        ],
        "month_day_window": None,
        "item_keywords": ["Herald", "Penitence"],
        # These are exact, full ship-hull names, not fragments -- and being
        # this year's brand new AT prize ships, they're unlikely to be in
        # anyone's local `items` cache yet. Tells
        # market_volatility.resolve_candidate_items() to fall back to a
        # direct ESI exact-name lookup when the local search finds nothing,
        # instead of just silently turning up zero candidates for this event.
        "exact_names": True,
    },
    {
        "key": "crimson_harvest",
        "name": "Crimson Harvest",
        "description": (
            "EVE's Halloween event -- Blood Raider-themed combat sites drop "
            "Deathglow/Sanguinary Savant SKINs, boosters, cerebral accelerators, "
            "and (in the final week) Blood Raider ship blueprint reward crates. "
            "The loot influx plus limited-time SKINs typically means a short "
            "supply spike on these items during the event, then a drop-off once "
            "it ends."
        ),
        "date_windows": None,
        "month_day_window": {"start": (10, 1), "end": (11, 4)},
        "item_keywords": ["Deathglow", "Sanguinary Savant", "Blood Raider"],
    },
    {
        "key": "yoiul_festival",
        "name": "Yoiul Festival / Winter Nexus",
        "description": (
            "EVE's winter holiday event -- gift crates, snowball-launcher items, "
            "and festive SKINs are handed out or made available for a limited "
            "window, which has historically produced a short-lived supply/demand "
            "spike on those specific items."
        ),
        "date_windows": None,
        "month_day_window": {"start": (12, 15), "end": (1, 5)},  # wraps year end
        "item_keywords": ["Yoiul", "Snowball"],
    },
    {
        "key": "guardians_gala",
        "name": "Guardian's Gala",
        "description": (
            "EVE's Valentine's-themed event -- Sisters of Eve gift crates and "
            "themed SKINs are the usual draw, with the same short supply-spike "
            "pattern as the other seasonal events above."
        ),
        "date_windows": None,
        "month_day_window": {"start": (2, 10), "end": (2, 20)},
        "item_keywords": ["Gala", "Valentine"],
    },
    {
        "key": "rogue_swarm_alert",
        "name": "Rogue Swarm Alert",
        "description": (
            "A combat-focused event centered on Rogue Drone activity -- Rogue "
            "Drone escalations are the historical source of \"Sentient\" faction "
            "modules, so a spike in that activity can loosen supply on those "
            "specific modules for the event's duration. Less consistently "
            "documented than the other events here -- treat this one's item "
            "linkage as a rougher guess."
        ),
        "date_windows": None,
        "month_day_window": {"start": (9, 10), "end": (9, 20)},
        "item_keywords": ["Sentient"],
    },
    {
        "key": "season_of_skills",
        "name": "Season of Skills",
        "description": (
            "A summer skill-training-focused promotional period -- bonus skill "
            "point weeks and skill extractor/injector offers are the usual "
            "content, which can move Skill Extractor/Injector market prices."
        ),
        "date_windows": None,
        "month_day_window": {"start": (7, 15), "end": (8, 15)},
        "item_keywords": ["Skill Extractor", "Skill Injector"],
    },
    {
        "key": "capsuleer_day",
        "name": "Capsuleer Day (EVE anniversary)",
        "description": (
            "EVE Online's launch anniversary celebration -- typically brings "
            "anniversary-themed SKINs and commemorative items for a limited "
            "window."
        ),
        "date_windows": None,
        "month_day_window": {"start": (5, 1), "end": (5, 10)},
        "item_keywords": ["Anniversary", "Capsuleer Day"],
    },
]


def _parse_date(s):
    return datetime.date.fromisoformat(s)


def _next_month_day_occurrence(window, reference_date):
    """
    Given a recurring {"start": (month, day), "end": (month, day)} window
    (end may be earlier in the calendar than start, meaning the window
    wraps across a year boundary -- e.g. Yoiul Festival's Dec 15 -> Jan 5),
    returns the (start_date, end_date) of whichever occurrence -- this
    year's or next year's -- is the next one at or after reference_date,
    plus whether reference_date currently falls inside it.
    """
    start_month, start_day = window["start"]
    end_month, end_day = window["end"]
    wraps = (end_month, end_day) < (start_month, start_day)

    for year_offset in (-1, 0, 1):
        year = reference_date.year + year_offset
        try:
            start = datetime.date(year, start_month, start_day)
        except ValueError:
            continue
        end_year = year + 1 if wraps else year
        try:
            end = datetime.date(end_year, end_month, end_day)
        except ValueError:
            continue

        if end >= reference_date:
            return start, end, (start <= reference_date <= end)

    # Shouldn't happen given the -1/0/1 year sweep, but fail safe rather
    # than raise if it ever does.
    return None, None, False


def get_upcoming_events(within_days=14, reference_date=None):
    """
    Returns every event in EVENTS whose next occurrence either overlaps
    `reference_date` (defaults to today) right now, or starts within the
    next `within_days` days -- each annotated with days_until_start (0 if
    already underway, negative if... shouldn't happen given the filter
    above) and days_until_end, plus which concrete window matched.

    Events with explicit date_windows (currently just the Alliance
    Tournament) are checked against EVERY listed window, not just the
    next one -- a multi-weekend event like AT XXII should surface again
    for each upcoming broadcast weekend, not just the first.
    """
    reference_date = reference_date or datetime.date.today()
    upcoming = []

    for event in EVENTS:
        matched_windows = []

        if event.get("date_windows"):
            for start_str, end_str in event["date_windows"]:
                start, end = _parse_date(start_str), _parse_date(end_str)
                days_until_start = (start - reference_date).days
                days_until_end = (end - reference_date).days
                is_active = start <= reference_date <= end
                if is_active or 0 <= days_until_start <= within_days:
                    matched_windows.append({
                        "start": start.isoformat(),
                        "end": end.isoformat(),
                        "days_until_start": max(0, days_until_start),
                        "days_until_end": days_until_end,
                        "is_active": is_active,
                    })
        elif event.get("month_day_window"):
            start, end, is_active = _next_month_day_occurrence(event["month_day_window"], reference_date)
            if start is not None:
                days_until_start = (start - reference_date).days
                days_until_end = (end - reference_date).days
                if is_active or 0 <= days_until_start <= within_days:
                    matched_windows.append({
                        "start": start.isoformat(),
                        "end": end.isoformat(),
                        "days_until_start": max(0, days_until_start),
                        "days_until_end": days_until_end,
                        "is_active": is_active,
                    })

        if matched_windows:
            upcoming.append({
                "key": event["key"],
                "name": event["name"],
                "description": event["description"],
                "item_keywords": event["item_keywords"],
                "windows": matched_windows,
            })

    upcoming.sort(key=lambda e: min(w["days_until_start"] for w in e["windows"]))
    return upcoming
