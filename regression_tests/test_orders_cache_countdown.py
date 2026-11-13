"""
The orders cache line is a live countdown, and an honest one.

The maintainer, 2026-10-30: "Can you [make] this an actual countdown timer?"

Driven in a real browser, because the only thing worth asserting here is
that the number MOVES -- and that is a fact about JavaScript running,
which no amount of checking the rendered HTML can establish. The page's
own markup looks identical whether the timer ticks or is dead on arrival.

WHY IT COUNTS AGAINST AN ABSOLUTE EXPIRY

The obvious implementation decrements a number once a second. It drifts:
browsers throttle timers in background tabs, and after the machine sleeps
the count is simply wrong -- it would cheerfully show "4:18 remaining" on
a cache that expired an hour ago. On a page whose entire subject is how
stale the data is, a clock that lies about staleness is worse than no
clock. So the server sends the absolute expiry and the page subtracts
Date.now(), which cannot drift.

Case 3 holds that by moving the CLOCK rather than waiting: an expiry in
the past has to render as expired immediately, however recently the page
was built.
"""
import tempfile
import time
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import test_support
test_support.install_stubs()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

conn = db.get_connection()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (1001, 'Pilot Alpha', 1, 1, ?)", (time.time(),))
conn.commit()
conn.close()

import undercut_check
import station_trading as st
st.peek_full_hub_caches = lambda: None
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0,
                                   "ttl_seconds": 300}

import app as flaskapp                  # before app_routes: they import `app`
import app_routes.settings_and_orders   # noqa: F401
import app_routes.character_data as cd
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
cd.get_or_refresh_character_data = lambda *a, **k: None
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()

OUT = tempfile.mkdtemp()


def render_with_expiry(minutes_from_now):
    """Put a cache window on record and save the rendered page to disk."""
    modified = datetime.now(timezone.utc) - timedelta(minutes=20 - minutes_from_now)
    expires = modified + timedelta(minutes=20)
    db.set_setting(undercut_check.ORDERS_ESI_EXPIRES_KEY,
                   format_datetime(expires, usegmt=True))
    db.set_setting(undercut_check.ORDERS_ESI_LAST_MODIFIED_KEY,
                   format_datetime(modified, usegmt=True))
    db.set_setting(undercut_check.ORDERS_ESI_FETCHED_AT_KEY, str(time.time()))
    html = client.get("/orders").get_data(as_text=True)
    path = f"{OUT}/orders_{minutes_from_now}.html"
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(html)
    return path


from playwright.sync_api import sync_playwright

print("=" * 72)
print("1. The number actually moves")
print("=" * 72)

page_path = render_with_expiry(6)
with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page()
    page.goto("file://" + page_path)
    first = page.inner_text("#orders-cache-note")
    page.wait_for_timeout(2200)
    second = page.inner_text("#orders-cache-note")

    assert "good for another" in first, first
    assert first != second, (
        "the text is identical two seconds apart -- the countdown isn't running. "
        "This is the whole point of the change, and the markup looks the same "
        "either way, which is why it has to be driven in a browser", first)
    print(f"   t+0.0s: {first}")
    print(f"   t+2.2s: {second}")

    print("=" * 72)
    print("2. ...downwards, in m:ss, from the window it was given")
    print("=" * 72)

    import re
    def seconds_of(text):
        found = re.search(r"(\d+):(\d\d)", text)
        assert found, text
        return int(found.group(1)) * 60 + int(found.group(2))

    assert seconds_of(second) < seconds_of(first), (first, second)
    assert 1 <= seconds_of(first) - seconds_of(second) <= 4, (
        "roughly one second per second", first, second)
    assert "20 minutes" in first, (
        "and it still says CCP's window, which is the number that explains why "
        "a five-minute poll can't help", first)
    assert 5 * 60 < seconds_of(first) <= 6 * 60, (
        "starting from the time actually left on the cache", first)
    print(f"   {seconds_of(first)}s -> {seconds_of(second)}s")

    print("=" * 72)
    print("3. An expired copy says so, and doesn't claim a refresh happened")
    print("=" * 72)

    page.goto("file://" + render_with_expiry(-5))
    expired = page.inner_text("#orders-cache-note")
    assert "expired" in expired, expired
    assert "good for another" not in expired, expired
    assert "next sync will pull new data" in expired, (
        "expired means the NEXT sync brings something new -- saying anything "
        "stronger would imply the page is already showing fresher data than it "
        "is", expired)
    print(f"   {expired}")

    print("=" * 72)
    print("4. A clock jump can't make it lie")
    print("=" * 72)

    # The drift case, forced: load a page with ten minutes left, then move
    # the browser's clock an hour forward -- as a sleeping laptop does.
    # A counter that decrements once a second would still be showing
    # minutes remaining on a cache that died an hour ago.
    page.goto("file://" + render_with_expiry(10))
    assert "good for another" in page.inner_text("#orders-cache-note")
    page.evaluate("() => { const real = Date.now;"
                  " Date.now = () => real() + 3600 * 1000; }")
    page.wait_for_timeout(1300)
    after_jump = page.inner_text("#orders-cache-note")
    assert "expired" in after_jump, (
        "an hour after the cache died, the page must say so. A decrementing "
        "counter would still be counting down -- which is the exact failure "
        "this page cannot afford, since staleness IS its subject", after_jump)
    print(f"   clock +1h -> {after_jump}")
    browser.close()

print()
print("ALL CASES PASSED")
