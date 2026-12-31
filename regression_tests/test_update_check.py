"""
Telling someone their install is out of date, and nothing more.

The maintainer, 2026-12-11: "How can updates be pushed to this app?" Most of the
answer already existed -- a fixed AppId so an installer upgrades in
place, user data outside the install directory, and run_schema_migrations
at startup so an older database catches itself up. The gap was that
nobody running an old build had any way to know.

THE FAILURE MODE THIS FILE IS MOSTLY ABOUT. A broken update check does
not look broken. "Couldn't reach GitHub", "the tag didn't parse" and
"you're up to date" all render as a quiet screen with no banner, so a
check that silently never fires is indistinguishable from one that works
until the day it matters -- which is the day a release has to reach
people. Several cases below exist only to pin that distinction down.

NOT TESTED HERE: that any particular release exists. These never touch
the network; a test that depends on GitHub would fail on a train.
"""
import os
import sys
import tempfile
import time

import test_support
test_support.install_stubs()
# This one is about the check itself; its requests are faked below.
os.environ.pop("EVE_TRADER_NO_UPDATE_CHECK", None)

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import app_identity
import update_check

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"   OK  {label}")
    else:
        print(f"   FAIL {label}")
        if detail:
            print(f"        {detail}")
        failures.append(label)


class _Resp:
    def __init__(self, payload=None, status=200, boom=None):
        self._payload = payload if payload is not None else {}
        self.status_code = status
        self._boom = boom
        self.headers = {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise update_check.requests.HTTPError(f"{self.status_code}")

    def json(self):
        if self._boom:
            raise self._boom
        return self._payload


def _reset():
    for key in (update_check.LAST_CHECK_SETTING_KEY,
                update_check.LATEST_SEEN_SETTING_KEY,
                update_check.CHECK_SETTING_KEY):
        db.delete_setting(key)
    with update_check._LOCK:
        update_check._STATE.update(
            {"latest": None, "newer": False, "checked_at": None, "error": None})


print("=" * 72)
print("1. Version comparison, including the shapes that look equal but aren't")
print("=" * 72)
cases = [
    ("0.2.0", "0.1.0", True,  "a plain newer release"),
    ("0.1.0", "0.1.0", False, "the same version"),
    ("0.1.0", "0.2.0", False, "an OLDER release must never prompt an upgrade"),
    ("v0.2.0", "0.1.0", True, "a git tag's leading v -- tags carry one, APP_VERSION doesn't"),
    ("0.10.0", "0.9.0", True, "10 is after 9; a string compare would say otherwise"),
    ("1.2", "1.2.0", False,   "1.2 and 1.2.0 are the same version, padded"),
    # THE CASE THAT NEEDS THE PADDING. Python already compares (1,2) < (1,2,0)
    # correctly, so the line above passes with the padding deleted; this one
    # does not -- unpadded, (1,2,0) > (1,2) is True and the app would nag
    # forever about a release it is already running.
    ("1.2.0", "1.2", False,   "and the same the other way round"),
    ("1.2.1", "1.2", True,    "and padding works the other way"),
    ("", "0.1.0", False,      "an empty tag says nothing"),
    ("not-a-version", "0.1.0", False, "an unparseable tag must not claim to be newer"),
    ("0.2.0", "", False,      "nor an unparseable current version"),
]
for latest, current, expected, why in cases:
    got = update_check.is_newer(latest, current)
    check(f"{latest or '(empty)'!s:>14} vs {current or '(empty)':<8} -> {str(expected):<5}  {why}",
          got == expected, f"got {got}")

print("=" * 72)
print("2. A newer release is reported; the same one isn't")
print("=" * 72)
_reset()
update_check.requests.get = lambda url, **kw: _Resp({"tag_name": "v9.9.9"})
state = update_check.check_now(force=True)
check("a newer tag sets newer=True and carries the version",
      state["newer"] is True and state["latest"] == "v9.9.9",
      f"got {state!r}")
check("and it is remembered, so a restart still shows the banner",
      db.get_setting(update_check.LATEST_SEEN_SETTING_KEY) == "v9.9.9",
      f"stored {db.get_setting(update_check.LATEST_SEEN_SETTING_KEY)!r}")

_reset()
update_check.requests.get = lambda url, **kw: _Resp({"tag_name": app_identity.APP_VERSION})
state = update_check.check_now(force=True)
check("the version we are already running is not reported as an update",
      state["newer"] is False and state["error"] is None,
      f"got {state!r}")

print("=" * 72)
print("3. Every failure is survivable and distinguishable")
print("=" * 72)
_reset()


def _offline(url, **kw):
    raise update_check.requests.ConnectionError("no route to host")


update_check.requests.get = _offline
state = update_check.check_now(force=True)
check("being offline does not raise",
      state["newer"] is False and state["error"],
      f"got {state!r} -- a version check must never be able to break the app")
check("and the failure is recorded rather than passed off as 'up to date'",
      "no route" in (state["error"] or ""),
      f"got {state['error']!r}. These look identical on screen otherwise, which is how a "
      "check that stopped working goes unnoticed until the day a release has to reach people")

_reset()
update_check.requests.get = lambda url, **kw: _Resp(status=404)
state = update_check.check_now(force=True)
check("no releases published yet is a normal state, not an error",
      state["newer"] is False and state["error"] is None,
      f"got {state!r} -- a project that has not cut a release must not show a scary message")

_reset()
update_check.requests.get = lambda url, **kw: _Resp(status=403)
state = update_check.check_now(force=True)
check("a rate-limited response is reported as a failure",
      state["error"] is not None, f"got {state!r}")

_reset()
update_check.requests.get = lambda url, **kw: _Resp(boom=ValueError("not json"))
state = update_check.check_now(force=True)
check("a malformed body is caught too",
      state["newer"] is False and state["error"] is not None, f"got {state!r}")

print("=" * 72)
print("4. It asks once a day, not once a page")
print("=" * 72)
_reset()
calls = []
update_check.requests.get = lambda url, **kw: calls.append(url) or _Resp({"tag_name": "v9.9.9"})
update_check.check_now(force=True)
check("the first check makes a request", len(calls) == 1, f"{len(calls)} calls")

# Wipe the in-memory result but keep what's stored, so the next line
# tests that start_background_check RELOADS it. Without this it passed on
# the value left in _STATE by the check above, and the reload could be
# deleted without the test noticing.
with update_check._LOCK:
    update_check._STATE.update({"latest": None, "newer": False})
# It looks whether a day has passed every hour (2026-12-29: it was only at the
# start, and he leaves the app open). That hour is short here.
update_check.LOOK_EVERY_SECONDS = 0.02
thread = update_check.start_background_check()
time.sleep(0.3)
check("a second start, straight after, makes no further request",
      len(calls) == 1,
      f"{len(calls)} calls -- unauthenticated GitHub requests are rate limited per IP, and "
      "someone who opens this app ten times a day should cause one request, not ten")
check("but the cached answer is still shown",
      update_check.state()["newer"] is True,
      "an update found yesterday is still an update today; waiting for the next successful "
      "request to re-show it would hide it for a day")

# And the interval genuinely expires.
db.set_setting(update_check.LAST_CHECK_SETTING_KEY,
               str(time.time() - update_check.CHECK_INTERVAL_SECONDS - 60))


def waits_for(calls_wanted):
    for _ in range(200):
        if len(calls) >= calls_wanted:
            return True
        time.sleep(0.05)
    return False


check("once the interval has passed, it checks again, without being started again",
      waits_for(2) and thread.is_alive(), f"{len(calls)} calls")
time.sleep(0.3)
check("and nothing before the next day is over", len(calls) == 2, f"{len(calls)} calls")
check("starting it twice is once", update_check.start_background_check() is thread)

print("=" * 72)
print("5. It can be turned off, and off means no request at all")
print("=" * 72)
look, update_check.look_if_due = update_check.look_if_due, lambda: None
time.sleep(0.2)
_reset()
calls.clear()
check("checking is on by default", update_check.is_enabled() is True)
update_check.set_enabled(False)
check("and can be turned off", update_check.is_enabled() is False)
update_check.look_if_due = look
update_check.start_background_check()
time.sleep(0.3)
check("turned off, the background start makes no request",
      not calls,
      f"made {len(calls)} -- 'off' has to mean nothing leaves the machine, not a hidden "
      "request whose answer is discarded")
time.sleep(0.3)
update_check.look_if_due = lambda: None         # enough of that for here
# AND check_now directly: start_background_check has its own enabled
# check, so testing only through it leaves check_now's guard unproven --
# which it was, until this line.
update_check.check_now()
check("and calling the check itself still makes none",
      not calls,
      f"made {len(calls)} -- the guard has to be on the function that makes the request, "
      "not only on the one caller that happens to ask first today")
update_check.set_enabled(True)

print("=" * 72)
print("6. It never downloads or runs anything")
print("=" * 72)
# The deliberate limit on this feature. Asserted rather than trusted,
# because "while we're here, just run the installer" is a one-line change
# someone could make in good faith, and it is the wrong call for an
# unsigned binary.
project = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
src = open(os.path.join(project, "update_check.py"), encoding="utf-8").read()
code = "\n".join(l for l in src.splitlines()
                 if not l.lstrip().startswith("#"))
for banned in ("subprocess", "os.startfile", "os.system", "ShellExecute", "webbrowser"):
    check(f"update_check does not use {banned}",
          banned not in code,
          "this feature links to a download; it must not fetch or execute one. An app that "
          "already trips SmartScreen should not also be teaching people that it runs new "
          "code on its own.")

print("=" * 72)
print("7. The version the app reports and the version the installer stamps agree")
print("=" * 72)
# They live in two files and nothing wires them together: installer.iss
# is read by a tool that cannot import Python. That was tolerable before
# an update check existed and is not now -- if they drift, the app
# compares the wrong number against the release tag and either nags
# forever or stays quiet forever.
iss = open(os.path.join(project, "installer.iss"), encoding="utf-8").read()
iss_version = None
for line in iss.splitlines():
    if line.strip().startswith("#define MyAppVersion"):
        iss_version = line.split('"')[1]
        break
check("installer.iss declares a version", iss_version is not None, "no #define MyAppVersion")
check("and it matches app_identity.APP_VERSION",
      iss_version == app_identity.APP_VERSION,
      f"installer.iss says {iss_version!r}, app_identity says {app_identity.APP_VERSION!r}. "
      "Bump both together: the installer stamps one into Installed apps while the app "
      "compares the other against the release tag.")

print("=" * 72)
print("8. The banner and the version appear on the page")
print("=" * 72)
sys.path.insert(0, project)
import app as flaskapp
client = flaskapp.app.test_client()

_reset()
# Checked on a page WITHOUT the Settings Updates panel, which prints the
# version too -- on /settings this assertion passed with the footer
# deleted.
other = client.get("/characters").get_data(as_text=True)
check("the running version is shown in the page footer",
      app_identity.APP_VERSION in other,
      "'which build are you on?' needs an answer that isn't 'open a file'")
page = client.get("/settings").get_data(as_text=True)
check("no banner when there is nothing newer",
      "is available" not in page,
      "a banner that is always there is a banner nobody reads")

with update_check._LOCK:
    update_check._STATE.update({"latest": "v9.9.9", "newer": True})
page = client.get("/settings").get_data(as_text=True)
check("the banner appears when a newer release is known",
      "Version v9.9.9 is available" in page, page[:300])
check("it links to the releases page rather than a binary",
      update_check.RELEASES_PAGE_URL in page,
      "the user fetches and runs the installer themselves, deliberately")
check("it says upgrading keeps their data",
      "leaves your" in page and "database" in page,
      "the first question anyone asks before running an installer over a working app")

# The context processor is what puts this on EVERY page rather than the
# one route someone remembered.
page = client.get("/characters").get_data(as_text=True)
check("and it is on other pages too, not just Settings",
      "Version v9.9.9 is available" in page,
      "wired through a context processor precisely so no route can forget it")

print("=" * 72)
print("9. Check now, in Settings")
print("=" * 72)
NOW = {"now": "1", "update_check_enabled": "1"}


def answer(*args, **kw):
    """What GitHub says from here on; calls has what it was asked."""
    calls.clear()
    update_check.requests.get = lambda url, **k: calls.append(url) or _Resp(*args, **kw)


def restarted():
    with update_check._LOCK:
        update_check._STATE.update({"latest": None, "newer": False, "checked_at": None, "error": None})
    update_check._load_cached()


def pressed(data=NOW):
    return client.post("/settings/update_check", data=data, follow_redirects=True).get_data(as_text=True)


_reset()
page = client.get("/settings").get_data(as_text=True)
check("there is a button for it", 'name="now" value="1">Check now</button>' in page)
check("before the first look it says so", "Nothing has been checked yet." in page and "Last checked" not in page)
db.set_setting(update_check.LAST_CHECK_SETTING_KEY, str(time.time() - 60))
answer({"tag_name": "v9.9.9"})
page = pressed()
check("it asks, a minute after the last time", len(calls) == 1, f"{len(calls)} calls")
check("and the banner is on the page that comes back",
      "Version v9.9.9 is available.</strong>" in page and "You have the newest version" not in page)
stamp = time.strftime("%b %d, %Y at ", time.localtime())
check("with when that was", "Last checked " + stamp in page)
restarted()
page = client.get("/settings").get_data(as_text=True)
check("which it still knows after a restart", "Last checked " + stamp in page and "Version v9.9.9 is available" in page)

answer({"tag_name": app_identity.APP_VERSION})
page = pressed()
check("nothing newer is an answer too, not silence",
      "You have the newest version." in page and "is available" not in page)
check("only right after pressing it", "You have the newest version." not in client.get("/settings").get_data(as_text=True))

answer({"tag_name": "v9.9.9"})
pressed()
answer(status=404)
page = pressed()
check("a release that was taken back isn't offered any more",
      "There is no version to download" in page and "is available" not in page and "up to date" not in page)
restarted()
page = client.get("/settings").get_data(as_text=True)
check("nor after a restart", "There was no version to download" in page and "is available" not in page)

looked = str(time.time() - 3 * update_check.CHECK_INTERVAL_SECONDS)
db.set_setting(update_check.LAST_CHECK_SETTING_KEY, looked)
answer(status=403)
page = pressed()
check("no answer is not the same as nothing newer",
      "Couldn't ask GitHub" in page.replace("&#39;", "'") and "You have the newest version" not in page)
check("and the next start tries again", db.get_setting(update_check.LAST_CHECK_SETTING_KEY) == looked)

answer({"tag_name": "v9.9.9"})
update_check.set_enabled(False)
pressed({"now": "1"})
check("it works with the daily one switched off, and leaves that off",
      len(calls) == 1 and update_check.is_enabled() is False)
pressed(NOW)
check("whatever the box says", update_check.is_enabled() is False)
answer({"tag_name": "v9.9.9"})
pressed({"update_check_enabled": "1"})
check("Save saves, and asks nobody", not calls and update_check.is_enabled() is True)

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
print("All update-check tests passed.")
