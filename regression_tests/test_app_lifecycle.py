"""
Closing the last tab closes the app -- 2026-12-22.

The maintainer: "Why doesn't the trader close down when I close the window?"

Two ways to get this wrong, and the second is worse: staying up after the
last tab has closed, and quitting while a tab is still open. So most of
what is here is about NOT quitting.

Section 3 uses a real browser, because the whole thing rests on which
events a browser fires on closing, reloading and going back.
"""
import tempfile
import threading
import time

import test_support
test_support.install_stubs()
test_support.block_location_lookups()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import app as flaskapp
import app_lifecycle as life
import app_routes.character_data as cd
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
cd.get_or_refresh_character_data = lambda *a, **k: None

flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()


def reset():
    life._STATE.clear()
    life._STATE.update(life._fresh_state())


LATER = time.time() + 10_000

print("=" * 72)
print("1. When it closes, and when it does not")
print("=" * 72)
reset()
assert life.should_exit(LATER) is None, "no tab has ever closed: maybe none could open"
life.note_tab("a", "open", 1)
life.note_tab("b", "open", 1)
life.note_tab("a", "closed", 2)
assert life.should_exit(LATER) is None, "one of two tabs is still open"
life.note_tab("b", "closed", 2)
assert life.should_exit(LATER), "both are closed"
print("   stays for the last tab, closes after it")

life._STATE["last_activity"] = LATER - life.GRACE_SECONDS + 1
assert life.should_exit(LATER) is None, "a page change must have time to arrive"
life._STATE["last_activity"] = 0.0
life._STATE["in_flight"] = 1
assert life.should_exit(LATER) is None, "a slow page is still being loaded"
print("   waits for a page that is changing or still loading")

reset()
life.note_tab("a", "closed", 2)
life.note_tab("a", "open", 1)
assert life.should_exit(LATER), "a late 'open' must not reopen a closed page"
reset()
life.note_tab("old", "open", 1)
life.note_tab("new", "open", 1, replaces="old")
life.note_tab("new", "closed", 2)
assert life.should_exit(LATER), "a tab the browser discarded and reloaded is one tab"
print("   messages out of order, and discarded tabs, are handled")

print("=" * 72)
print("1b. The browser goes without a word")
print("=" * 72)
reset()
life.note_tab("a", "open", 1)
life.stream_started()
assert life.should_exit(LATER) is None
life.stream_ended()
assert life.should_exit() is None, "another tab must have time to take over"
assert life.should_exit(LATER) == "the browser was closed"
life.stream_started()
assert life.should_exit(LATER) is None, "it came back"
life.stream_ended()
print("   closes when the connection drops and nobody takes it up")

life.note_tab("a", "asleep", 2)
assert life.should_exit(LATER) is None, "a sleeping tab is still in the browser"
life.note_tab("a", "visible", 3)
assert life.should_exit(LATER)
life.note_tab("a", "hidden", 4)
assert life.should_exit(LATER), "only just out of sight: not unloaded, closed"
life._STATE["tabs"]["a"]["hidden_since"] -= life.MAYBE_UNLOADED_AFTER_SECONDS + 1
assert life.should_exit(LATER) is None, "may have been unloaded to save memory"
print("   but not over a tab that is asleep or long out of sight")

reset()
life.note_tab("a", "closed", 1)
life.note_tab("a", "hidden", 2)
assert life.should_exit(LATER), "going out of sight while closing is not reopening"

reset()
life.note_tab("before", "open", 1)
life.stream_started()
life.stream_ended()
life._STATE["stream_lost_at"] -= 6
life._STATE["tabs"]["before"]["opened_at"] -= 60
life.note_tab("after", "open", 1)
life.stream_started()
life.note_tab("after", "closed", 2)
assert life.should_exit(LATER) == "its last tab was closed", (
    "a page from before the browser restarted is holding the app open")
print("   and pages from a browser that restarted are forgotten")

print("=" * 72)
print("2. The routes")
print("=" * 72)
reset()
assert life.TAB_PATH in client.get("/settings").get_data(as_text=True)
missing = client.get("/no-such-page")
assert missing.status_code == 404 and life.TAB_PATH in missing.get_data(as_text=True), (
    "a tab showing an error page is an open tab")
assert life.TAB_PATH not in client.get(flaskapp.INSTANCE_PING_PATH).get_data(as_text=True)
assert life._STATE["in_flight"] == 0, "every request that starts has to finish"
print("   every page reports itself, error pages included; data does not")

for path, form in ((life.QUIT_PATH, {}),
                   (life.TAB_PATH, {"tab": "x", "state": "closed", "sequence": "1"})):
    got = client.post(path, data=form, headers={"Origin": "https://example.com"})
    assert got.status_code == 403, (path, got.status_code)
assert life.should_exit(LATER) is None
assert client.get(life.QUIT_PATH).status_code == 405, "a link must not be able to quit"
assert client.post(life.TAB_PATH, data={"tab": "x"}).status_code == 400
print("   another website cannot shut it down")

assert 'action="/quit"' in client.get("/settings").get_data(as_text=True)
done = client.post(life.QUIT_PATH)
assert done.status_code == 200 and life.TAB_PATH not in done.get_data(as_text=True)
assert life.should_exit() == "Quit was clicked"
print("   Quit works at once, with tabs open or not")


def watch(lock, seconds):
    """Run the real watcher; return the exit codes it asked for."""
    exits = []
    threading.Thread(target=life.watch_for_close, args=(lock, exits.append),
                     daemon=True).start()
    deadline = time.time() + seconds
    while time.time() < deadline and not exits:
        time.sleep(0.05)
    return exits


lock = threading.Lock()
lock.acquire()
exits = watch(lock, 2.5)
assert not exits, "must not cut off a data refresh: it saves rotated logins"
lock.release()
deadline = time.time() + 5
while time.time() < deadline and not exits:
    time.sleep(0.05)
assert exits == [0], exits
print("   and waits for a data refresh to finish first")

print("=" * 72)
print("3. In a real browser")
print("=" * 72)
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    sync_playwright = None

if sync_playwright is None:
    print("   SKIPPED: Playwright is not installed here")
else:
    from werkzeug.serving import make_server
    reset()
    server = make_server("127.0.0.1", 0, flaskapp.app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"

    def open_count(expected):
        """Wait for the count of open pages to settle on `expected`."""
        deadline = time.time() + 5
        while time.time() < deadline:
            count = len(life._open_tabs())
            if count == expected:
                time.sleep(0.3)
                if expected == len(life._open_tabs()):
                    return True
            time.sleep(0.05)
        return False

    with sync_playwright() as p:
        browser = p.chromium.launch()
        context = browser.new_context()
        first = context.new_page()
        first.goto(base + "/settings")
        assert open_count(1), life._STATE["tabs"]
        first.reload()
        assert open_count(1), ("a refresh is one tab", life._STATE["tabs"])
        first.goto(base + "/characters")
        assert open_count(1), ("changing page is one tab", life._STATE["tabs"])
        first.go_back()
        assert open_count(1), ("so is going back", life._STATE["tabs"])
        second = context.new_page()
        second.goto(base + "/settings")
        assert open_count(2), life._STATE["tabs"]
        print("   refresh, page change and Back all still count as one tab")
        first.close(run_before_unload=False)
        assert open_count(1), life._STATE["tabs"]
        assert life.should_exit(LATER) is None
        last_words = []
        second.on("request", lambda q: life.TAB_PATH in q.url
                  and last_words.append(q.post_data or ""))
        second.evaluate("window.dispatchEvent(new Event('pagehide'));"
                        "document.dispatchEvent(new Event('visibilitychange'))")
        time.sleep(0.5)
        assert last_words and "state=closed" in last_words[-1], (
            "anything said after 'closed' can overtake it and cancel it", last_words)
        second.close()
        assert open_count(0), ("closing the tab was not reported", life._STATE["tabs"])
        assert life.should_exit(LATER) == "its last tab was closed"
        print("   closing the first of two keeps it up; closing the last does not")

        page = context.new_page()
        page.goto(base + "/settings")
        page.click(".nav-quit button")
        page.wait_for_selector("text=EVE Trader has closed")
        assert life.should_exit() == "Quit was clicked"
        print("   the Quit button quits and says so")

        # More tabs than a browser allows connections to one address. If
        # each held its own, the last of these would never load.
        page.close()
        deadline = time.time() + 10
        while time.time() < deadline and life._STATE["streams"]:
            time.sleep(0.1)          # let earlier connections be noticed gone
        reset()
        pages = []
        for _ in range(8):
            pages.append(context.new_page())
            pages[-1].goto(base + "/settings", timeout=10_000)
        assert open_count(8), life._STATE["tabs"]
        assert life._STATE["streams"] == 1, life._STATE["streams"]
        pages[0].close()
        time.sleep(3 * life.STREAM_INTERVAL_SECONDS)
        assert life._STATE["streams"] == 1, "no other tab took over the connection"
        print("   eight tabs share one connection, and hand it on")

        # The way it is usually closed, and the way that sends no message.
        browser.close()
        deadline = time.time() + 10
        while time.time() < deadline and life._STATE["streams"]:
            time.sleep(0.1)
        assert life._STATE["streams"] == 0, "the closed browser was not noticed"
        assert life.should_exit(LATER) == "the browser was closed", life._STATE
        print("   closing the whole browser is noticed too")
    server.shutdown()

print()
print("ALL CASES PASSED")
