"""
app_lifecycle.py -- one copy at a time, and closing it when its window is
closed (2026-12-22).

MOST OF THIS IS FOR WHEN IT RUNS IN THE BROWSER. In a window of its own
(app_window.py) the program is told when that closes, and the page script
below is not sent.

The maintainer: "Why doesn't the trader close down when I close the window?"
Because the window is a browser tab, and a server is not told when a tab
goes away. There used to be a console whose close button ended the
program; hiding it (2026-12-12) left no way to quit short of Task Manager.

HOW IT KNOWS. Every HTML page the app serves carries a short script with
two signals, because neither is enough alone:

  1. MESSAGES. A page says "open" when it loads and "closed" from the
     browser's pagehide event. Exact, and tells tabs apart -- but when
     the whole browser is shut down at once it exits without sending
     them. Measured: 0 of 6, against 6 of 6 for closing one tab.
  2. A CONNECTION held open by one page. When the browser goes, for any
     reason, the connection drops. It cannot tell a closed browser from a
     tab the browser unloaded to save memory, which looks the same from
     here; so a tab that was asleep, or out of sight for over an hour,
     gets the benefit of the doubt and the app stays up.

Either signal, then GRACE_SECONDS with nothing requested, and it exits.

ONE connection, not one per tab: a browser allows six to an address, so
six tabs each holding one would stop the app loading anything. A Web Lock
decides which page holds it, and passes to another when that one closes.

WHY NOT A HEARTBEAT, the usual answer. Browsers slow and freeze background
tabs, so silence does not mean closed, and an app that quits while its tab
is still sitting there is worse than one that stays up. Where it is
unclear this errs towards staying open, and the Quit button covers that.

The script is added to the response rather than to base.html so that
pages without that layout, and Flask's own error pages, are counted too.
A tab showing an error is still an open tab.
"""

import ctypes
import logging
import os
import sys
import threading
import time
from urllib.parse import urlsplit

from flask import Response, abort, request

import app_window

# Long enough to cover a page change, where the old page closes before
# the new one has rendered. A request in progress holds the app open for
# as long as it takes, so this only has to cover the gaps.
GRACE_SECONDS = 10

# How long to let a data refresh finish before exiting anyway. It writes
# the database and rotated login tokens; a token lost between ESI issuing
# it and the file being written means logging that character in again.
REFRESH_WAIT_SECONDS = 120

# Out of sight for this long, a tab may have been unloaded by the browser
# to save memory. Chrome's most eager setting waits two hours.
MAYBE_UNLOADED_AFTER_SECONDS = 3600

# How often the held connection sends a byte. A dropped connection is only
# noticed by writing to it.
STREAM_INTERVAL_SECONDS = 2

OWN_HOSTS = {"127.0.0.1", "localhost", "::1"}
TAB_PATH = "/__eve_trader_tab"
STREAM_PATH = "/__eve_trader_tab/stream"
QUIT_PATH = "/quit"
TAB_STATES = ("open", "closed", "visible", "hidden", "asleep")

# installer.iss names this too (AppMutex), which is how the installer knows
# to ask for the app to be closed first.
MUTEX_NAME = "EveTraderIsRunning"
OTHER_COPY_WAIT_SECONDS = 90
_MUTEX = None               # held until the process ends

_LOCK = threading.Lock()


def wait_for_turn(find_other):
    """
    None once this is the only copy running; otherwise what find_other()
    said about the one that is.

    find_other asks the port, and a copy that is still starting has no port
    yet. Two quick double-clicks on the icon used to be two copies, on 5000
    and 5001, for that reason: see find_running_instance in app.py for what
    that costs. Windows can answer at once, with a name only one process
    can hold.
    """
    global _MUTEX
    if sys.platform != "win32":
        return find_other()
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    _MUTEX = kernel32.CreateMutexW(None, True, MUTEX_NAME)
    already_there = ctypes.get_last_error() == 183      # ERROR_ALREADY_EXISTS
    if not _MUTEX or not already_there:
        # Still asked: a version from before this has no mutex.
        return find_other()
    deadline = time.monotonic() + OTHER_COPY_WAIT_SECONDS
    while time.monotonic() < deadline:
        # 0 and 0x80 both mean the other one has gone, tidily or not.
        if kernel32.WaitForSingleObject(_MUTEX, 250) in (0, 0x80):
            return find_other()
        other = find_other()
        if other:
            return other
    # Not a reason to start a second one beside it.
    said = ("EVE Trader is already running, but it isn't answering.\n\n"
            "End it in Task Manager (its name there is EveTrader), then start it again.")
    print(said, flush=True)
    ctypes.windll.user32.MessageBoxW(None, said, "EVE Trader", 0x30)
    sys.exit(1)


def _fresh_state():
    return {
        # page id -> {"sequence", "open", "opened_at", "hidden_since", "asleep"}
        "tabs": {},
        "streams": 0,            # held connections, normally 1
        "stream_lost_at": None,  # when that last fell to 0
        "in_flight": 0,          # requests being answered right now
        "last_activity": 0.0,    # when anything was last requested or answered
        "a_tab_has_closed": False,
        "quit_requested": False,
    }


_STATE = _fresh_state()

# wasDiscarded: a tab the browser unloaded comes back as a new page and
# never sent "closed" for the old one, so the new page names the old id
# for removal. The sequence number is there because two messages sent
# close together can arrive in either order.
_TAB_SCRIPT = """<script>
(function () {
    var id = Date.now().toString(36) + Math.random().toString(36).slice(2);
    var key = 'eveTraderTab', sequence = 0, closed = false;
    function tell(state, replaces) {
        sequence += 1;
        navigator.sendBeacon('TAB_PATH', new URLSearchParams(
            {tab: id, state: state, sequence: sequence, replaces: replaces || ''}));
    }
    // Closing also makes a page 'hidden'. Said after 'closed' that could
    // arrive first and be taken as the newer word, so it is not said.
    function sight() { if (!closed) { tell(document.hidden ? 'hidden' : 'visible'); } }
    function opened() {
        closed = false;
        var old = '';
        try {
            if (document.wasDiscarded) { old = sessionStorage.getItem(key) || ''; }
            sessionStorage.setItem(key, id);
        } catch (e) { /* storage blocked: the old id just lingers */ }
        tell('open', old);
        if (document.hidden) { sight(); }
    }
    opened();
    window.addEventListener('pageshow', function (e) { if (e.persisted) { opened(); } });
    window.addEventListener('pagehide', function () { closed = true; tell('closed'); });
    document.addEventListener('visibilitychange', sight);
    document.addEventListener('freeze', function () { tell('asleep'); });
    document.addEventListener('resume', sight);

    async function hold() {
        for (;;) {
            try {
                var reader = (await fetch('STREAM_PATH')).body.getReader();
                while (!(await reader.read()).done) { /* nothing to do with it */ }
            } catch (e) { /* the app has gone, or is restarting */ }
            await new Promise(function (r) { setTimeout(r, 2000); });
        }
    }
    if (navigator.locks) { navigator.locks.request(key, hold); }
})();
</script>""".replace("STREAM_PATH", STREAM_PATH).replace("TAB_PATH", TAB_PATH)

_QUIT_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>EVE Trader has closed</title>
<style>:root { color-scheme: light dark; }
body { font-family: system-ui, sans-serif; text-align: center; margin-top: 20vh; }</style>
</head><body><h1>EVE Trader has closed</h1>
<p>You can close this tab. Start it again from the Start Menu.</p></body></html>"""


def note_tab(tab, state, sequence, replaces=""):
    """Record what one page says about itself."""
    now = time.time()
    with _LOCK:
        if replaces:
            _STATE["tabs"].pop(replaces, None)
        known = _STATE["tabs"].get(tab)
        if known and sequence <= known["sequence"]:
            return
        if state == "open":
            _STATE["tabs"][tab] = {"sequence": sequence, "open": True, "opened_at": now,
                                   "hidden_since": None, "asleep": False}
        elif state == "closed":
            _STATE["tabs"][tab] = {"sequence": sequence, "open": False}
            _STATE["a_tab_has_closed"] = True
        elif known and known["open"]:
            # Only for a page that is open: nothing but "open" may bring
            # a closed one back.
            known["sequence"] = sequence
            known["asleep"] = state == "asleep"
            if state == "visible":
                known["hidden_since"] = None
            elif known["hidden_since"] is None:
                known["hidden_since"] = now


def _open_tabs():
    return [tab for tab in _STATE["tabs"].values() if tab["open"]]


def _a_tab_may_be_unloaded():
    """Could the connection have dropped with a tab still in the browser?"""
    lost_at = _STATE["stream_lost_at"]
    return any(tab["asleep"]
               or (tab["hidden_since"] is not None
                   and lost_at - tab["hidden_since"] >= MAYBE_UNLOADED_AFTER_SECONDS)
               for tab in _open_tabs())


def stream_started():
    with _LOCK:
        # A browser that vanished and came back (an update, a crash) left
        # its old pages marked open. Nothing will ever close those.
        lost_at = _STATE["stream_lost_at"]
        if (_STATE["streams"] == 0 and lost_at is not None
                and time.time() - lost_at > 5 and not _a_tab_may_be_unloaded()):
            _STATE["tabs"] = {key: tab for key, tab in _STATE["tabs"].items()
                              if tab["open"] and tab["opened_at"] > lost_at}
        _STATE["streams"] += 1


def stream_ended():
    with _LOCK:
        _STATE["streams"] -= 1
        if _STATE["streams"] == 0:
            _STATE["stream_lost_at"] = time.time()


def _stream():
    """
    A byte every couple of seconds, for as long as anyone is reading.

    stream_started runs on the first byte rather than when the request
    arrives: a generator that is never started never reaches its finally,
    and a connection counted but not uncounted would hold the app open.
    """
    stream_started()
    try:
        while True:
            yield b"."
            time.sleep(STREAM_INTERVAL_SECONDS)
    finally:
        stream_ended()


def should_exit(now=None):
    """Why the app should close now, or None."""
    now = time.time() if now is None else now
    with _LOCK:
        if _STATE["quit_requested"]:
            return "Quit was clicked"
        if _STATE["in_flight"] or now - _STATE["last_activity"] < GRACE_SECONDS:
            return None
        if _STATE["a_tab_has_closed"] and not _open_tabs():
            return "its last tab was closed"
        lost_at = _STATE["stream_lost_at"]
        if (_STATE["streams"] == 0 and lost_at is not None
                and now - lost_at >= GRACE_SECONDS and not _a_tab_may_be_unloaded()):
            return "the browser was closed"
    return None


def _from_this_app():
    """
    False for a request another website made the browser send. Anything
    open in the browser can post to localhost, and none of it should be
    able to shut this down.
    """
    origin = request.headers.get("Origin")
    return origin is None or urlsplit(origin).netloc == request.host


def install(app):
    """Add the routes, the request counting and the page script."""
    # Several of these per page view would bury the lines worth reading.
    logging.getLogger("werkzeug").addFilter(
        lambda record: TAB_PATH not in record.getMessage()
        and "/refresh/status" not in record.getMessage())

    @app.before_request
    def _request_started():
        with _LOCK:
            _STATE["in_flight"] += 1
            _STATE["last_activity"] = time.time()

    @app.before_request
    def _only_from_this_machine_and_this_app():
        """
        This server has no login: anything that can reach it can read the
        wallet and change settings. It only listens on this machine, but a
        web page open in the browser is on this machine too. Such a page
        can post here (its Origin gives it away), and by pointing a name
        it owns at 127.0.0.1 could read replies as well (the Host does).
        """
        if urlsplit(f"//{request.host}").hostname not in OWN_HOSTS:
            abort(403)
        if request.method not in ("GET", "HEAD", "OPTIONS") and not _from_this_app():
            abort(403)

    @app.teardown_request
    def _request_finished(_exc):
        with _LOCK:
            _STATE["in_flight"] = max(0, _STATE["in_flight"] - 1)
            _STATE["last_activity"] = time.time()

    @app.after_request
    def _add_tab_script(response):
        if (response.mimetype == "text/html" and not response.direct_passthrough
                and request.path != QUIT_PATH and not app_window.is_open()):
            body = response.get_data(as_text=True)
            before, end, after = body.rpartition("</body>")
            response.set_data(before + _TAB_SCRIPT + end + after if end
                              else body + _TAB_SCRIPT)
        return response

    @app.route(TAB_PATH, methods=["POST"])
    def eve_trader_tab():
        tab = request.form.get("tab", "")
        state = request.form.get("state")
        sequence = request.form.get("sequence", type=int)
        if not tab or state not in TAB_STATES or sequence is None:
            abort(400)
        note_tab(tab, state, sequence, request.form.get("replaces", ""))
        return "", 204

    @app.route(STREAM_PATH)
    def eve_trader_tab_stream():
        return Response(_stream(), mimetype="application/octet-stream",
                        headers={"Cache-Control": "no-store"})

    @app.route(QUIT_PATH, methods=["POST"])
    def quit_app():
        with _LOCK:
            _STATE["quit_requested"] = True
        app_window.close()
        return _QUIT_PAGE


def watch_for_close(refresh_lock, exit_process=os._exit):
    """
    Exit the process once it should close. Runs for the life of the app.

    os._exit because app.run() cannot be stopped from another thread, and
    every other thread is a daemon with nothing to hand over. The refresh
    lock is the one thing worth waiting for (see REFRESH_WAIT_SECONDS).
    """
    while True:
        time.sleep(1)
        if not should_exit():
            continue
        got_lock = refresh_lock.acquire(timeout=REFRESH_WAIT_SECONDS)
        # Asked again: he may have reopened it during the wait.
        reason = should_exit()
        if reason:
            print(f"EVE Trader is closing: {reason}.", flush=True)
            sys.stdout.flush()
            exit_process(0)
            return
        if got_lock:
            refresh_lock.release()
