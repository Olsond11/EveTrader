"""
The OAuth login wait must end, free its port, and ignore stray requests.

WHY THIS EXISTS. The maintainer, 2026-10-07, hit `invalid_scope` from EVE's SSO
(the corporation-jobs scope wasn't enabled on his application yet). When
SSO refuses like that, the browser lands on EVE's own error page and
NOTHING is ever redirected to localhost:8080. The app sat in
`server.handle_request()` -- no timeout -- with no message at all, and
because the socket was never closed, every later attempt died on "address
already in use" until the whole app was restarted. One misconfiguration
upstream turned into a hang plus a wedged port.

Three defects, three cases here:
  1. the wait has a deadline, and says what probably went wrong;
  2. the port is released afterwards, on every path;
  3. a request that ISN'T /callback (browsers fire /favicon.ico at a
     localhost origin on sight) neither ends the wait nor overwrites the
     real code with None.
"""
import socket
import sys
import threading
import time
import urllib.request

import test_support
test_support.install_stubs()

import auth

failures = []


def probe(port):
    """Can the app bind this port again? Asked exactly the way it binds.

    HTTPServer sets allow_reuse_address, so a connection lingering in
    TIME_WAIT from the login that just completed does NOT stop the next
    attempt -- a probe without SO_REUSEADDR would call that "bound" and
    fail for a reason the app never experiences.
    """
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("localhost", port))
        return "free"
    except OSError:
        return "bound"
    finally:
        s.close()


# This exercises the real login server, which binds the real port. If the
# app itself is running on this machine it may already hold 8080 -- say so
# and stop, rather than failing on an assertion that would read like a
# code regression.
if probe(8080) == "bound":
    print("SKIPPED: localhost:8080 is already in use (the app itself, most likely). "
          "Stop it and re-run this file to exercise the login callback server.")
    sys.exit(0)

print("=" * 72)
print("1. The wait has a deadline instead of hanging forever")
print("=" * 72)

assert hasattr(auth, "LOGIN_CALLBACK_TIMEOUT"), (
    "auth.LOGIN_CALLBACK_TIMEOUT is gone -- without a deadline the login waits forever on any SSO "
    "error, which is the bug this file is about."
)
assert 30 <= auth.LOGIN_CALLBACK_TIMEOUT <= 1800, auth.LOGIN_CALLBACK_TIMEOUT
print(f"   LOGIN_CALLBACK_TIMEOUT = {auth.LOGIN_CALLBACK_TIMEOUT}s")

# Run the real thing with the deadline shrunk, and no browser opened: this
# is exactly the invalid_scope case -- nothing ever hits the callback.
auth.LOGIN_CALLBACK_TIMEOUT = 2
auth.require_client_id = lambda: "test-client-id"
auth.webbrowser.open = lambda url: True

# Stand in for requests_oauthlib: this file is about the local callback
# server, not about EVE's SSO, and the real library isn't a dependency of
# the test environment. It hands back the `state` the login then has to
# match, which is exactly what the callback below echoes.
issued_state = {}


class StubSession:
    def __init__(self, *a, **k):
        pass

    def authorization_url(self, url, **kwargs):
        issued_state["value"] = "state-" + str(len(issued_state))
        return f"{url}?stub=1", issued_state["value"]


auth.OAuth2Session = StubSession

# In a thread with a join deadline: the regression this guards against is
# an INFINITE wait, and calling it directly would hang the whole suite
# instead of failing it.
timed_out = {}


def attempt_with_no_callback():
    try:
        auth.login_via_browser()
    except RuntimeError as e:
        timed_out["error"] = e
    except Exception as e:                      # noqa: BLE001 -- reported below
        timed_out["error"] = e
    else:
        timed_out["returned"] = True


started = time.monotonic()
waiter = threading.Thread(target=attempt_with_no_callback, daemon=True)
waiter.start()
waiter.join(timeout=20)
elapsed = time.monotonic() - started

assert not waiter.is_alive(), (
    f"login_via_browser() was still waiting {elapsed:.0f}s after a 2s deadline. That is the original "
    f"bug: when EVE's SSO refuses the request, nothing ever reaches the callback and the app hangs "
    f"with no message."
)
assert "returned" not in timed_out, "login_via_browser() returned instead of reporting the timeout"
msg = str(timed_out["error"])
assert "invalid_scope" in msg, (
    f"the timeout message doesn't name the most likely cause. The maintainer's actual failure was an SSO "
    f"`invalid_scope`, and the message is the only place the app can say so. Got: {msg}"
)
print(f"   gave up after {elapsed:.1f}s with a message naming invalid_scope")

print("=" * 72)
print("2. The port is given back afterwards")
print("=" * 72)

state = probe(8080)
assert state == "free", (
    "localhost:8080 is still bound after the login attempt ended. That is the half of this bug that "
    "made it sticky: the next attempt fails on 'address already in use' until the app is restarted."
)
print("   localhost:8080 is free again")

print("=" * 72)
print("3. A stray /favicon.ico neither ends the wait nor clobbers the code")
print("=" * 72)

auth.LOGIN_CALLBACK_TIMEOUT = 25
captured = {}


def fake_exchange(code, verifier):
    captured["code"] = code
    return {"access_token": "t", "refresh_token": "r", "expires_at": time.time() + 1200}


auth._exchange_code_for_token = fake_exchange
auth.get_character_id = lambda token: 99
auth.save_token = lambda cid, token: None

result = {}


def run_login():
    try:
        result["value"] = auth.login_via_browser()
    except Exception as e:                      # noqa: BLE001 -- reported below
        result["error"] = e


t = threading.Thread(target=run_login, daemon=True)
t.start()
for _ in range(100):                            # wait for the server to bind
    if probe(8080) == "bound":
        break
    time.sleep(0.05)
time.sleep(0.2)

# The stray request a browser makes on its own.
stray_status, stray_body = None, b""
try:
    r = urllib.request.urlopen("http://localhost:8080/favicon.ico", timeout=5)
    stray_status, stray_body = r.status, r.read()
except urllib.error.HTTPError as e:
    stray_status, stray_body = e.code, e.read()

assert stray_status == 404, (
    f"/favicon.ico got {stray_status}, not 404. The handler is treating ANY path as the OAuth "
    f"callback: it answers 'Login successful' to an unrelated request and writes code=None over "
    f"whatever the real redirect left behind."
)
assert b"Login successful" not in stray_body, stray_body
assert auth.auth_code_holder.get("code") is None and "state" not in auth.auth_code_holder, (
    f"a non-callback request wrote into the auth holder: {auth.auth_code_holder!r}"
)
print("   /favicon.ico answered 404 and touched nothing")

assert t.is_alive(), (
    "the stray /favicon.ico ended the login wait. handle_request() returns after ONE request of any "
    "kind, so the real redirect would arrive at a closed port."
)
print("   the login is still waiting")

urllib.request.urlopen(
    f"http://localhost:8080/callback?code=the-real-code&state={issued_state['value']}", timeout=5
).read()
t.join(timeout=15)

assert not t.is_alive(), "the login never finished after the real callback arrived"
assert "error" not in result, f"login raised after a valid callback: {result.get('error')}"
assert captured.get("code") == "the-real-code", (
    f"the code that reached the token exchange was {captured.get('code')!r}. The old handler wrote "
    f"code=None for ANY path, so a favicon request arriving after the redirect erased a good code."
)
assert result["value"][0] == 99
print("   the real /callback completed the login with the right code")

assert probe(8080) == "free", "the port stayed bound after a SUCCESSFUL login"
print("   and the port is free again")

print()
if failures:
    for f in failures:
        print("FAILED:", f)
    sys.exit(1)
print("ALL CASES PASSED")
