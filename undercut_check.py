import os
import re
import time
import traceback
import requests
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from dotenv import load_dotenv
import db
from db import get_connection, get_primary_character_id
from auth import get_token
from esi_client import get_headers, BASE_URL
from esi_client import fetch_item_names, store_items, unnamed_type_ids
import market_browser
import market_universe
import price_tick
# NOTE: station_trading is intentionally NOT imported at module level here.
# arbitrage_calculator imports get_item_name from THIS module, and
# station_trading imports from arbitrage_calculator -- so an eager
# `import station_trading` up here creates a cycle (undercut_check ->
# station_trading -> arbitrage_calculator -> undercut_check) that fails at
# startup with "cannot import name 'get_item_name' from partially
# initialized module". Importing it lazily, inside the functions that
# actually use it below, sidesteps the cycle since by the time those run
# every module involved has already finished loading.

# Every request this module makes to ESI goes through here so none of them
# can hang forever. requests has NO default timeout -- if ESI accepts the
# TCP connection but is slow to respond (which is exactly what a Gateway
# Timeout upstream looks like from our side), a call with no timeout can
# block for minutes, which is what made the whole Overview/Orders page
# feel like it had stopped loading entirely rather than just erroring.
ESI_REQUEST_TIMEOUT = 10

load_dotenv()
DISCORD_WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL")


# Where the last orders fetch's ESI cache headers are kept. The maintainer,
# 2026-10-28: "I update orders and it seems to take quite a while to
# update. Can you check this logic?"
#
# The app-side chain is fine -- the watcher ticks every five minutes, the
# My Orders page refreshes on view, and both respect the same TTL. What
# neither we nor he could see is what ESI itself is willing to hand back:
# this endpoint is served from CCP's own cache, and polling it more often
# than that cache turns over returns the same payload no matter how many
# times you ask.
#
# ESI says so in every response, in `Expires` and `Last-Modified`, and
# this function threw both away. Now they are recorded, so "why is my
# reprice not showing" is answerable from his own data instead of from
# anyone's memory of what the cache timer is.
ORDERS_ESI_EXPIRES_KEY = "orders_esi_expires"
ORDERS_ESI_LAST_MODIFIED_KEY = "orders_esi_last_modified"
ORDERS_ESI_FETCHED_AT_KEY = "orders_esi_fetched_at"


def _record_orders_cache_headers(resp):
    """Best-effort: a header problem must never fail the orders sync."""
    try:
        import db

        db.set_setting(ORDERS_ESI_EXPIRES_KEY, resp.headers.get("Expires") or "")
        db.set_setting(ORDERS_ESI_LAST_MODIFIED_KEY,
                       resp.headers.get("Last-Modified") or "")
        db.set_setting(ORDERS_ESI_FETCHED_AT_KEY, str(time.time()))
    except Exception:
        pass


def fetch_character_orders(character_id, token):
    url = f"{BASE_URL}/characters/{character_id}/orders/"
    resp = requests.get(url, headers=get_headers(token), timeout=ESI_REQUEST_TIMEOUT)
    resp.raise_for_status()
    _record_orders_cache_headers(resp)
    return resp.json()


def get_orders_cache_status():
    """
    What ESI last said about its own copy of his orders:
    {"expires", "last_modified", "fetched_at", "seconds_until_expiry",
     "cache_window_seconds"}, or None if orders have never been fetched.

    cache_window_seconds is Expires minus Last-Modified -- CCP's cache
    timer for this endpoint, read off the response rather than assumed.
    It is the number that decides how quickly a reprice can possibly
    show up here, and no amount of polling can beat it.
    """
    import db
    from email.utils import parsedate_to_datetime

    fetched_at = db.get_setting(ORDERS_ESI_FETCHED_AT_KEY)
    expires = db.get_setting(ORDERS_ESI_EXPIRES_KEY)
    last_modified = db.get_setting(ORDERS_ESI_LAST_MODIFIED_KEY)
    if not fetched_at:
        return None

    def parse(value):
        try:
            return parsedate_to_datetime(value) if value else None
        except (TypeError, ValueError):
            return None

    expires_at = parse(expires)
    modified_at = parse(last_modified)
    now = datetime.now(timezone.utc)
    return {
        "expires": expires or None,
        "last_modified": last_modified or None,
        "fetched_at": float(fetched_at),
        # The ABSOLUTE moment it expires, as epoch seconds. The page
        # counts down against this rather than decrementing the
        # seconds_until_expiry below once a second: a tab left open, a
        # throttled background timer or a laptop coming out of sleep all
        # make a decrementing counter drift away from the truth, and a
        # clock that lies about staleness is worse than no clock on a
        # page whose whole subject is staleness.
        "expires_epoch": expires_at.timestamp() if expires_at else None,
        "seconds_until_expiry": ((expires_at - now).total_seconds()
                                 if expires_at else None),
        "cache_window_seconds": ((expires_at - modified_at).total_seconds()
                                 if expires_at and modified_at else None),
    }


def store_character_orders(orders):
    conn = get_connection()
    cur = conn.cursor()

    current_order_ids = {o["order_id"] for o in orders}

    # remove orders that are no longer active (filled/cancelled)
    cur.execute("SELECT order_id FROM character_orders")
    existing_ids = {row[0] for row in cur.fetchall()}
    stale_ids = existing_ids - current_order_ids
    detected_at = datetime.now(timezone.utc).isoformat()
    for stale_id in stale_ids:
        # The last chance to write down where it was (market_share.py). Until
        # 2026-12-25 nobody did, and something he had tried to sell at Dodixie
        # and then taken to Jita looked like it hadn't sold at Jita.
        cur.execute("UPDATE order_change_log SET gone_at = ?, region_id = "
                    "(SELECT region_id FROM character_orders WHERE order_id = ?) WHERE order_id = ?",
                    (detected_at, stale_id, stale_id))
        cur.execute("DELETE FROM character_orders WHERE order_id = ?", (stale_id,))

    # Snapshot what we already had on file for each order BEFORE
    # overwriting it below, so we can notice (and log) if price, quantity,
    # or ESI's own "issued" timestamp changed since the last sync -- see
    # order_change_log's schema comment in Schema.sql for why this exists.
    cur.execute("SELECT order_id, price, volume_remain, issued FROM character_orders")
    previous_by_order_id = {
        row[0]: {"price": row[1], "volume_remain": row[2], "issued": row[3]}
        for row in cur.fetchall()
    }

    # insert new orders, or update existing ones WITHOUT touching last_alerted_price
    for o in orders:
        order_id = o["order_id"]
        new_price = o["price"]
        new_volume_remain = o.get("volume_remain")
        new_issued = o.get("issued")

        previous = previous_by_order_id.get(order_id)
        # Three cases:
        #  - previous is None: an order_id we have genuinely never seen
        #    before -- its creation, which is itself worth logging (with
        #    old_* all NULL) since character_orders DELETES this row the
        #    moment the order fills or cancels, and without a permanent
        #    record here we'd lose its type_id/issued mapping forever
        #    right when we'd want it most (matching its lifetime's broker
        #    fees, including the creation fee, after the fact).
        #  - previous exists but previous["issued"] is None: this is an
        #    order that was ALREADY open before the volume_remain/issued
        #    columns existed (migration artifact, both NULL from the
        #    ALTER TABLE default) -- NOT a real creation event, so don't
        #    fabricate one; we genuinely don't know this order's true
        #    creation fee/timestamp, and logging a fake baseline here
        #    would misattribute a real fee to the wrong moment.
        #  - previous exists with a real issued value: a normal
        #    already-tracked order -- log only if something changed.
        if previous is None:
            should_log = True
        elif previous["issued"] is not None:
            should_log = (
                previous["price"] != new_price
                or previous["volume_remain"] != new_volume_remain
                or previous["issued"] != new_issued
            )
        else:
            should_log = False

        if should_log:
            # An order's side never changes over its life, so this is just
            # today's is_buy_order for order_id -- but it's written into
            # every log row (not just looked up once) so it survives past
            # the point character_orders deletes this order_id entirely.
            # See Schema.sql's order_change_log comment for why that
            # matters (report.get_broker_fees_by_type_id needs it to tell
            # a buy order's fee apart from a sell order's, for orders that
            # have since closed).
            cur.execute("""
                INSERT INTO order_change_log
                (order_id, type_id, detected_at, old_price, new_price,
                 old_volume_remain, new_volume_remain, old_issued, new_issued,
                 is_buy_order)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                order_id, o["type_id"], detected_at,
                previous["price"] if previous else None,
                new_price,
                previous["volume_remain"] if previous else None,
                new_volume_remain,
                previous["issued"] if previous else None,
                new_issued,
                int(o.get("is_buy_order", False)),
            ))

        cur.execute("""
            INSERT INTO character_orders
            (order_id, type_id, is_buy_order, price, volume_remain, issued, duration,
             location_id, region_id, last_alerted_price)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
            ON CONFLICT(order_id) DO UPDATE SET
                price = excluded.price,
                volume_remain = excluded.volume_remain,
                issued = excluded.issued,
                duration = excluded.duration,
                type_id = excluded.type_id,
                location_id = excluded.location_id,
                region_id = excluded.region_id
        """, (
            order_id, o["type_id"], int(o.get("is_buy_order", False)),
            new_price, new_volume_remain, new_issued, o.get("duration"),
            o["location_id"], o["region_id"]
        ))

    conn.commit()
    conn.close()


# Orders sitting in one of the 5 major hub regions can OPPORTUNISTICALLY
# reuse Station Trading's shared, unfiltered order-book cache
# (station_trading.peek_full_hub_caches(), backed by
# market_universe.build_all_hub_caches(allowed_type_ids=None)) instead of
# each order hitting ESI's /markets/{region_id}/orders/ endpoint on its
# own -- but ONLY when that cache happens to already be warm. This module
# deliberately never calls station_trading.get_or_build_full_hub_caches()
# (the version that builds/refreshes it), because that call fetches EVERY
# page of EVERY item across all 5 regions in one burst -- a version of
# this app that did that from here 429'd against ESI's market-orders rate
# limit (live since Feb 24 2026) even with the retry/backoff already in
# place, because the whole page (Overview or My Orders) has nothing else
# to fall back to if that single giant call fails. Station Trading can
# afford to pay for that fetch on its own schedule; My Orders/Overview
# should only ever be a free rider on it, never the one to trigger it.
#
# When the shared cache isn't warm (or doesn't have this exact type_id --
# it's unfiltered, so a genuine miss there just means "no orders of this
# type anywhere in the region"), this falls back to asking for the one
# item, through market_browser like every other single-item lookup. Until
# 2026-12-22 this module had a copy of that fetch of its own, which read
# only the first page and took no notice of the rate limit.
_HUB_NAME_BY_REGION = {region_id: name for name, region_id in market_universe.HUBS.items()}


def _shared_hub_book(region_id, type_id):
    """This item's orders from the shared hub cache, or None if it has nothing to say."""
    hub_name = _HUB_NAME_BY_REGION.get(region_id)
    if hub_name is None:
        return None
    import station_trading  # lazy -- see import-cycle note near the top of this file
    hub_caches = station_trading.peek_full_hub_caches()
    if hub_caches is None:
        return None
    entry = hub_caches.get(hub_name, {}).get(type_id)
    return entry["buy"] + entry["sell"] if entry else []


def get_order_book_for_check(region_id, type_id):
    """
    Competing-order lookup shared by find_undercuts() and
    _fetch_one_order_status(). See module comment above: this only ever
    READS the shared hub cache, never builds it, and falls back to a live
    fetch of the one item whenever the shared cache can't answer.
    """
    book = _shared_hub_book(region_id, type_id)
    if book is not None:
        return book
    # Shared cache isn't warm right now -- ask for the one item instead of
    # forcing a rebuild.
    return market_browser.fetch_region_order_book(region_id, type_id)


# How old a price check the Overview will still show.
KNOWN_PRICES_MAX_AGE_SECONDS = 1800


def known_order_statuses():
    """
    get_order_statuses, without asking ESI for anything.

    For the Overview, whose "undercut" list is one item among several. It
    used to run the full check, one ESI request per order, before it could
    draw anything; fifty orders held the page up for ten to sixteen
    seconds after each refresh (2026-12-22). The refresh now does that
    check itself and this reads the result. An order nobody has checked
    yet comes back status_unknown.
    """
    return get_order_statuses(ask_esi=False)


# Set by find_undercuts on every run: how many real undercuts were
# deliberately NOT alerted on, and why. Read by the Discord message and
# the digest, so a quiet alert channel can be told apart from a broken
# one -- the same reason the running-low panel lists what it held back.
LAST_SUPPRESSED = {"below_tolerance": 0, "under_floor": 0}


def find_undercuts():
    """
    Undercuts worth telling him about -- which is not the same as all of
    them (the maintainer, 2026-10-30, step 4: an undercut tolerance and a margin
    floor).

    TWO REASONS TO STAY QUIET, and they are different claims:

      * The undercut is trivial. Somebody went 0.01 ISK under you. The
        alert used to fire on that, and acting on it costs a relist fee
        to defend a hundredth of an ISK. db.get_undercut_tolerance_pct
        is how far under you someone has to go before it counts.

      * You cannot profitably follow. Beating them would put your price
        below your own breakeven, so the only honest response is to let
        the stock sit or take the loss deliberately -- neither of which
        is urgent, and neither of which is what a ping at 2am suggests.
        Off via db.set_alert_respect_floor(False).

    Suppressions are COUNTED, in LAST_SUPPRESSED, never silently
    dropped. A channel that has gone quiet because nothing is happening
    and one that has gone quiet because the thresholds are wrong look
    identical otherwise.
    """
    import report

    tolerance_pct = db.get_undercut_tolerance_pct()
    respect_floor = db.get_alert_respect_floor()
    try:
        breakeven_by_type = report.get_breakeven_by_type(listed_only=True)
    except Exception:
        # Same policy as everywhere else this figure is used: a floor
        # that cannot be computed is a missing floor, not a reason to
        # stop alerting. Without it the floor rule simply does not fire.
        breakeven_by_type = {}

    suppressed = {"below_tolerance": 0, "under_floor": 0}
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT order_id, type_id, is_buy_order, price, location_id, region_id, last_alerted_price
        FROM character_orders
    """)
    my_orders = cur.fetchall()

    own_order_ids = {row[0] for row in my_orders}
    undercuts = []

    for order_id, type_id, is_buy_order, my_price, location_id, region_id, last_alerted_price in my_orders:
        book = get_order_book_for_check(region_id, type_id)

        best_competing_price = _best_competing_price(
            book, location_id, order_id, is_buy_order, own_order_ids)

        if best_competing_price is None:
            # Nothing to compare against right now (e.g. the last other
            # order in this book just filled/cancelled). Fall through to
            # the same "no longer undercut" reset below rather than
            # `continue`-ing past it, so a stale last_alerted_price from an
            # earlier undercut doesn't linger forever once there's nothing
            # left to have been undercut by.
            am_undercut = False
        elif is_buy_order:
            am_undercut = best_competing_price > my_price
        else:
            am_undercut = best_competing_price < my_price

        if am_undercut and best_competing_price != last_alerted_price:
            # How far under you they actually went, as a share of your
            # own price. A percentage, not an ISK gap: 0.01 ISK off a
            # stack of Tritanium and 0.01 ISK off a battleship are not
            # the same event, and an ISK threshold would treat them so.
            undercut_pct = (abs(best_competing_price - my_price) / my_price * 100
                            if my_price else 0.0)
            if undercut_pct < tolerance_pct:
                suppressed["below_tolerance"] += 1
                continue

            # Could you even follow them? Only meaningful on the sell
            # side -- a buy order has no breakeven, and showing one
            # against a bid would invite reading it as a ceiling.
            follow_price = None
            can_follow = None
            floor = breakeven_by_type.get(type_id)
            if not is_buy_order and floor is not None:
                follow_price = price_tick.next_below(best_competing_price)
                can_follow = follow_price >= floor
                if respect_floor and not can_follow:
                    suppressed["under_floor"] += 1
                    # Deliberately does NOT update last_alerted_price:
                    # the undercut is real and unanswered, and if the
                    # floor later moves (stock bought cheaper, fees
                    # changed) it should alert then rather than having
                    # been quietly marked as handled.
                    continue

            undercuts.append({
                "order_id": order_id,
                "type_id": type_id,
                "is_buy_order": is_buy_order,
                "my_price": my_price,
                "competing_price": best_competing_price,
                "undercut_pct": undercut_pct,
                "breakeven": floor,
                "follow_price": follow_price,
                "can_follow": can_follow,
            })
            cur.execute("""
                UPDATE character_orders SET last_alerted_price = ?
                WHERE order_id = ?
            """, (best_competing_price, order_id))
        elif not am_undercut and last_alerted_price is not None:
            # You're no longer undercut (you requoted, the competing order
            # went away, or it filled/cancelled) -- clear the alert marker.
            # Without this, last_alerted_price sticks at whatever price you
            # were last alerted for, and if a competitor undercuts you
            # again later at that EXACT same price (very common -- prices
            # tend to gravitate back to round/psychological numbers), the
            # `best_competing_price != last_alerted_price` check above
            # would silently suppress what is genuinely a brand-new
            # undercut you haven't responded to yet.
            cur.execute("""
                UPDATE character_orders SET last_alerted_price = NULL
                WHERE order_id = ?
            """, (order_id,))

    conn.commit()
    conn.close()
    global LAST_SUPPRESSED
    LAST_SUPPRESSED = suppressed
    return undercuts


def get_item_name(type_id):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT name FROM items WHERE type_id = ?", (type_id,))
    row = cur.fetchone()
    conn.close()
    return row[0] if row else f"type_id {type_id}"


# Discord refuses a message over 2000 characters outright, so a long
# one does not arrive truncated -- it does not arrive at all. The digest
# is the realistic way to hit this.
DISCORD_MAX_CHARS = 1900


def post_to_discord(message):
    """
    Send one message to the configured webhook. Returns True when it
    went, False when there is no webhook or Discord refused it.

    One copy, shared by the undercut alert and the digest: the second
    place that needed to post was the moment to stop having the webhook
    handling live inside one caller.
    """
    if not DISCORD_WEBHOOK_URL:
        print("No Discord webhook URL configured -- skipping.")
        return False
    if not message:
        return False
    if len(message) > DISCORD_MAX_CHARS:
        # Cut on a line boundary and say so, rather than letting Discord
        # reject the whole thing and reporting nothing at all.
        kept = message[:DISCORD_MAX_CHARS].rsplit("\n", 1)[0]
        message = kept + "\n_(trimmed -- more than Discord will take in one message.)_"
    resp = requests.post(DISCORD_WEBHOOK_URL, json={"content": message},
                         timeout=ESI_REQUEST_TIMEOUT)
    print(f"Discord response status: {resp.status_code}")
    if resp.status_code >= 300:
        print(f"Discord error: {resp.text}")
        return False
    return True


def send_discord_alert(undercuts):
    if not undercuts:
        return

    lines = ["**Undercut Alert**"]
    for u in undercuts:
        name = get_item_name(u["type_id"])
        order_kind = "buy" if u["is_buy_order"] else "sell"
        line = (f"- {name} ({order_kind}): your {u['my_price']:,.2f} vs "
                f"competing {u['competing_price']:,.2f}")
        pct = u.get("undercut_pct")
        if pct:
            line += f" ({pct:.1f}% under)"
        # Say whether following is even possible. An alert that only
        # reports the undercut leaves the actual decision -- follow, or
        # hold -- to be worked out at whatever hour it arrives.
        if u.get("can_follow") is False:
            line += f" -- below your {u['breakeven']:,.2f} floor, can't follow"
        elif u.get("can_follow") and u.get("follow_price"):
            line += f" -- can follow to {u['follow_price']:,.2f}"
        lines.append(line)

    quiet = sum(LAST_SUPPRESSED.values())
    if quiet:
        # So a quiet channel can be told from a broken one.
        parts = []
        if LAST_SUPPRESSED.get("below_tolerance"):
            parts.append(f"{LAST_SUPPRESSED['below_tolerance']} too small to matter")
        if LAST_SUPPRESSED.get("under_floor"):
            parts.append(f"{LAST_SUPPRESSED['under_floor']} unfollowable")
        lines.append(f"_({' and '.join(parts)}, not listed.)_")

    post_to_discord("\n".join(lines))


def sync_character_orders(char_id, token):
    """
    Fetches your current market orders from ESI and writes them into
    character_orders -- the "my price" / volume_remain / issued data
    get_order_statuses() reads for the My Orders page, and (via
    store_character_orders' change-log rows) what the broker-fee
    attribution in report.py depends on.

    This is the shared sync step behind both run_undercut_check() (which
    additionally checks for undercuts and can send a Discord alert -- see
    below) and app._refresh_character_data() (which calls just this, on
    the app's own 5-minute background watcher and "Refresh Now" button).

    Before this existed, the ONLY thing that ever called
    fetch_character_orders/store_character_orders was
    run_undercut_check() itself, which in turn only ever ran when
    undercut_check.py was executed standalone (see the __main__ block
    below) -- never from the running Flask app. That meant character_orders
    (and My Orders' entire "my price" column) went stale the moment you
    stopped running that script by hand, no matter how often you refreshed
    the page or clicked "Refresh Now" -- neither of those touched this
    table at all. Wiring this into _refresh_character_data() is the fix.
    """
    orders = fetch_character_orders(char_id, token)

    new_type_ids = unnamed_type_ids({o["type_id"] for o in orders})
    if new_type_ids:
        store_items(fetch_item_names(new_type_ids))

    store_character_orders(orders)

    # Keep daily market history current for the items he holds orders
    # in, so the standing-order columns have a volume to divide by.
    # Here rather than on a page render: this is already an ESI cycle on
    # a timer, and ensure_history_synced has its own 24-hour guard, so
    # it actually fetches at most once a day per item. Best-effort --
    # orders are what this function is for.
    try:
        import standing_orders

        standing_orders.sync_order_market_history([
            {"region_id": o.get("region_id"), "type_id": o.get("type_id")}
            for o in orders
        ])
    except Exception:
        print("Order sync: market-history top-up failed --")
        traceback.print_exc()

    return orders


def run_undercut_check():
    """
    Standalone entry point (see __main__ below): syncs character_orders
    the same way sync_character_orders() does, then additionally checks
    for undercuts and sends a Discord alert if configured
    (DISCORD_WEBHOOK_URL). Kept separate from sync_character_orders()
    since the app's own automatic refresh cycle intentionally does NOT
    send Discord alerts -- that stays an explicit, standalone action
    (run this file directly, or wire it into your own scheduler) rather
    than something that starts firing on a timer just because the app
    also happens to now keep character_orders itself in sync.
    """
    # Orders/undercut-checking is trading data -- stays on the primary
    # (trading) character only, per the maintainer's 2026-08-29 direction (see
    # MULTI_CHARACTER_PLAN.md) -- not something every logged-in character
    # participates in.
    char_id = get_primary_character_id()
    if char_id is None:
        raise RuntimeError("No primary character set up yet -- log in from the Characters page first.")
    token = get_token(char_id)

    sync_character_orders(char_id, token)

    undercuts = find_undercuts()
    if undercuts:
        send_discord_alert(undercuts)
        print(f"Found {len(undercuts)} undercut(s), alert sent.")
    else:
        print("No undercuts found.")
def _best_competing_price(book, location_id, order_id, is_buy_order, own_order_ids=()):
    """
    The price to beat at ONE location, or None when nobody else is there.

    own_order_ids are all of your orders, not just this one: with two
    orders up for the same item, the dearer used to read as undercut by the
    cheaper, which is you.

    None is the whole point. The caller used to substitute your own price
    for this, which made "nobody to compare against" render exactly like
    "you are winning" -- a column that only ever moved when you moved it,
    and no way to tell the two apart (the maintainer, 2026-10-05: "it doesn't seem to
    be updating"). A missing competitor is now a missing number.

    Direction is per side and not symmetric: a BUY order is beaten by a
    HIGHER bid (that buyer gets the stock first), a SELL order by a LOWER
    ask.
    """
    competing = [
        o for o in book
        if o["location_id"] == location_id
        and bool(o.get("is_buy_order", False)) == bool(is_buy_order)
        and o["order_id"] != order_id
        and o["order_id"] not in own_order_ids
    ]
    if not competing:
        return None
    return max(o["price"] for o in competing) if is_buy_order else min(o["price"] for o in competing)


def _compare_against_hubs(type_id, order_id, is_buy_order, my_price, own_location_id, compare_hubs,
                          own_order_ids=()):
    """
    What the same order would be up against at each selected trade hub.

    This exists because WHERE YOU BUY AND WHERE YOU SELL NEED NOT BE THE
    SAME PLACE. The maintainer buys in a cheap player structure and sells out of
    Dodixie; his bids are only ever contested by Dodixie's bids, since
    that's where the sellers he's bidding for actually are. Comparing an
    order solely against its own location answers a question nobody asked.

    ALWAYS one entry per requested hub, in order -- including the hub that
    IS this order's own station, which comes back flagged is_own_location
    rather than omitted. Omitting it was a real bug caught in a screenshot:
    the table's headers come from the hub selection while the cells came
    from this list, so a dropped entry shifted every later cell one column
    left, and a sell order at Dodixie rendered its "Open in EVE" button
    under "Building". Headers and cells now can't disagree by construction.

    Each hub costs one order-book lookup, which is free when the shared
    hub cache is warm (see get_order_book_for_check) and otherwise a
    60s-cached single-type fetch. Keep the selection small and this is
    cheap; tick all five and it's five lookups per order.
    """
    import station_trading  # lazy -- see the import-cycle note near the top of this file

    comparisons = []
    for hub_name in compare_hubs:
        station_id = station_trading.HUB_STATIONS.get(hub_name)
        hub_region_id = market_universe.HUBS.get(hub_name)
        if station_id is None or hub_region_id is None:
            comparisons.append({"hub": hub_name, "best_price": None, "beats_you": False,
                                "unknown": True, "is_own_location": False})
            continue
        if station_id == own_location_id:
            # This order already lives here; the Best Price column beside it
            # is this comparison. A placeholder, not a second copy.
            comparisons.append({"hub": hub_name, "best_price": None, "beats_you": False,
                                "unknown": False, "is_own_location": True})
            continue
        try:
            hub_book = get_order_book_for_check(hub_region_id, type_id)
        except Exception:
            comparisons.append({"hub": hub_name, "best_price": None, "beats_you": False,
                                "unknown": True, "is_own_location": False})
            continue
        best = _best_competing_price(hub_book, station_id, order_id, is_buy_order, own_order_ids)
        if best is None:
            beats_you = False
        elif is_buy_order:
            beats_you = best > my_price      # someone there is bidding higher
        else:
            beats_you = best < my_price      # someone there is asking less
        comparisons.append({"hub": hub_name, "best_price": best, "beats_you": beats_you,
                            "unknown": False, "is_own_location": False})
    return comparisons


def _fetch_one_order_status(order_row, compare_hubs=(), own_order_ids=(), ask_esi=True):
    (order_id, type_id, name, is_buy_order, my_price, location_id, region_id,
     volume_remain, issued, duration) = order_row

    # ESI's order-book endpoint occasionally 5xxs, or (what actually caused
    # the page to just hang instead of erroring) is slow enough to time
    # out -- neither is our fault, and one flaky/slow order out of many
    # shouldn't take the whole page down or make it feel frozen. One quick
    # retry covers the common transient case; if it still fails, this one
    # order comes back "Unknown" instead.
    #
    # get_order_book_for_check() can go through either the requests-based
    # live/off-hub path or the aiohttp-based shared hub-cache rebuild, so
    # this catches broadly rather than just requests' exception hierarchy
    # -- a bare network hiccup on either path should degrade to "Unknown"
    # the same way, not surface as a 500.
    book = None
    if not ask_esi:
        book = _shared_hub_book(region_id, type_id)
        if book is None:
            book = market_browser.last_known_order_book(
                region_id, type_id, KNOWN_PRICES_MAX_AGE_SECONDS)
    for attempt in range(2 if ask_esi else 0):
        try:
            book = get_order_book_for_check(region_id, type_id)
            break
        except (market_browser.RateLimited, requests.exceptions.HTTPError):
            break       # asking again half a second later won't change it
        except Exception:
            if attempt == 0:
                time.sleep(0.5)

    security_status, security_label = market_universe.get_location_security(location_id)

    if book is None:
        return {
            "order_id": order_id,
            "issued": issued,
            "duration": duration,
            "type_id": type_id,
            "name": name,
            "is_buy_order": is_buy_order,
            "my_price": my_price,
            "volume_remain": volume_remain,
            "best_price": None,
            "has_competition": False,
            "is_best": True,
            "status_unknown": True,
            "hub_comparisons": [],
            "location_id": location_id,
            # The region, not just the station. Daily trade volume is a
            # REGIONAL figure in ESI, so without this the standing-order
            # column has nothing to divide by and reports "no market
            # history" on items that have plenty.
            "region_id": region_id,
            "station_name": market_universe.get_station_name(location_id),
            "security_status": security_status,
            "security_label": security_label,
        }

    best_price = _best_competing_price(book, location_id, order_id, is_buy_order, own_order_ids)
    has_competition = best_price is not None
    if not has_competition:
        # Nobody else is here. Still "best" in the sense that nothing beats
        # you -- the Overview's counts have always read it that way -- but
        # has_competition says the number beside it came from nowhere, so
        # the page can stop printing your own price back at you.
        is_best = True
    elif is_buy_order:
        is_best = my_price >= best_price
    else:
        is_best = my_price <= best_price

    return {
        "order_id": order_id,
        # Straight from ESI, both of them: `issued` is when the order was
        # stamped and `duration` is how many days it runs. Expiry is
        # derived from the pair rather than stored -- see
        # _attach_order_age.
        "issued": issued,
        "duration": duration,
        "type_id": type_id,
        "name": name,
        "is_buy_order": is_buy_order,
        "my_price": my_price,
        # Needed to value the order (price x volume) for the relist-fee
        # formula, which works on total order value, not unit price.
        "volume_remain": volume_remain,
        # The real competing price, or None. NOT your own price as a
        # stand-in: that is the substitution that hid this bug for months.
        "best_price": best_price,
        "has_competition": has_competition,
        "hub_comparisons": _compare_against_hubs(
            type_id, order_id, is_buy_order, my_price, location_id, compare_hubs,
            own_order_ids),
        "is_best": is_best,
        "status_unknown": False,
        "location_id": location_id,
        # See the note on the unknown-book path above: regional, because
        # that is the grain market history comes in.
        "region_id": region_id,
        "station_name": market_universe.get_station_name(location_id),
        "security_status": security_status,
        "security_label": security_label,
    }


def get_order_statuses(max_workers=10, compare_hubs=(), ask_esi=True):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT co.order_id, co.type_id, i.name, co.is_buy_order, co.price,
               co.location_id, co.region_id, co.volume_remain,
               co.issued, co.duration
        FROM character_orders co
        JOIN items i ON co.type_id = i.type_id
        -- Explicit, because "no ORDER BY" is not an order. SQLite happens
        -- to return rowid order today and is free not to tomorrow; with
        -- the thread pool now preserving this sequence, it is what the
        -- page's row order ultimately rests on.
        ORDER BY co.order_id
    """)
    my_orders = cur.fetchall()
    conn.close()

    if not my_orders:
        return []

    location_ids = {row[5] for row in my_orders if row[5]}
    if location_ids:
        market_universe.ensure_station_names_cached(location_ids)
        market_universe.ensure_location_security_cached(location_ids)

    # No cache-warming step here on purpose -- get_order_book_for_check()
    # only ever peeks at the shared hub cache (see its module comment) and
    # never triggers a build, so there's nothing to warm and no
    # thundering-herd risk from the ThreadPoolExecutor workers below all
    # hitting it at once. Each worker either gets a free, already-warm
    # cache hit or falls back independently to its own short-cached live
    # fetch.
    # One ESI call per order, run concurrently instead of one-at-a-time --
    # with a per-call timeout + retry already bounding the worst case for
    # any single order, doing these serially just multiplies that worst
    # case by however many orders you have open. This is the same
    # ThreadPoolExecutor pattern already used for station-name/volume
    # cache warming elsewhere in the app.
    # COLLECTED IN SUBMISSION ORDER, not completion order. as_completed
    # returns whichever lookup finished first, so the rows arrived in a
    # different sequence on every refresh -- and the only sort applied
    # afterwards is by under_breakeven, which is stable and therefore
    # preserves whatever random order it was handed. The page reshuffled
    # under you on every reload.
    #
    # test_breakeven_visibility already asserts that sort is stable, for
    # exactly this reason ("reshuffling orders that are fine makes the
    # page move under him every reload") -- but it asserts it against a
    # FIXED list, so it could never see that the list itself arrived
    # shuffled. Found 2026-12-17 by a browser test that clicked the
    # second row and got the first.
    #
    # .result() in order costs nothing extra: every lookup has to finish
    # before this function returns either way.
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        own_order_ids = {row[0] for row in my_orders}
        futures = [pool.submit(_fetch_one_order_status, row, compare_hubs, own_order_ids, ask_esi)
                   for row in my_orders]
        statuses = [future.result() for future in futures]

    _attach_order_age(statuses)
    _attach_breakeven(statuses)
    try:
        _attach_standing_order_economics(statuses)
    except Exception:
        # Same policy as breakeven and the reprice preview: a figure that
        # can't be built is a missing hint, not a reason to take My
        # Orders down.
        for status in statuses:
            status.setdefault("standing", None)
    try:
        _attach_reprice_cost(statuses)
    except Exception:
        # Same policy as breakeven above: a preview that can't be built
        # is a missing hint, not a reason to take My Orders down.
        for status in statuses:
            status.setdefault("reprice_to", None)
            status.setdefault("reprice_fee", None)
            status.setdefault("reprice_breakeven", None)
            status.setdefault("reprice_clears_floor", None)
    # Underwater sell orders float to the top. The whole complaint was
    # having to go through everything to find the ones that matter; a
    # flag you still have to hunt for only half-solves that. Stable, so
    # everything else keeps the order it already had, and buy orders are
    # untouched (they have no floor and all sort equal).
    statuses.sort(key=lambda s: not s.get("under_breakeven"))
    if ask_esi:
        _remember_undercut_count(statuses)
    return statuses


_LAST_UNDERCUT = {"count": 0, "at": None}


def _remember_undercut_count(statuses):
    checked = [s for s in statuses if not s.get("status_unknown")]
    if statuses and not checked:
        return      # every check failed: that is not news about any order
    _LAST_UNDERCUT.update({"count": sum(1 for s in checked if not s["is_best"]),
                           "at": time.time()})


def last_undercut_count():
    """
    {"count", "ago"} from the last time the orders were checked, or None
    if they have not been. For the side menu, which is drawn on every
    page and so must not cost an ESI call per order to draw.
    """
    if _LAST_UNDERCUT["at"] is None:
        return None
    minutes = int((time.time() - _LAST_UNDERCUT["at"]) / 60)
    ago = "just now" if minutes < 1 else f"{minutes} min ago"
    return {"count": _LAST_UNDERCUT["count"], "ago": ago}


def short_station_name(name):
    """
    "Dodixie IX - Moon 20 - Federation Navy Assembly Plant" -> "Dodixie".

    The system is what tells two orders apart at a glance; the rest is
    three lines of a narrow column. Drops the planet numeral and any
    "(Alias)" from the part before the first " - ". Player structures are
    named "System - Whatever", so they come out right as well.
    """
    if not name:
        return name
    system = re.sub(r"\s*\([^)]*\)", "", name.split(" - ")[0]).strip()
    return re.sub(r"\s+[IVXL]+$", "", system) or name


# An order within this many days of expiring is worth pointing at. The maintainer,
# 2026-10-30: "Flag anything expiring within a couple of days."
EXPIRING_SOON_DAYS = 2


def _parse_iso(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _earliest_known_issued():
    """
    {order_id: the earliest `issued` this app has ever seen for it}.

    Needed because ESI RESETS `issued` when you modify an order --
    measured, not assumed: of 998 logged reprices on the maintainer's own data,
    998 also moved `issued` (diagnose_blueprint.py --orders, 2026-10-30).

    So `issued` means "last modified", and order_change_log is the only
    record of what it used to be: old_issued on the earliest logged
    change is the oldest value ever held.

    Always a LOWER BOUND. The order may have existed, and been repriced,
    before this app was watching -- so "on the market at least N days"
    is the strongest honest claim, and the page says "at least" rather
    than printing a number that looks exact.
    """
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT order_id, MIN(old_issued) FROM order_change_log "
            "WHERE old_issued IS NOT NULL GROUP BY order_id").fetchall()
    finally:
        conn.close()
    return {order_id: earliest for order_id, earliest in rows if earliest}


def _attach_order_age(statuses):
    """
    How long each order has been on the market, when it was last
    touched, and how long it has left.

    THREE DIFFERENT DATES, AND THE FIRST VERSION CONFLATED TWO OF THEM.

    `issued` is NOT when the order was created: ESI resets it on every
    modification. Shipped as "age" on 2026-10-30, it quietly reported
    "time since you last repriced" -- which on an actively managed order
    is days where the real answer is weeks. The maintainer's own log settled it
    within the hour: 998 of 998 reprices moved `issued`.

      on_market_days     how long it has actually been up, from the
                         earliest `issued` ever recorded. A lower bound
                         -- see _earliest_known_issued.
      repriced_days_ago  time since the last modification. Exact, and
                         useful in its own right: it is how long the
                         current price has stood.
      days_left          until it lapses.

    expires_at is DERIVED (issued + duration), never stored, so it
    cannot drift from its inputs -- and because `issued` resets, an
    order's life really does restart when you reprice it. That makes the
    derivation correct rather than merely convenient.

    Expiry is None when duration is missing: an order synced before that
    column existed has no knowable end, and guessing the usual 90 days
    would put a confident wrong date on exactly the oldest orders.
    """
    now = datetime.now(timezone.utc)
    earliest_by_order = _earliest_known_issued()

    for status in statuses:
        issued, duration = status.get("issued"), status.get("duration")
        status["on_market_days"] = None
        status["repriced_days_ago"] = None
        status["expires_at"] = None
        status["days_left"] = None
        status["expiring_soon"] = False
        status["on_market_is_lower_bound"] = True

        issued_at = _parse_iso(issued) if issued else None
        if issued_at is None:
            continue
        status["repriced_days_ago"] = (now - issued_at).total_seconds() / 86400.0

        first_seen = issued_at
        earliest_at = _parse_iso(earliest_by_order.get(status.get("order_id")) or "")
        if earliest_at and earliest_at < first_seen:
            first_seen = earliest_at
        status["on_market_days"] = (now - first_seen).total_seconds() / 86400.0

        if duration is None:
            continue
        expires_at = issued_at + timedelta(days=int(duration))
        status["expires_at"] = expires_at.isoformat()
        status["days_left"] = (expires_at - now).total_seconds() / 86400.0
        status["expiring_soon"] = status["days_left"] <= EXPIRING_SOON_DAYS


def _attach_standing_order_economics(statuses):
    """
    Attach the slow-order view: fill time, margin, return per day.

    The maintainer, 2026-10-30: "what matters is return per day on tied-up capital
    rather than profit per trade." Everything else on this page answers
    a question about one trade; this is the only column that knows how
    long the ISK has been standing still.

    Reads only what is already cached -- cost basis from the same
    reconciled holdings the breakeven column uses, daily volume from
    whatever market history is on disk. No ESI call on a page render;
    the history is kept current by the orders sync instead (see
    standing_orders.sync_order_market_history).
    """
    import report
    import standing_orders

    cost_basis_by_type = report.get_cost_basis_by_type()
    for status in statuses:
        status["standing"] = standing_orders.order_economics(
            status, cost_basis_by_type=cost_basis_by_type)


def _attach_breakeven(statuses):
    """
    Adds `breakeven`, `under_breakeven` and `breakeven_gap` to every SELL
    order (the maintainer, 2026-10-21: "Is there a way to make the breakeven point
    more visible for items I produce. It is currently a pain having to go
    through everything produced or bought").

    This page is where prices actually get set, so it is where the floor
    belongs: the alternative was reading it off the Holdings table on
    another page, item by item, which is the hunting he described.

    Computed once for every type in one pass rather than per order --
    get_holdings_with_cost_basis does real work, and someone with forty
    orders would otherwise pay for it forty times.

    Buy orders get None: breakeven is a floor for SELLING, and showing a
    number against a bid would invite reading it as a ceiling.
    """
    import report

    try:
        # listed_only: this stock is already on the market, so its broker
        # fee is spent rather than still ahead of it -- what it HAS been
        # charged (posting, plus every reprice since) is in the number
        # instead. See report.get_breakeven_by_type.
        breakeven_by_type = report.get_breakeven_by_type(listed_only=True)
    except Exception:
        # A missing breakeven is a missing column, not a reason to fail
        # the whole orders page.
        breakeven_by_type = {}

    for status in statuses:
        status["breakeven"] = None
        status["under_breakeven"] = False
        status["breakeven_gap"] = None
        if status.get("is_buy_order"):
            continue
        breakeven = breakeven_by_type.get(status.get("type_id"))
        if breakeven is None:
            continue
        status["breakeven"] = breakeven
        price = status.get("my_price")
        if price is not None and price < breakeven:
            status["under_breakeven"] = True
            status["breakeven_gap"] = breakeven - price


def _attach_reprice_cost(statuses):
    """
    What it would cost to undercut, before you do it (the maintainer, 2026-10-21:
    repricing is "something that is done quite frequently").

    For each sell order that is NOT currently best, prices the move to
    just under the best competing price through EVE's own relist
    formula (see arbitrage_calculator.relist_fee) at that order's own
    venue rate, and says what the floor becomes once that fee is paid --
    because the fee is charged immediately and lands on the same stock,
    so undercutting raises the floor it has to clear.

    Adds reprice_to, reprice_fee, reprice_breakeven and
    reprice_clears_floor; all None on an order that is already best, on
    a buy order, or when the numbers needed aren't there. Wrapped by the
    caller the same way breakeven is: a preview that can't be computed
    is a missing hint, not a broken page.
    """
    import arbitrage_calculator

    discount, _source = arbitrage_calculator.get_relist_discount()

    for status in statuses:
        status["reprice_to"] = None
        status["reprice_fee"] = None
        status["reprice_breakeven"] = None
        status["reprice_clears_floor"] = None

        if status.get("is_buy_order") or status.get("is_best"):
            continue
        best = status.get("best_price")
        my_price = status.get("my_price")
        qty = status.get("volume_remain")
        if not best or not my_price or not qty:
            continue

        # The next price down that EVE will accept (see price_tick).
        new_price = price_tick.next_below(best)
        if new_price <= 0 or new_price >= my_price:
            # Already at or under the best price -- nothing to preview.
            continue

        venue = arbitrage_calculator.get_broker_fee_rate_for(status.get("location_id"))
        fee = arbitrage_calculator.relist_fee(
            my_price * qty, new_price * qty, venue["rate"], discount)
        if fee is None:
            continue

        status["reprice_to"] = new_price
        status["reprice_fee"] = fee
        breakeven = status.get("breakeven")
        if breakeven is not None:
            # The fee is spread over the stock it was charged against,
            # which is this order's remaining units.
            status["reprice_breakeven"] = breakeven + (fee / qty)
            status["reprice_clears_floor"] = new_price >= status["reprice_breakeven"]

if __name__ == "__main__":
    run_undercut_check()