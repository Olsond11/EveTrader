"""
The two things that have to be true before a build goes to anyone else.

The maintainer, 2026-12-11, on packaging: can a distributed app share one EVE
application ID, or does each user need their own?

CCP's SSO docs say "The Client ID is public and can be shared, but the
secret must be kept private", and describe the PKCE flow this app uses as
aimed at desktop apps that cannot keep a secret. So shipping a default ID
is legitimate. But the registration behind it belongs to whoever built
the binary, and CCP "may immediately and without notice disable the
Application's access", so a user has to be able to supply their own
without a rebuild. Hence a fourth, settings-backed source that outranks
the other three.

THE USER-AGENT HALF IS THE ONE THAT WAS ACTUALLY BROKEN. ESI's
best-practices page asks every caller to identify itself and says not
doing so "can lead to your app being banned". esi_client.get_headers --
the function every authenticated call in that file goes through, 21 of
them, carrying the wallet, orders, blueprints, assets, contracts and LP
store -- sent no User-Agent at all, and 13 more unauthenticated sites in
the same file sent no headers whatsoever. Two other modules had each
noticed and fixed it for their own traffic with their own copy of the
string, giving this app three different answers to "who is this". Case 1
is that there is now one.

NOT ASSERTED: that any particular ID or contact is correct. These are
configuration; the test is that the plumbing carries whatever is set, and
that nothing personal is baked into a published file.
"""
import os
import sys
import tempfile

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import app_identity
import auth

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"   OK  {label}")
    else:
        print(f"   FAIL {label}")
        if detail:
            print(f"        {detail}")
        failures.append(label)


def reset():
    """
    Back to a clean slate between cases.

    Clears auth.CLIENT_ID too, not just the stored setting and the
    environment. It is a module global resolved once at import, so a case
    that monkeypatches it leaks into every later case -- which is exactly
    what happened while writing this: case 6 patched it, and case 8 then
    found a Settings page that reported an ID configured when the test
    thought it had cleared everything. The page was right and the fixture
    was wrong, which is the more dangerous way round.
    """
    db.delete_setting(app_identity.CONTACT_SETTING_KEY)
    db.delete_setting(auth.CLIENT_ID_SETTING_KEY)
    app_identity.invalidate()
    os.environ.pop("ESI_CLIENT_ID", None)
    auth.CLIENT_ID = ""


print("=" * 72)
print("1. ONE User-Agent definition, and it reaches every ESI caller")
print("=" * 72)
reset()
import esi_client
import market_universe
import sde_import

ua = app_identity.user_agent()
check("the app identifies itself by name and version",
      ua.startswith(f"{app_identity.APP_NAME}/{app_identity.APP_VERSION}"),
      f"got {ua!r}")

auth_headers = esi_client.get_headers({"access_token": "token"})
check("esi_client.get_headers now sends a User-Agent",
      auth_headers.get("User-Agent") == ua,
      f"got {auth_headers!r}. This is the function all 21 authenticated request sites in "
      "esi_client.py go through; until 2026-12-11 it returned Authorization alone and every "
      "one of them went out as plain python-requests")
check("and it still sends the Authorization it always did",
      auth_headers.get("Authorization") == "Bearer token",
      f"got {auth_headers!r} -- adding the User-Agent must not have displaced the token")

check("market_universe uses the same string, not its own copy",
      market_universe._esi_request_headers().get("User-Agent") == ua,
      f"got {market_universe._esi_request_headers()!r}")
check("sde_import uses the same string too",
      sde_import._request_headers().get("User-Agent") == ua,
      f"got {sde_import._request_headers()!r}")
# The literal both modules used to carry. It said "local use only", which
# was true while this ran on one machine and wrong the moment a build
# could be handed over.
OLD_USER_AGENT = "eve-trader-arbitrage-tool (contact: local use only)"
import ast as _ast
for mod_name, path in [("market_universe", "market_universe.py"),
                       ("sde_import", "sde_import.py"),
                       ("esi_client", "esi_client.py")]:
    src = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), path),
               encoding="utf-8").read()
    # Matched with ast on EXACT string equality, not by searching the text.
    # Both modules keep a note explaining what the old literal said and why
    # it was wrong, and a substring search flags that prose -- which is how
    # the first version of this assertion failed on a comment. A docstring
    # mentioning the literal is a longer string than the literal, so exact
    # equality separates "explains the history" from "still sends it".
    live = [n.lineno for n in _ast.walk(_ast.parse(src))
            if isinstance(n, _ast.Constant) and n.value == OLD_USER_AGENT]
    check(f"{mod_name} no longer sends the old hardcoded User-Agent",
          not live,
          f"still present as a value at line(s) {live}")

print("=" * 72)
print("2. No ESI request goes out unidentified")
print("=" * 72)
# A GUARD, not a one-off fix. The 13 header-less sites in esi_client.py
# were each individually harmless-looking; what made them a problem was
# that nothing stopped the next one being added the same way.
import ast
project = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
unidentified = []
# lp_store is in here because it calls Fuzzwork rather than ESI, and the
# courtesy is the same: that site is one person hosting data as a favour,
# and an unidentified scraper is the first thing anyone blocks.
for path in ("esi_client.py", "market_universe.py", "sde_import.py", "lp_store.py"):
    tree = ast.parse(open(os.path.join(project, path), encoding="utf-8").read())
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        is_requests = (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name)
                       and f.value.id == "requests" and f.attr in ("get", "post"))
        is_session = (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name)
                      and f.value.id == "aiohttp" and f.attr == "ClientSession")
        if not (is_requests or is_session):
            continue
        if not any(k.arg == "headers" for k in node.keywords):
            unidentified.append(f"{path}:{node.lineno}")
check("every requests/aiohttp call site in the ESI modules passes headers",
      not unidentified,
      "these would go out as python-requests/aiohttp defaults: " + ", ".join(unidentified))

print("=" * 72)
print("3. The contact is configuration, and takes effect without a restart")
print("=" * 72)
reset()
before = app_identity.user_agent()
check("with no contact set, the User-Agent carries no empty parentheses",
      "contact:" not in before and "()" not in before,
      f"got {before!r} -- an empty '(contact: )' makes the header look broken")

db.set_setting(app_identity.CONTACT_SETTING_KEY, "someone@example.com")
app_identity.invalidate()
after = app_identity.user_agent()
check("a stored contact appears in the User-Agent",
      "contact: someone@example.com" in after, f"got {after!r}")
check("and the app name and version are still there",
      after.startswith(f"{app_identity.APP_NAME}/{app_identity.APP_VERSION}"), f"got {after!r}")
check("the change reaches esi_client, not just app_identity",
      esi_client.get_headers({"access_token": "t"})["User-Agent"] == after,
      "every caller has to see the new value, or the setting is cosmetic")

# The memoisation is what makes this cheap enough to call per request; the
# invalidation is what stops it becoming a restart-only setting.
db.set_setting(app_identity.CONTACT_SETTING_KEY, "other@example.com")
check("without invalidate(), the cached value is kept (so this is not a DB read per request)",
      app_identity.user_agent() == after,
      f"got {app_identity.user_agent()!r} -- if this changed, every ESI request is now "
      "paying for a database lookup to build a header")
app_identity.invalidate()
check("and invalidate() picks the new one up",
      "contact: other@example.com" in app_identity.user_agent(),
      f"got {app_identity.user_agent()!r}")

print("=" * 72)
print("4. Client ID: four sources, in the documented order")
print("=" * 72)
reset()
auth.CLIENT_ID = auth._resolve_client_id()
value, source = auth.effective_client_id_source()
check("with nothing else set, the baked-in default is used",
      value == auth.DEFAULT_CLIENT_ID.strip() and "built-in" in source,
      f"got {value!r} from {source!r}. This IS the zero-setup promise: install, log in, done.")

# The no-ID path still has to work, because a fork or a rebuild with the
# default cleared is a real state -- and it is the state every build was
# in until 2026-12-11. Simulated by blanking the default rather than
# asserting it is empty, which is what this used to do before an ID was
# deliberately shipped.
saved_default = auth.DEFAULT_CLIENT_ID
auth.DEFAULT_CLIENT_ID = ""
auth.CLIENT_ID = ""
try:
    check("with nothing set anywhere, the source is reported as 'nothing'",
          auth.effective_client_id_source() == ("", "nothing"),
          f"got {auth.effective_client_id_source()!r}")

    try:
        auth.require_client_id()
        refusal = None
    except RuntimeError as exc:
        refusal = str(exc)
finally:
    auth.DEFAULT_CLIENT_ID = saved_default
    auth.CLIENT_ID = auth._resolve_client_id()
check("require_client_id refuses rather than returning an empty ID",
      refusal is not None,
      "returning \"\" would build a malformed SSO URL and fail at EVE's end instead of here")
check("and its message names the Settings page first, as the easiest fix",
      refusal is not None and "Settings" in refusal
      and refusal.index("Settings") < refusal.index("ESI_CLIENT_ID"),
      f"got {refusal!r}. This text is rendered straight onto the characters page as "
      "\"Login failed: ...\", so it is the actual user-facing error -- and for someone who "
      "just installed a build, editing a .env is not the easiest of the four fixes")
check("the message also names the callback URL and the scope requirement",
      refusal is not None and auth.REDIRECT_URI in refusal and "invalid_scope" in refusal,
      f"got {refusal!r} -- those are the two ways a login fails with no useful error")

print("=" * 72)
print("5. The stored ID outranks the environment, and clearing it releases")
print("=" * 72)
reset()
auth.CLIENT_ID = auth._resolve_client_id()
os.environ["ESI_CLIENT_ID"] = "from-environment"
auth.CLIENT_ID = auth._resolve_client_id()
value, source = auth.effective_client_id_source()
check("with only the environment set, that is what is used",
      value == "from-environment", f"got {value!r} from {source!r}")

auth.set_client_id("from-settings")
value, source = auth.effective_client_id_source()
check("a stored ID wins over the environment",
      value == "from-settings", f"got {value!r} from {source!r}")
check("and the reported source says so in words a user can act on",
      "settings" in source.lower(),
      f"got {source!r} -- this string is printed on the Settings page, and it is the whole "
      "defence against 'I changed it and nothing happened'")
check("require_client_id resolves to the stored one at call time",
      auth.require_client_id() == "from-settings",
      f"got {auth.require_client_id()!r} -- resolving at import would mean a restart")

auth.set_client_id("   ")
value, source = auth.effective_client_id_source()
check("clearing the box falls back rather than pinning an empty override",
      value == "from-environment",
      f"got {value!r} from {source!r}. Storing \"\" would read as 'no ID configured' no matter "
      "how the environment is set, which is why set_client_id deletes instead")
check("and the row is really gone, not stored empty",
      db.get_setting(auth.CLIENT_ID_SETTING_KEY, None) is None,
      f"got {db.get_setting(auth.CLIENT_ID_SETTING_KEY, None)!r}")

print("=" * 72)
print("6. Monkeypatching auth.CLIENT_ID still works")
print("=" * 72)
# test_auth_pkce_migration.py sets auth.CLIENT_ID directly. The new
# per-call resolution must not have broken that.
reset()
auth.CLIENT_ID = "patched-by-a-test"
check("effective_client_id falls back to the module global",
      auth.effective_client_id() == "patched-by-a-test",
      f"got {auth.effective_client_id()!r}")
check("and require_client_id returns it",
      auth.require_client_id() == "patched-by-a-test",
      f"got {auth.require_client_id()!r}")

print("=" * 72)
print("7. Nothing personal is baked into a published file")
print("=" * 72)
# app_identity.py and auth.py are both published to a public repository by
# publish.py. An email address hardcoded in either is an address scraped
# off GitHub, which is why the contact is configuration rather than a
# constant.
import re
for path in ("app_identity.py", "auth.py"):
    src = open(os.path.join(project, path), encoding="utf-8").read()
    live = []
    for ln in src.splitlines():
        if ln.lstrip().startswith("#") or '"""' in ln:
            continue
        for addr in re.findall(r"[\w.+-]+@[\w-]+\.[\w.]+", ln):
            if addr.endswith("example.com"):
                continue    # placeholder, deliberate
            live.append(f"{path}: {addr}")
    check(f"{path} hardcodes no real contact address", not live, f"found {live}")
check("the shipped default contact is empty",
      app_identity.DEFAULT_CONTACT.strip() == "",
      f"got {app_identity.DEFAULT_CONTACT!r} -- fine for a private build, but this file is "
      "published, so the checked-in value must be blank")
# THIS ASSERTION INVERTED ON 2026-12-11. It used to require
# DEFAULT_CLIENT_ID to be EMPTY, so an ID could not be baked in by
# accident. Baking one is now the deliberate decision -- the maintainer: "I don't
# want users to have to do all of that. They should just be able to
# install and log into their characters" -- so the risk ran the other
# way: a build shipping without an ID fails at the login button on every
# install, and fails for a reason the user cannot do anything about.
#
# An application ID is NOT a secret (EVE's SSO docs: "The Client ID is
# public and can be shared"), and this app's PKCE flow has no secret at
# all, so there is nothing here for the no-personal-data check above to
# object to. The contact field is the one that must stay empty, and it is
# asserted separately.
check("a packaged build ships an application ID, so a fresh install can log in",
      auth.DEFAULT_CLIENT_ID.strip() != "",
      "DEFAULT_CLIENT_ID is empty. Every install would hit "
      "\"No EVE SSO application ID is configured\" at the login button, and the user has no "
      "way to fix it short of registering their own application and ticking "
      f"{len(auth.SCOPES)} scopes correctly")
check("and it is a real value rather than a placeholder",
      auth.DEFAULT_CLIENT_ID.strip().lower() not in {"none", "todo", "changeme", "xxx"}
      and len(auth.DEFAULT_CLIENT_ID.strip()) >= 16,
      f"got something {len(auth.DEFAULT_CLIENT_ID.strip())} characters long -- a placeholder "
      "left in by mistake fails exactly like an empty one, but looks configured")

print("=" * 72)
print("8. The Settings page shows and saves both, end to end")
print("=" * 72)
reset()
sys.path.insert(0, project)
import app as flaskapp
client = flaskapp.app.test_client()

page = client.get("/settings").get_data(as_text=True)
check("the panel is on the page", "EVE application (ESI)" in page)
check("it warns when no ID is configured anywhere",
      "No application ID is configured anywhere" in page,
      "a fresh install's first failure is a login that cannot work; saying so up front is "
      "cheaper than letting them find out at the login button")
check("it states the callback URL that has to match the registration",
      auth.REDIRECT_URI in page,
      "a mismatched callback is one of the two ways a login fails silently")
check("it states how many scopes must be enabled",
      str(len(auth.SCOPES)) in page and "invalid_scope" in page,
      "the other silent failure: a missing scope means EVE never redirects back")
check("it shows the User-Agent currently being sent",
      app_identity.user_agent() in page)

resp = client.post("/settings/esi_identity",
                   data={"esi_client_id": "typed-in-the-ui",
                         "esi_contact": "someone@example.com"})
check("saving redirects rather than erroring", resp.status_code in (302, 303),
      f"status {resp.status_code}")
check("the ID was stored", db.get_setting(auth.CLIENT_ID_SETTING_KEY) == "typed-in-the-ui",
      f"got {db.get_setting(auth.CLIENT_ID_SETTING_KEY)!r}")
check("the contact was stored and the User-Agent rebuilt",
      "contact: someone@example.com" in app_identity.user_agent(),
      f"got {app_identity.user_agent()!r} -- the route has to invalidate the cache, or the "
      "new contact waits for a restart")

page = client.get("/settings").get_data(as_text=True)
check("the page now reports the settings source as the winner",
      "this settings page" in page,
      "more than one source can hold a value at once; the page has to say which one won")

resp = client.post("/settings/esi_identity", data={"esi_client_id": "", "esi_contact": ""})
check("clearing both removes them rather than storing blanks",
      db.get_setting(auth.CLIENT_ID_SETTING_KEY, None) is None
      and db.get_setting(app_identity.CONTACT_SETTING_KEY, None) is None,
      f"id={db.get_setting(auth.CLIENT_ID_SETTING_KEY, None)!r} "
      f"contact={db.get_setting(app_identity.CONTACT_SETTING_KEY, None)!r}")

print()
if failures:
    print(f"{len(failures)} FAILED:")
    for f in failures:
        print(f"  - {f}")
    sys.exit(1)
print("All app-identity and client-ID checks passed.")
