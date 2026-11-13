"""
Verifies the 2026-08-29 PKCE migration in auth.py (PACKAGING_PLAN.md item
1): no client_secret is ever sent to EVE's token endpoint (initial
exchange OR refresh), the PKCE code_verifier/code_challenge pair is
generated correctly per RFC 7636 and EVE SSO's own documented native-app
flow, expires_at is computed correctly from a standard expires_in
response, and the new OAuth `state` CSRF check actually rejects a
mismatched callback instead of silently proceeding.

Runs a real local HTTP server standing in for EVE SSO's token endpoint
and inspects the literal request body/headers auth.py sends it -- this is
checking the actual bytes on the wire, not just reading the source and
trusting it.
"""
import sys, types, tempfile, time, threading, json
from urllib.parse import urlparse, parse_qs, urlencode

# --- stub external deps not installed in this sandbox ---

import test_support
test_support.install_stubs()

# This test also exercises login_via_browser(), which needs a richer
# OAuth2Session stub than test_support's generic one (it must support
# authorization_url()) -- override just that piece for this file. Real
# network calls (the part this test cares about most) go through the
# real `requests` library to the local mock server below, not through
# this fake at all.
class FakeOAuth2Session:
    def __init__(self, client_id, redirect_uri=None, scope=None, **k):
        self.client_id = client_id
        self.redirect_uri = redirect_uri
        self.scope = scope

    def authorization_url(self, url, **kwargs):
        import secrets as _secrets
        state = _secrets.token_urlsafe(16)
        params = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "scope": " ".join(self.scope or []),
            "state": state,
        }
        params.update(kwargs)
        return f"{url}?{urlencode(params)}", state
oauth_mod = sys.modules["requests_oauthlib"]
oauth_mod.OAuth2Session = FakeOAuth2Session

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import auth

auth.CLIENT_ID = "test-client-id-no-secret-needed"
auth.CLIENT_SECRET = "leftover-in-.env-should-never-be-sent"  # sanity: even if set, must never appear on the wire
scratch_dir = tempfile.mkdtemp()
from pathlib import Path
auth.TOKENS_DIR = Path(scratch_dir) / "tokens"

# ============================================================
# Part 1: PKCE pair generation -- RFC 7636 shape/correctness
# ============================================================
import base64, hashlib

verifier, challenge = auth._generate_pkce_pair()
assert 43 <= len(verifier) <= 128, f"code_verifier length {len(verifier)} outside RFC 7636's 43-128 range"
allowed_chars = set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
assert set(verifier) <= allowed_chars, f"code_verifier uses characters outside RFC 7636's allowed set: {set(verifier) - allowed_chars}"
expected_challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
assert challenge == expected_challenge, "code_challenge isn't SHA-256(code_verifier), base64url, no padding"
assert "=" not in challenge, "code_challenge must not be padded"
# Two consecutive calls must never reuse a verifier (each login attempt gets its own).
verifier2, _ = auth._generate_pkce_pair()
assert verifier2 != verifier, "code_verifier must be freshly random per call, not reused"
print("OK: code_verifier/code_challenge generated correctly per RFC 7636 / EVE SSO's native-app spec")

# ============================================================
# Part 2: mock EVE SSO token endpoint -- inspect the real request
# ============================================================
from http.server import HTTPServer, BaseHTTPRequestHandler

captured_requests = []

def _fake_jwt_access_token(character_id=999888777):
    # Minimal unsigned-but-correctly-shaped JWT so get_character_id()'s
    # jwt.decode(..., verify_signature=False) can actually parse it, the
    # same way it parses EVE's real (signed) access tokens -- this test
    # only needs the 'sub' claim EVE's real tokens carry.
    import base64 as _b64, json as _json
    def _seg(obj):
        return _b64.urlsafe_b64encode(_json.dumps(obj).encode()).decode().rstrip("=")
    header = _seg({"alg": "none", "typ": "JWT"})
    payload = _seg({"sub": f"CHARACTER:EVE:{character_id}", "name": "Mock Character"})
    return f"{header}.{payload}."

class MockTokenHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        raw_body = self.rfile.read(length).decode("utf-8")
        body = parse_qs(raw_body, keep_blank_values=True)
        captured_requests.append({
            "path": self.path,
            "content_type": self.headers.get("Content-Type"),
            "body": {k: v[0] for k, v in body.items()},
            "raw_body": raw_body,
        })
        response = {
            "access_token": _fake_jwt_access_token(),
            "token_type": "Bearer",
            "expires_in": 1200,
            "refresh_token": "mock-refresh-token-xyz789",
        }
        payload = json.dumps(response).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, format, *args):
        pass

mock_server = HTTPServer(("127.0.0.1", 0), MockTokenHandler)
mock_port = mock_server.server_address[1]
mock_thread = threading.Thread(target=mock_server.serve_forever, daemon=True)
mock_thread.start()
auth.TOKEN_URL = f"http://127.0.0.1:{mock_port}/token"

# ============================================================
# Part 3: _exchange_code_for_token -- the initial authorization_code leg
# ============================================================
before = time.time()
token = auth._exchange_code_for_token("fake-auth-code-123", verifier)
after = time.time()

req = captured_requests[-1]
assert req["content_type"] == "application/x-www-form-urlencoded", req["content_type"]
assert req["body"]["grant_type"] == "authorization_code", req["body"]
assert req["body"]["code"] == "fake-auth-code-123", req["body"]
assert req["body"]["client_id"] == "test-client-id-no-secret-needed", req["body"]
assert req["body"]["code_verifier"] == verifier, req["body"]
assert "client_secret" not in req["body"], f"BUG: client_secret was sent to the token endpoint! body={req['body']}"
print("OK: authorization_code exchange sends grant_type/code/client_id/code_verifier and NEVER client_secret")

assert token["access_token"].count(".") == 2
assert token["refresh_token"] == "mock-refresh-token-xyz789"
assert before + 1200 - 2 <= token["expires_at"] <= after + 1200 + 2, (
    f"expires_at not computed correctly from expires_in: {token['expires_at']}"
)
print("OK: expires_at correctly computed from the response's expires_in")

# ============================================================
# Part 4: _refresh_access_token -- the refresh_token leg
# ============================================================
captured_requests.clear()
refreshed = auth._refresh_access_token("some-refresh-token-value")
req = captured_requests[-1]
assert req["body"]["grant_type"] == "refresh_token", req["body"]
assert req["body"]["refresh_token"] == "some-refresh-token-value", req["body"]
assert req["body"]["client_id"] == "test-client-id-no-secret-needed", req["body"]
assert "client_secret" not in req["body"], f"BUG: client_secret was sent on refresh! body={req['body']}"
assert "code_verifier" not in req["body"], "code_verifier shouldn't appear on a refresh (PKCE only applies to the initial exchange)"
print("OK: refresh_token exchange sends grant_type/refresh_token/client_id and NEVER client_secret")

# ============================================================
# Part 5: get_token()'s expiry-check + refresh path, end to end
# ============================================================
CHAR_ID = 4242
expired_token = {
    "access_token": "stale-access-token",
    "refresh_token": "refresh-me-please",
    "expires_at": time.time() - 100,  # already expired
}
auth.save_token(CHAR_ID, expired_token)
captured_requests.clear()
result = auth.get_token(CHAR_ID, allow_interactive=False)
assert len(captured_requests) == 1, "expected exactly one refresh POST for an expired token"
assert captured_requests[0]["body"]["grant_type"] == "refresh_token"
assert "client_secret" not in captured_requests[0]["body"]
assert result["access_token"].count(".") == 2
# The refreshed token must have been persisted to disk too.
reloaded = auth.load_token(CHAR_ID)
assert reloaded["access_token"].count(".") == 2
print("OK: get_token() refreshes an expired token via the new no-secret path and persists the result")

# A NOT-expired token must NOT trigger any network call at all.
fresh_token = {
    "access_token": "still-good-access-token",
    "refresh_token": "unused-refresh-token",
    "expires_at": time.time() + 3600,
}
auth.save_token(CHAR_ID, fresh_token)
captured_requests.clear()
result2 = auth.get_token(CHAR_ID, allow_interactive=False)
assert len(captured_requests) == 0, "a non-expired token should never hit the network"
assert result2["access_token"] == "still-good-access-token"
print("OK: get_token() returns a still-valid token without touching the network")

# ============================================================
# Part 6: login_via_browser()'s state (CSRF) check
# ============================================================
import requests as _requests

def fire_callback_after_delay(delay, code, state):
    time.sleep(delay)
    try:
        _requests.get(f"http://localhost:8080/callback", params={"code": code, "state": state}, timeout=5)
    except Exception:
        pass

import webbrowser
real_webbrowser_open = webbrowser.open
webbrowser.open = lambda url: True  # never actually try to pop a browser in this sandbox

# --- Case A: mismatched state must be rejected ---
t = threading.Thread(target=fire_callback_after_delay, args=(0.3, "some-code", "WRONG-STATE-VALUE"), daemon=True)
t.start()
try:
    auth.login_via_browser()
    raised = False
except RuntimeError as e:
    raised = True
    err_msg = str(e)
finally:
    t.join(timeout=2)

assert raised, "expected login_via_browser() to raise on a state mismatch, but it didn't"
assert "state" in err_msg.lower(), err_msg
print(f"OK: state mismatch correctly rejected: {err_msg}")

# --- Case B: matching state (real end-to-end login attempt) succeeds ---
# We can't predict the state login_via_browser() will generate (FakeOAuth2Session
# picks a fresh random one each call) -- so instead of guessing it, monkeypatch
# FakeOAuth2Session.authorization_url just for this one call to also stash the
# state it picked somewhere this test can read, then fire the callback with
# that exact value.
generated_state_holder = {}
real_auth_url = oauth_mod.OAuth2Session.authorization_url
def spying_authorization_url(self, url, **kwargs):
    result_url, state = real_auth_url(self, url, **kwargs)
    generated_state_holder["state"] = state
    return result_url, state
oauth_mod.OAuth2Session.authorization_url = spying_authorization_url

def fire_callback_matching_state(delay, code):
    time.sleep(delay)
    # Wait for the state to actually be generated by the main thread first.
    for _ in range(50):
        if "state" in generated_state_holder:
            break
        time.sleep(0.05)
    try:
        _requests.get("http://localhost:8080/callback", params={"code": code, "state": generated_state_holder["state"]}, timeout=5)
    except Exception:
        pass

captured_requests.clear()
t2 = threading.Thread(target=fire_callback_matching_state, args=(0.3, "good-code-456"), daemon=True)
t2.start()
character_id, token = auth.login_via_browser()
t2.join(timeout=2)

assert token["access_token"].count(".") == 2
assert captured_requests[-1]["body"]["code"] == "good-code-456"
assert captured_requests[-1]["body"]["code_verifier"], "code_verifier must have been sent"
assert "client_secret" not in captured_requests[-1]["body"]
print("OK: a matching-state callback completes the login normally, with PKCE and no client_secret")

webbrowser.open = real_webbrowser_open
mock_server.shutdown()

print()
print("ALL CASES PASSED")
