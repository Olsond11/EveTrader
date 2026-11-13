import sys, types, tempfile, json, time
from pathlib import Path

import test_support
test_support.install_stubs()

# jwt is used inside get_character_id -- provide a minimal fake that
# decodes a base64-free "sub" claim we control directly via a dict token.
jwt_mod = types.ModuleType("jwt")
def fake_decode(access_token, options=None):
    # access_token IS the sub claim in this test's fake tokens.
    return {"sub": f"CHARACTER:EVE:{access_token}"}
jwt_mod.decode = fake_decode
sys.modules["jwt"] = jwt_mod

import auth

# The refresh path this test exercises changed under it at the 2026-08-29
# PKCE migration and nobody updated the stub, so this file sat red in the
# "known environment failures" list until 2026-09-24. It used to patch
# auth.OAuth2Session, but get_token() hasn't routed a refresh through
# OAuth2Session since that migration -- it calls _refresh_access_token()
# -> _post_token_request() -> requests.post. With the old stub in place the
# real path ran, hit require_client_id(), and raised because a scratch
# checkout has no .env to supply an application ID.
#
# Stubbed at requests.post instead of at _refresh_access_token, so
# everything above the network still runs for real: the grant payload
# _refresh_access_token builds, require_client_id()'s check, and
# _post_token_request's own status handling and expires_at computation.
# CLIENT_ID is set directly, the same way test_auth_pkce_migration.py does
# it -- the value is arbitrary, it just has to exist.
auth.CLIENT_ID = "test-client-id-no-secret-needed"

token_posts = []


class FakeTokenResponse:
    # _post_token_request gates on resp.ok and reports resp.status_code in
    # its error message, so a stand-in needs both.
    ok = True
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def fake_token_post(url, *args, **kwargs):
    token_posts.append({"url": url, "data": kwargs.get("data")})
    # expires_in rather than expires_at on purpose: converting one to the
    # other is _post_token_request's job and this keeps it under test.
    return FakeTokenResponse({
        "access_token": "111-refreshed",
        "refresh_token": "refresh-111",
        "expires_in": 1200,
    })


auth.requests.post = fake_token_post

tmp_dir = Path(tempfile.mkdtemp())
auth.TOKENS_DIR = tmp_dir / "tokens"
auth.LEGACY_TOKEN_PATH = tmp_dir / "token.json"

def fake_token(character_id, expires_at=None):
    return {"access_token": str(character_id), "refresh_token": f"refresh-{character_id}",
            "expires_at": expires_at if expires_at is not None else time.time() + 3600}

print("=" * 70)
print("save_token / load_token / list_saved_character_ids")
print("=" * 70)
auth.save_token(111, fake_token(111))
auth.save_token(222, fake_token(222))
assert auth.load_token(111)["access_token"] == "111"
assert auth.load_token(333) is None
assert auth.list_saved_character_ids() == [111, 222]
print("OK: per-character token files save/load/list correctly")

print("=" * 70)
print("get_token: valid non-expired token returned as-is, no refresh")
print("=" * 70)
token = auth.get_token(111, allow_interactive=False)
assert token["access_token"] == "111"
print("OK")

print("=" * 70)
print("get_token: expired token triggers a refresh, saved back under the same character_id")
print("=" * 70)
auth.save_token(111, fake_token(111, expires_at=time.time() - 10))
refreshed = auth.get_token(111, allow_interactive=False)
assert refreshed["access_token"] == "111-refreshed", refreshed
on_disk = auth.load_token(111)
assert on_disk["access_token"] == "111-refreshed"
# expires_at is computed by _post_token_request from the expires_in the
# fake response returned, so this also confirms that conversion still
# happens rather than the token being persisted with no expiry at all.
assert on_disk["expires_at"] > time.time(), on_disk
print("OK: expired token refreshed and persisted")

print("=" * 70)
print("the refresh POST carries THIS character's refresh token, and no secret")
print("=" * 70)
assert len(token_posts) == 1, f"expected exactly one token POST, got {len(token_posts)}"
sent = token_posts[0]["data"]
assert sent["grant_type"] == "refresh_token", sent
assert sent["refresh_token"] == "refresh-111", (
    "the refresh must send the saved refresh token belonging to the character being refreshed -- "
    f"sending another character's would silently refresh the wrong account. Got {sent!r}"
)
assert sent["client_id"] == "test-client-id-no-secret-needed", sent
assert "client_secret" not in sent, (
    f"PKCE means no client secret is ever sent (PACKAGING_PLAN.md item 1) -- got {sent!r}"
)
print("OK: refresh_token grant sent for the right character, client_id present, no client_secret")

print("=" * 70)
print("get_token: no saved token + allow_interactive=False raises, never blocks")
print("=" * 70)
try:
    auth.get_token(999, allow_interactive=False)
    assert False, "should have raised"
except RuntimeError as e:
    assert "999" in str(e)
    print(f"OK: raised cleanly -- {e}")

print("=" * 70)
print("get_token: no saved token + allow_interactive=True triggers login, mismatch detected")
print("=" * 70)
def fake_login_via_browser_wrong_character():
    # Simulates logging in as a DIFFERENT character (444) than the one
    # requested (999) -- e.g. picked the wrong character in the browser.
    tok = fake_token(444)
    auth.save_token(444, tok)
    return 444, tok
auth.login_via_browser = fake_login_via_browser_wrong_character
try:
    auth.get_token(999, allow_interactive=True)
    assert False, "should have raised on character mismatch"
except RuntimeError as e:
    assert "999" in str(e) and "444" in str(e), e
    print(f"OK: mismatch correctly rejected -- {e}")
# The wrong-but-real character's token should still have been saved
# safely under ITS OWN correct slot, not lost or misfiled.
assert auth.load_token(444)["access_token"] == "444"
print("OK: character 444's token is still safely saved under its own id despite the mismatch")

print("=" * 70)
print("get_token: no saved token + allow_interactive=True, correct character logs in")
print("=" * 70)
def fake_login_via_browser_right_character():
    tok = fake_token(999)
    auth.save_token(999, tok)
    return 999, tok
auth.login_via_browser = fake_login_via_browser_right_character
result = auth.get_token(999, allow_interactive=True)
assert result["access_token"] == "999"
print("OK")

print()
print("ALL CASES PASSED")
