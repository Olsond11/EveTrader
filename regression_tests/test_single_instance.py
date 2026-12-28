"""
One app, not six.

The maintainer's machine, 2026-12-18, after four days of ESI rate-limit failures I
had been blaming on the market scanner:

    EveTrader  8124 12/17/2026  6:34:22 AM
    EveTrader 13980 12/17/2026  6:34:22 AM
    EveTrader 17256 12/17/2026 11:45:44 AM
    EveTrader 26056 12/18/2026 12:17:12 AM
    ... twelve processes in all

Twelve processes: six instances (each a PyInstaller onefile bootloader
plus its child), the oldest running since the previous morning.

HOW. `_select_app_port` scans from 5000 upward when the preferred port is
busy, so every launch after the first quietly started a COMPLETE second
application -- its own Flask server, its own character-data watcher, its
own alert watcher, its own update check -- all against one database, one
set of tokens and one log file. Six copies polling ESI from a single IP
with a single application id is what actually drained the rate limits.

It also explains a log that read like one process looping: "Matching
complete" three times in 26 seconds was three different processes, each
with its own in-memory refresh cache, each certain it was the only one.
I diagnosed that as a TTL bug (which was also real, and also fixed) and
would not have found this from the log alone.

So a launch now asks whether an EVE Trader is already listening, and if
one is, opens that window and exits. The port scan survives only for the
genuinely different case: something that is NOT this app holding 5000.
"""
import json
import sys
import threading
import tempfile
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import app as flaskapp
import app_identity

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"   OK  {label}")
    else:
        print(f"   FAIL {label}")
        if detail:
            print(f"        {detail}")
        failures.append(label)


class _Handler(BaseHTTPRequestHandler):
    """Stands in for whatever is holding the port."""

    payload = {"app": app_identity.APP_NAME, "version": "0.1.0", "pid": 4242}
    status = 200

    def do_GET(self):
        body = json.dumps(self.payload).encode("utf-8")
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def serve(payload, status=200):
    """Run a one-off localhost server and return (port, shutdown)."""
    _Handler.payload = payload
    _Handler.status = status
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server.server_address[1], server.shutdown


print("=" * 72)
print("1. An instance of this app on the port is recognised")
print("=" * 72)

port, stop = serve({"app": app_identity.APP_NAME, "version": "0.1.0", "pid": 4242})
try:
    found = flaskapp.find_running_instance("127.0.0.1", port)
finally:
    stop()

check("the running instance is found and identifies itself",
      found is not None and found.get("pid") == 4242,
      f"got {found!r}")
check("...which is what a second launch needs in order to hand over",
      found is not None and found.get("app") == app_identity.APP_NAME,
      f"got {found!r}")

print("=" * 72)
print("2. Something ELSE on the port is not mistaken for us")
print("=" * 72)

# The port scan still has a job: a stray service on 5000 should not stop
# the app from starting at all. Only OUR OWN app triggers the hand-over.
port, stop = serve({"service": "something else entirely"})
try:
    other = flaskapp.find_running_instance("127.0.0.1", port)
finally:
    stop()
check("a different service is not treated as an instance",
      other is None,
      f"got {other!r} -- handing over to a stranger's port would open a "
      "browser at somebody else's software and exit")

port, stop = serve({"app": app_identity.APP_NAME}, status=503)
try:
    unhealthy = flaskapp.find_running_instance("127.0.0.1", port)
finally:
    stop()
check("a non-200 answer is not an instance either",
      unhealthy is None, f"got {unhealthy!r}")

print("=" * 72)
print("3. Nothing listening is not an instance")
print("=" * 72)

# A closed port must come back None quickly, not raise and not hang:
# this runs on the startup path of every launch.
started = time.time()
nothing = flaskapp.find_running_instance("127.0.0.1", 1)
elapsed = time.time() - started
check("a dead port returns None rather than raising",
      nothing is None, f"got {nothing!r}")
check("and does it promptly, since every launch waits on it",
      elapsed < flaskapp.INSTANCE_PING_TIMEOUT_SECONDS + 2,
      f"took {elapsed:.1f}s against a {flaskapp.INSTANCE_PING_TIMEOUT_SECONDS}s timeout")

print("=" * 72)
print("4. The app answers that question about itself")
print("=" * 72)

# The two halves have to agree: a launch asks on INSTANCE_PING_PATH, and
# the running app must answer there, in the shape find_running_instance
# checks. Separate strings in separate places is how this would rot.
flaskapp.app.config["TESTING"] = True
client = flaskapp.app.test_client()
resp = client.get(flaskapp.INSTANCE_PING_PATH)
check("the ping route exists where a launch looks for it",
      resp.status_code == 200,
      f"{flaskapp.INSTANCE_PING_PATH} returned {resp.status_code}")
body = resp.get_json() if resp.status_code == 200 else {}
check("and names this app, so another launch can tell it is a sibling",
      body.get("app") == app_identity.APP_NAME,
      f"got {body!r}")
check("and its pid, so the message can say which process to look at",
      isinstance(body.get("pid"), int), f"got {body!r}")
print(f"      {flaskapp.INSTANCE_PING_PATH} -> {body}")

print("=" * 72)
print("5. The startup path actually consults it")
print("=" * 72)

# THE WIRING. find_running_instance being correct is worth nothing if
# __main__ does not call it before starting watchers -- which is exactly
# the gap revert-testing found in the scan-cost logging a day earlier.
# __main__ cannot be imported, so this reads the source.
import inspect
source = inspect.getsource(flaskapp)
main_block = source.split('if __name__ == "__main__":', 1)[-1]
check("the launch checks for a running instance",
      "wait_for_turn(find_other_copy)" in main_block,
      "nothing in __main__ asks whether the app is already running")
check("before any watcher is started",
      main_block.index("wait_for_turn(find_other_copy)")
      < main_block.index("start_sde_import_if_needed"),
      "the check has to come first: a watcher started by a second copy is "
      "the entire problem")
check("and it exits rather than carrying on",
      "sys.exit(0)" in main_block,
      "finding an instance and then starting anyway is no guard at all")

print("=" * 72)
print("6. Finding it, wherever it ended up (2026-12-22)")
print("=" * 72)

import os
import types

port, stop = serve({"app": app_identity.APP_NAME, "pid": 4242})
os.environ["EVE_TRADER_PORT"] = str(port)
found = flaskapp.find_other_copy()
check("it comes back with the port it answered on", found == {"app": app_identity.APP_NAME, "pid": 4242, "port": port},
      f"got {found!r}")
stop()
del os.environ["EVE_TRADER_PORT"]

real_free, real_ask = flaskapp._port_is_free, flaskapp.find_running_instance
taken, asked = {}, []
flaskapp._port_is_free = lambda host, port: port not in taken
flaskapp.find_running_instance = lambda host, port: asked.append(port) or taken[port]
check("a free first port means there is none, without asking anybody",
      flaskapp.find_other_copy() is None and not asked, f"asked {asked}")
taken.update({5000: None, 5001: {"app": "EveTrader", "pid": 7}})
found = flaskapp.find_other_copy()
check("something else on 5000 doesn't hide the copy that moved to 5001",
      found is not None and found["port"] == 5001, f"got {found!r}")
flaskapp._port_is_free, flaskapp.find_running_instance = real_free, real_ask

print("=" * 72)
print("7. Handing over to it")
print("=" * 72)

opened, posts = [], []
flaskapp.webbrowser.open = lambda url: opened.append(url) or True
answer = types.SimpleNamespace(json=lambda: {"shown": True})
real_post = flaskapp.requests.post
flaskapp.requests.post = lambda url, **kw: posts.append(url) or answer
check("one in the browser gets a tab",
      flaskapp.hand_over_to({"pid": 1, "port": 5001}) is True and opened == ["http://127.0.0.1:5001"] and not posts,
      f"{opened} {posts}")
opened.clear()
check("one with its own window is asked to come forward, and no tab opens",
      flaskapp.hand_over_to({"pid": 1, "port": 5000, "window": True}) is True and not opened
      and posts == ["http://127.0.0.1:5000" + flaskapp.INSTANCE_SHOW_PATH], f"{opened} {posts}")
answer.json = lambda: {"shown": False}
check("one that is just closing is not handed anything: this launch carries on",
      flaskapp.hand_over_to({"pid": 1, "port": 5000, "window": True}) is False and not opened)


def gone(url, **kw):
    raise flaskapp.requests.exceptions.ConnectionError("it has gone")

flaskapp.requests.post = gone
check("nor one that went while it was being asked",
      flaskapp.hand_over_to({"pid": 1, "port": 5000, "window": True}) is False)
flaskapp.requests.post = real_post

print("=" * 72)
print("8. Two double-clicks in a row (Windows)")
print("=" * 72)

# The second starts while the first is still loading and has no port to be
# asked on. Windows is what can tell: kernel32 is played by hand here.
import ctypes
import app_lifecycle


class Kernel32:
    def __init__(self, exists, waits=()):
        self.exists, self.waits = exists, list(waits)
        self.CreateMutexW = lambda *a: self._create(*a)
        self.WaitForSingleObject = lambda *a: self.waits.pop(0) if self.waits else 258

    def _create(self, _security, own_it, name):
        self.created = (own_it, name)
        return 77


class Function:
    """ctypes functions take attributes; plain methods don't."""

    def __init__(self, fn):
        self.fn = fn

    def __call__(self, *args):
        return self.fn(*args)


def turn(exists, waits, answers):
    kernel = Kernel32(exists, waits)
    kernel.CreateMutexW, kernel.WaitForSingleObject = Function(kernel.CreateMutexW), Function(kernel.WaitForSingleObject)
    ctypes.WinDLL = lambda name, use_last_error=False: kernel
    ctypes.get_last_error = lambda: 183 if exists else 0
    said = []
    ctypes.windll = types.SimpleNamespace(user32=types.SimpleNamespace(
        MessageBoxW=lambda owner, text, title, kind: said.append(text)))
    app_lifecycle.sys = types.SimpleNamespace(platform="win32", exit=sys.exit, stdout=sys.stdout)
    left = list(answers)
    try:
        return app_lifecycle.wait_for_turn(lambda: left.pop(0) if left else None), kernel, said
    finally:
        app_lifecycle.sys = sys

TIMEOUT, THEIRS_ENDED, THEIRS_DIED = 258, 0, 0x80
other = {"pid": 9, "port": 5000}
result, kernel, _ = turn(False, [], [None])
check("the first one goes ahead, and holds the name", result is None and kernel.created == (True, app_lifecycle.MUTEX_NAME))
check("a version from before the name existed is still found by its port", turn(False, [], [other])[0] == other)
check("the second waits for the first to answer", turn(True, [TIMEOUT] * 5, [None, None, other])[0] == other)
check("and goes ahead if the first closes instead", turn(True, [TIMEOUT, THEIRS_ENDED], [None])[0] is None)
check("or crashes", turn(True, [TIMEOUT, THEIRS_DIED], [None])[0] is None)
app_lifecycle.OTHER_COPY_WAIT_SECONDS = 0.05
try:
    turn(True, [], [])
    ended = False
except SystemExit as exc:
    ended = exc.code == 1
check("one that is there and never answers is reported, not doubled", ended,
      "starting a second copy beside a stuck one is the day this file is about")
installer = open(os.path.join(test_support.PROJECT_ROOT, "installer.iss"), encoding="utf-8").read()
check("the installer looks for the same name", f"AppMutex={app_lifecycle.MUTEX_NAME}" in installer)

print()
if failures:
    print(f"{len(failures)} CASE(S) FAILED: {failures}")
    sys.exit(1)
print("ALL CASES PASSED")
