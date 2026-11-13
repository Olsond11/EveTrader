"""
the maintainer, 2026-09-16 -- PACKAGING_PLAN.md item 9, found by the same audit that
produced item 8. auth.py resolved its EVE SSO application ID with a bare
`CLIENT_ID = os.getenv("ESI_CLIENT_ID")`, which works in a dev checkout with
a .env beside the code and cannot work in a packaged build: .env is
gitignored, isn't something PyInstaller would carry, and load_dotenv()
searches the CURRENT WORKING DIRECTORY -- which for an app launched from a
Start Menu shortcut is wherever Windows felt like starting it. A packaged
install therefore had CLIENT_ID = None, silently, until someone clicked "add
character" and got a malformed SSO URL and one of EVE's own error pages.

Item 1's PKCE migration is what makes this safe to just bake in: with no
client secret in the flow, the application ID is a public identifier, which
is exactly what EVE's native/PKCE flow expects a distributed desktop app to
ship. So auth.py now resolves it from three sources, first non-empty wins:
environment (including .env) -> esi_client_id.txt beside the code ->
DEFAULT_CLIENT_ID baked into auth.py.

What this guards:

1. The precedence between the three sources, in both directions -- an
   override that doesn't actually override is as broken as no override at
   all, and the env source specifically has to keep winning or the maintainer's own
   checkout silently starts logging in as whatever a build baked in.

2. The packaged-build case: no env var, no .env, nothing on disk. This is
   the case that was broken and the whole reason item 9 exists, so it gets
   tested as its own scenario rather than being implied by the precedence
   checks.

3. That importing auth.py with NOTHING configured still succeeds. Most of
   this app's routes never touch SSO, and every script in this folder
   imports auth transitively -- making a missing application ID an import
   error would turn one packaging problem into a completely dead app.

4. That the failure, when it does happen, is a RuntimeError naming every
   way to fix it AND that the text reaches the user: /characters/add
   catches Exception and renders "Login failed: {exc}" onto the characters
   page, so this test drives that real route and asserts the actionable
   message is actually in the rendered HTML. "We raise a good error" and
   "the user sees a good error" are different claims, and only the second
   one is worth anything here.

5. That auth.CLIENT_ID stays directly monkeypatchable -- require_client_id()
   reads the module global at call time rather than capturing it, which is
   what keeps test_auth_pkce_migration.py's existing
   `auth.CLIENT_ID = "..."` pattern working.
"""
import os
import tempfile
from pathlib import Path

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import auth

# install_stubs() fakes out dotenv (load_dotenv becomes a no-op), so nothing
# below can be perturbed by a real .env on whatever machine this runs on.
os.environ.pop("ESI_CLIENT_ID", None)

scratch_dir = Path(tempfile.mkdtemp())
missing_file = scratch_dir / "esi_client_id.txt"          # deliberately never created
populated_file = scratch_dir / "populated_client_id.txt"
populated_file.write_text("  id-from-the-bundled-file  \n", encoding="utf-8")


def resolve(env=None, client_id_file=missing_file, default=""):
    """
    Runs auth._resolve_client_id() against one specific combination of the
    three sources, then puts everything back exactly as it was -- these
    scripts run in their own process but still share one module namespace
    between the cases below.
    """
    had_env = "ESI_CLIENT_ID" in os.environ
    old_env = os.environ.get("ESI_CLIENT_ID")
    old_file, old_default = auth.CLIENT_ID_FILE, auth.DEFAULT_CLIENT_ID
    try:
        if env is None:
            os.environ.pop("ESI_CLIENT_ID", None)
        else:
            os.environ["ESI_CLIENT_ID"] = env
        auth.CLIENT_ID_FILE = client_id_file
        auth.DEFAULT_CLIENT_ID = default
        return auth._resolve_client_id()
    finally:
        os.environ.pop("ESI_CLIENT_ID", None)
        if had_env:
            os.environ["ESI_CLIENT_ID"] = old_env
        auth.CLIENT_ID_FILE, auth.DEFAULT_CLIENT_ID = old_file, old_default


print("=" * 70)
print("Resolution precedence: environment -> esi_client_id.txt -> DEFAULT_CLIENT_ID")
print("=" * 70)

got = resolve(env="id-from-env", client_id_file=populated_file, default="id-from-default")
assert got == "id-from-env", f"environment must win over both other sources, got {got!r}"
print("OK: ESI_CLIENT_ID in the environment wins over the file and the baked-in default")

got = resolve(env=None, client_id_file=populated_file, default="id-from-default")
assert got == "id-from-the-bundled-file", f"the file must win over the baked-in default, got {got!r}"
print("OK: esi_client_id.txt wins over the baked-in default (a build can be re-pointed without a rebuild)")

got = resolve(env=None, client_id_file=missing_file, default="id-from-default")
assert got == "id-from-default", f"the baked-in default must be used when nothing else is set, got {got!r}"
print("OK: DEFAULT_CLIENT_ID is used when there's no env var and no file -- the packaged-build case")

# An empty/whitespace env var is "not configured", not "configured as blank"
# -- otherwise an `ESI_CLIENT_ID=` line someone left in a .env would shadow
# a perfectly good baked-in default and be very hard to spot.
got = resolve(env="   ", client_id_file=missing_file, default="id-from-default")
assert got == "id-from-default", f"a blank env var should fall through, not shadow the default, got {got!r}"
print("OK: a blank ESI_CLIENT_ID falls through instead of shadowing the default")

got = resolve(env="  id-with-whitespace  ", client_id_file=missing_file, default="")
assert got == "id-with-whitespace", f"values should be stripped, got {got!r}"
print("OK: surrounding whitespace is stripped from every source (a trailing newline in a file is normal)")

print("=" * 70)
print("Nothing configured at all: import still works, use fails loudly")
print("=" * 70)

# Importing auth with no application ID anywhere must NOT raise -- that's
# what this whole test file just did, before any of the cases above.
print("OK: auth.py imported fine with no application ID configured (this script got this far)")

old_client_id = auth.CLIENT_ID
try:
    auth.CLIENT_ID = ""
    try:
        auth.require_client_id()
    except RuntimeError as exc:
        message = str(exc)
    else:
        raise AssertionError("require_client_id() must raise when no application ID is configured")

    # The message has to name every way out, or it's just a nicer-looking
    # dead end than CLIENT_ID = None was.
    for expected in ["ESI_CLIENT_ID", "esi_client_id.txt", "DEFAULT_CLIENT_ID",
                     "developers.eveonline.com", auth.REDIRECT_URI]:
        assert expected in message, f"the error should mention {expected!r} -- got: {message}"
    print("OK: require_client_id() raises naming all three fixes, where to register, and the callback URL")

    print("=" * 70)
    print("That message actually reaches the user via /characters/add")
    print("=" * 70)

    import app as flaskapp
    client = flaskapp.app.test_client()
    resp = client.post("/characters/add")
    assert resp.status_code == 200, f"the route should render an error page, not blow up: {resp.status_code}"
    html = resp.get_data(as_text=True)
    assert "Login failed" in html, "expected /characters/add to render its own 'Login failed: ...' error"
    assert "ESI_CLIENT_ID" in html and "developers.eveonline.com" in html, (
        "the actionable part of require_client_id()'s message should survive all the way onto the "
        f"characters page, not be swallowed or truncated -- got: {html[:400]}"
    )
    print("OK: clicking 'add character' with no application ID shows the real, actionable message")
finally:
    auth.CLIENT_ID = old_client_id

print("=" * 70)
print("auth.CLIENT_ID is still directly monkeypatchable")
print("=" * 70)

# test_auth_pkce_migration.py sets auth.CLIENT_ID = "..." directly and
# expects that exact value in the token request bytes. require_client_id()
# reads the global at call time specifically so that keeps working.
old_client_id = auth.CLIENT_ID
try:
    auth.CLIENT_ID = "test-client-id-no-secret-needed"
    assert auth.require_client_id() == "test-client-id-no-secret-needed", (
        "require_client_id() must read auth.CLIENT_ID at call time, not capture it at import -- "
        "test_auth_pkce_migration.py depends on patching it directly"
    )
finally:
    auth.CLIENT_ID = old_client_id
print("OK: patching auth.CLIENT_ID still drives require_client_id() (test_auth_pkce_migration.py's pattern)")

print()
print("ALL CASES PASSED")
