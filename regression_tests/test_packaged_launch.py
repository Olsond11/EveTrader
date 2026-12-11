"""
Launch behaviour a packaged build depends on: picking a port, and opening
a browser.

Both were listed as open in PACKAGING_PLAN.md and both are invisible on a
dev machine, which is the pattern every packaging item in that document
turned out to share.

WHAT IS HONESTLY TESTABLE HERE, AND WHAT IS NOT. The port-probe fix is
about Windows semantics: SO_REUSEADDR there permits binding to a port
another socket already holds, so a probe that sets it can report a busy
port as free. That cannot be reproduced on Linux, where the option only
affects TIME_WAIT sockets and the probe fails on a live listener either
way. So case 1 asserts the socket options the probe ASKS FOR -- which is
exactly where the bug lived -- and says so rather than implying it has
reproduced the Windows behaviour. Case 2 covers the part that is real on
every platform: the scan loop itself.
"""
import os
import socket
import sys
import tempfile
import threading
import time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import app as flaskapp

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"   OK  {label}")
    else:
        print(f"   FAIL {label}")
        if detail:
            print(f"        {detail}")
        failures.append(label)


print("=" * 72)
print("1. The probe asks for exclusive binding, never SO_REUSEADDR")
print("=" * 72)
requested = []
real_socket = socket.socket


class _RecordingSocket(real_socket):
    def setsockopt(self, level, optname, value):
        requested.append((level, optname, value))
        return super().setsockopt(level, optname, value)


socket.socket = _RecordingSocket
try:
    flaskapp._select_app_port()
finally:
    socket.socket = real_socket

reuse = [r for r in requested if r[1] == socket.SO_REUSEADDR]
check("the probe does not set SO_REUSEADDR",
      not reuse,
      "On Windows that option lets a bind succeed on a port already in use -- Microsoft's own "
      "documentation recommends SO_EXCLUSIVEADDRUSE instead -- so a probe that sets it can "
      "call a busy port free, and the app then reports itself listening somewhere it is "
      "fighting another process for. A probe wants default bind semantics.")

exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
if exclusive is None:
    # Expected on this machine: the constant is Windows-only. Printed
    # rather than silently skipped, so a run on Windows is visibly
    # different from a run here.
    print("   --  SO_EXCLUSIVEADDRUSE is not available on this platform "
          "(Windows-only), so the positive half of this is unverified here")
else:
    check("and it does set SO_EXCLUSIVEADDRUSE where that exists",
          any(r[1] == exclusive for r in requested),
          f"options requested: {requested}")

print("=" * 72)
print("2. A port that is actually in use is skipped")
print("=" * 72)
busy = real_socket(socket.AF_INET, socket.SOCK_STREAM)
busy.bind(("127.0.0.1", 0))
busy.listen(1)
busy_port = busy.getsockname()[1]
try:
    chosen = flaskapp._select_app_port(host="127.0.0.1", preferred_port=busy_port)
    check("the scan moves past a listening socket rather than returning its port",
          chosen != busy_port,
          f"returned {chosen}, the port something is already listening on")
    try:
        confirm = real_socket(socket.AF_INET, socket.SOCK_STREAM)
        confirm.bind(("127.0.0.1", chosen))
        confirm.close()
        bindable = True
    except OSError as exc:
        bindable = False
        bind_error = exc
    check("and the port it does return is genuinely free",
          bindable,
          f"binding {chosen} failed: {locals().get('bind_error')!r} -- the whole point of the "
          "probe is that what it hands back can actually be served on")
finally:
    busy.close()

print("=" * 72)
print("3. EVE_TRADER_PORT is honoured, and refuses rubbish")
print("=" * 72)
os.environ["EVE_TRADER_PORT"] = "5123"
try:
    check("an explicit port is used as given",
          flaskapp._select_app_port(host="127.0.0.1") == 5123)
    os.environ["EVE_TRADER_PORT"] = "not-a-port"
    try:
        flaskapp._select_app_port(host="127.0.0.1")
        raised = None
    except RuntimeError as exc:
        raised = str(exc)
    check("a non-numeric value fails loudly rather than silently falling back",
          raised is not None and "valid TCP port" in raised,
          f"got {raised!r} -- silently using 5000 instead would send the user to an address "
          "they did not ask for")
finally:
    os.environ.pop("EVE_TRADER_PORT", None)

print("=" * 72)
print("4. The browser opens only once the server is actually accepting")
print("=" * 72)
# THE RACE THIS GUARDS. A fixed sleep before opening loses to a first
# launch that runs schema migrations before binding: the browser arrives
# at a dead port, shows a connection error, and the user concludes the app
# is broken while it is in fact starting normally.
opened = []
flaskapp.webbrowser.open = lambda url: opened.append(url) or True

late = real_socket(socket.AF_INET, socket.SOCK_STREAM)
late.bind(("127.0.0.1", 0))
late_port = late.getsockname()[1]
late.close()   # nothing listening yet -- bound and released to reserve a number

accepted_before_open = {"value": None}


def _start_listening_after(delay):
    time.sleep(delay)
    srv = real_socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", late_port))
    srv.listen(1)
    accepted_before_open["server"] = srv


t = threading.Thread(target=_start_listening_after, args=(0.4,), daemon=True)
t.start()
started = time.monotonic()
result = flaskapp.open_browser_when_ready(
    f"http://127.0.0.1:{late_port}", "127.0.0.1", late_port, wait_seconds=5.0)
elapsed = time.monotonic() - started
t.join(timeout=2)
srv = accepted_before_open.get("server")
if srv:
    srv.close()

check("it waited for the port instead of opening immediately",
      elapsed >= 0.35,
      f"returned after {elapsed:.2f}s, before the server was up at 0.40s -- a browser opened "
      "then would have shown a connection error")
check("it opened the browser once the port came up",
      result is True and opened == [f"http://127.0.0.1:{late_port}"],
      f"result={result!r} opened={opened!r}")

print("=" * 72)
print("5. It gives up gracefully, and can be switched off")
print("=" * 72)
opened.clear()
dead = real_socket(socket.AF_INET, socket.SOCK_STREAM)
dead.bind(("127.0.0.1", 0))
dead_port = dead.getsockname()[1]
dead.close()
result = flaskapp.open_browser_when_ready(
    f"http://127.0.0.1:{dead_port}", "127.0.0.1", dead_port,
    wait_seconds=0.3, poll_seconds=0.05)
check("a server that never starts does not open a browser",
      result is False and not opened,
      f"result={result!r} opened={opened!r}")

opened.clear()
os.environ[flaskapp.NO_BROWSER_ENV] = "1"
try:
    # TIMED, not just "returned False". Without the timing this passes
    # even with the opt-out deleted: the call would wait the whole
    # timeout against a dead port and still return False having opened
    # nothing. The point of the opt-out is that it returns AT ONCE.
    started = time.monotonic()
    result = flaskapp.open_browser_when_ready(
        "http://127.0.0.1:1", "127.0.0.1", 1, wait_seconds=3.0, poll_seconds=0.05)
    elapsed = time.monotonic() - started
    check("the opt-out returns immediately rather than waiting out the timeout",
          result is False and not opened and elapsed < 0.5,
          f"result={result!r} opened={opened!r} after {elapsed:.2f}s -- a headless or service "
          "run must not block, nor launch a browser")
finally:
    os.environ.pop(flaskapp.NO_BROWSER_ENV, None)

opened.clear()


def _raising_open(url):
    raise RuntimeError("no display")


# A LIVE listener, so the call actually reaches webbrowser.open. The first
# version of this used a port nothing was listening on, so it returned
# False by timing out and never exercised the raising path at all -- it
# would have passed with the try/except deleted.
live = real_socket(socket.AF_INET, socket.SOCK_STREAM)
live.bind(("127.0.0.1", 0))
live.listen(1)
live_port = live.getsockname()[1]
try:
    flaskapp.webbrowser.open = _raising_open
    result = flaskapp.open_browser_when_ready(
        f"http://127.0.0.1:{live_port}", "127.0.0.1", live_port,
        wait_seconds=3.0, poll_seconds=0.05)
    check("a browser that raises does not take the app down with it",
          result is False,
          "opening a window is a convenience; an app that refuses to run because it could "
          "not is worse than one that prints its address")

    # And the plain False return, which is what webbrowser.open actually
    # does on a machine with no browser configured -- it does not raise.
    opened.clear()
    flaskapp.webbrowser.open = lambda url: False
    result = flaskapp.open_browser_when_ready(
        f"http://127.0.0.1:{live_port}", "127.0.0.1", live_port,
        wait_seconds=3.0, poll_seconds=0.05)
    check("and a browser that just declines is reported honestly",
          result is False,
          "webbrowser.open returns False rather than raising when there is nothing to open, "
          "so claiming success on its return value would be a lie in the common case")
finally:
    live.close()

print("=" * 72)
print("6. The build is configured the way a distributed one needs")
print("=" * 72)
project = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
spec = open(os.path.join(project, "eve_trader.spec"), encoding="utf-8").read()
check("upx is off",
      "upx=False" in spec,
      "UPX-compressed binaries draw more antivirus false positives, and an unsigned onefile "
      "already attracts enough attention for the sake of a few MB")
check("the exe gets an icon",
      "icon=str(project_root" in spec and "eve_trader.ico" in spec)
check("and the icon file it names actually exists",
      os.path.isfile(os.path.join(project, "eve_trader.ico")),
      "the spec would fail the build, which is the one error nobody sees until they build")

iss_path = os.path.join(project, "installer.iss")
check("there is an installer script", os.path.isfile(iss_path))
iss = open(iss_path, encoding="utf-8").read()
# Parsed, not grepped. The first version of this checked that the section
# and the words "%APPDATA%" were PRESENT, which stays true after someone
# adds a line that deletes the user's whole data directory -- it passed
# with exactly that line added. What matters is that the section contains
# no deletion directives at all.
section = []
in_section = False
for raw in iss.splitlines():
    line = raw.strip()
    if line.startswith("["):
        in_section = line.lower() == "[uninstalldelete]"
        continue
    if in_section and line and not line.startswith(";"):
        section.append(line)
check("the installer deletes no user data on uninstall",
      not section,
      f"[UninstallDelete] contains {section} -- %APPDATA%\\EveTrader holds the database, the "
      "saved logins and months of market history. An uninstall removing those is not "
      "recoverable, and a reinstall should find everything where it left it.")
check("it installs without needing an administrator",
      "PrivilegesRequired=lowest" in iss,
      "the app writes nothing to its own directory, so elevation would buy nothing")
check("it carries a fixed AppId so upgrades replace rather than stack",
      "AppId=" in iss)

# Both files are build inputs: a clone without them cannot build the app
# it just cloned.
#
# SKIPPED IN THE PUBLISHED COPY, and this is not a dodge. publish.py is
# in its own EXCLUDE_NAMES -- the scrubber never ships the script that
# does the scrubbing -- so in the staging tree this file is absent and
# reading it raises. The assertion is about the PRIVATE project's
# configuration, and the published copy is the wrong place to ask: by the
# time this code is running from a clone, whether the allowlist was right
# has already been settled by whether the files arrived.
#
# Printed rather than passed over in silence, so a run that checked
# nothing looks different from a run that checked and was happy. Found by
# publish.py itself, which runs this suite against the scrubbed copy
# precisely because the scrub has broken fixtures before.
publish_path = os.path.join(project, "publish.py")
if not os.path.isfile(publish_path):
    print("   --  publish.py is not present (this is the published copy), so the "
          "build-inputs-in-ALLOWLIST check does not apply here")
else:
    publish = open(publish_path, encoding="utf-8").read()
    for needed in ("eve_trader.spec", "eve_trader.ico", "installer.iss"):
        check(f"{needed} is published to the repo",
              f'"{needed}"' in publish,
              "it is referenced by the build but not in publish.py's ALLOWLIST, so a fresh "
              "clone would be missing it")

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
print("All packaged-launch checks passed.")
