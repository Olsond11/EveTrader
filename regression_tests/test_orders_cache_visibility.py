"""
Why a reprice takes a while to show up in My Orders.

The maintainer, 2026-10-28: "I believe this is going stale. I update orders and it
seems to take quite a while to update. Can you check this logic?"

The app-side chain checks out and is not the problem:

  * character_data_watcher ticks every 300s and calls the same
    TTL-respecting refresh everything else uses;
  * _refresh_trading_data syncs orders FIRST, in its own try/except, so a
    wallet or journal failure can't block them;
  * the My Orders page itself calls get_or_refresh_character_data() on
    view, so opening the page refreshes if the TTL has lapsed;
  * store_character_orders replaces the snapshot wholesale and prunes
    orders that are gone.

WHAT WASN'T VISIBLE. ESI serves /characters/{id}/orders/ from CCP's own
cache. Polling it more often than that cache turns over returns the same
payload however many times you ask -- so a reprice made in game cannot
appear until CCP's copy rolls over, and no amount of app-side polling
changes that. ESI states the timer in every response, in `Expires` and
`Last-Modified`, and fetch_character_orders threw both away.

So the fix here is not to poll harder. It is to record what ESI says and
put it on the page, so "my orders are stale" has a visible cause and a
number attached to it -- CCP's number, read off the response, not anyone's
recollection of what the cache timer is.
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

import undercut_check

CHAR = 1001
conn = db.get_connection()
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
conn.commit()
conn.close()


class FakeResponse:
    def __init__(self, headers, payload):
        self.headers = headers
        self._payload = payload

    def json(self):
        return self._payload

    def raise_for_status(self):
        return None


# ESI's real shape: Last-Modified when its copy was built, Expires when
# it rolls over. The gap between them IS the cache timer.
modified = datetime.now(timezone.utc) - timedelta(minutes=4)
expires = modified + timedelta(minutes=20)
HEADERS = {"Expires": format_datetime(expires, usegmt=True),
           "Last-Modified": format_datetime(modified, usegmt=True)}

# get_headers reads token["access_token"], so the fake token has to be
# the shape the real code expects rather than a bare string.
TOKEN = {"access_token": "test-token"}

captured = {}


def fake_get(url, headers=None, timeout=None):
    captured["url"] = url
    return FakeResponse(HEADERS, [{"order_id": 1, "type_id": 34, "price": 5.0,
                                   "volume_remain": 10, "is_buy_order": False,
                                   "location_id": 60003760, "issued": "2026-10-28T00:00:00Z"}])


undercut_check.requests.get = fake_get

print("=" * 72)
print("1. The fetch records what ESI said about its own cache")
print("=" * 72)

orders = undercut_check.fetch_character_orders(CHAR, TOKEN)
assert orders and captured["url"].endswith(f"/characters/{CHAR}/orders/"), captured
status = undercut_check.get_orders_cache_status()
assert status is not None, "nothing was recorded at all"
assert status["expires"] and status["last_modified"], status
print(f"   Expires: {status['expires']}")
print(f"   Last-Modified: {status['last_modified']}")

print("=" * 72)
print("2. ...which gives CCP's cache timer, not a guess at it")
print("=" * 72)

window = status["cache_window_seconds"]
assert abs(window - 20 * 60) < 2, (
    "the window is Expires minus Last-Modified, read off the response -- this "
    "is the number that decides how fast a reprice can possibly appear, and it "
    "must come from ESI rather than from a constant somebody typed in", window)
remaining = status["seconds_until_expiry"]
assert 15 * 60 < remaining <= 16 * 60, (
    "and how much of it is left, so the page can say when the next refresh will "
    "actually bring anything new", remaining)
print(f"   cache window {window / 60:.0f} min, {remaining / 60:.0f} min still to run")
print("   -> polling every 5 minutes cannot beat a 20-minute cache")

print("=" * 72)
print("3. A header problem never breaks the orders sync")
print("=" * 72)

undercut_check.requests.get = lambda url, headers=None, timeout=None: FakeResponse(
    {}, [{"order_id": 2, "type_id": 34, "price": 6.0, "volume_remain": 1,
          "is_buy_order": False, "location_id": 60003760,
          "issued": "2026-10-28T00:00:00Z"}])
again = undercut_check.fetch_character_orders(CHAR, TOKEN)
assert again and again[0]["order_id"] == 2, (
    "orders have to come back even when ESI sends no cache headers at all -- "
    "this is instrumentation, and instrumentation must never be load-bearing",
    again)
print("   headerless response still returns the orders")

print("=" * 72)
print("4. Never fetched -> None, not a fabricated zero")
print("=" * 72)

fresh = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
fresh.close()
original_path = db.DB_PATH
db.DB_PATH = fresh.name
db.run_schema_migrations()
assert undercut_check.get_orders_cache_status() is None, (
    "with no fetch on record the honest answer is 'nothing known', not a zero "
    "that would render as an expired cache")
db.DB_PATH = original_path
print("   a database that has never synced orders reports nothing known")

print("=" * 72)
print("5. It reaches the My Orders page")
print("=" * 72)

import app as flaskapp                  # before app_routes: they import `app`
import app_routes.settings_and_orders   # noqa: F401
import station_trading as st
st.peek_full_hub_caches = lambda: None
st.get_hub_cache_status = lambda: {"has_data": False, "seconds_remaining": 0,
                                   "ttl_seconds": 300}
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
import app_routes.character_data as cd
cd.get_or_refresh_character_data = lambda *a, **k: None
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()

# Put a known window back on record for the render.
db.set_setting(undercut_check.ORDERS_ESI_EXPIRES_KEY, HEADERS["Expires"])
db.set_setting(undercut_check.ORDERS_ESI_LAST_MODIFIED_KEY, HEADERS["Last-Modified"])
db.set_setting(undercut_check.ORDERS_ESI_FETCHED_AT_KEY, str(time.time()))

flat = " ".join(client.get("/orders").get_data(as_text=True).split())
assert "ESI caches your orders for 20 minutes" in flat, (
    "the explanation has to be ON the page. A five-minute poll against a "
    "twenty-minute cache looks exactly like a broken refresh, and without this "
    "line there is nothing to tell him otherwise",
    flat[flat.find("ESI caches"):][:300] or flat[:300])
print("   the page says: ESI caches your orders for 20 minutes")

print()
print("ALL CASES PASSED")
