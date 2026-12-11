"""
--find-hub actually runs.

WHAT WENT WRONG. The first version of find_hub used esi_client without
importing it, and this was shipped. The function was never executed by
anything -- the hub-definition test checked the dicts it feeds, not the
lookup itself -- so a plain NameError reached the maintainer:

    Couldn't resolve 'Intaki': name 'esi_client' is not defined

Two mistakes, and the second is the one worth a test. A missing import
is trivial. But the function wrapped the call in `except Exception`, so
the NameError was caught and reported as a failure to resolve the name
-- a programming error wearing the costume of a lookup failure. I had
criticised exactly this pattern in price_materials earlier the same
week, where a broad except hid a NameError in a test fixture and made it
look like a missing market price, and then wrote it myself.

So the excepts are narrowed to requests.RequestException, and this file
EXECUTES the function with ESI stubbed. A diagnostic with no test that
runs it is a diagnostic nobody has run.
"""
import io
import contextlib

import test_support
test_support.install_stubs()

import esi_client
import requests
import diagnose_blueprint as diag

INTAKI_SYSTEM = 30005006
PLACID_REGION = 10000048
STATION_A, STATION_B = 60014704, 60014707


def run(*args):
    """Capture what the diagnostic prints."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        diag.find_hub(*args)
    return buf.getvalue()


print("=" * 72)
print("1. A system resolves to all three ids")
print("=" * 72)
esi_client.resolve_universe_ids = lambda names: {
    "systems": [{"id": INTAKI_SYSTEM, "name": "Intaki"}]}
esi_client.fetch_universe_system = lambda sid: {
    "name": "Intaki", "constellation_id": 20000741, "security_status": 0.27,
    "stations": [STATION_A, STATION_B]}
esi_client.fetch_universe_constellation = lambda cid: {
    "name": "Intaki", "region_id": PLACID_REGION}
_STATION_NAMES = {
    STATION_A: "Intaki Prime - Federation Navy Anchorage",
    STATION_B: "Intaki V - Moon 5 - Nugoeihuvi Corporation Development Studio",
}
esi_client.fetch_universe_station = lambda sid: {"name": _STATION_NAMES[sid]}

out = run("Intaki")
assert "name 'esi_client' is not defined" not in out, out
assert str(INTAKI_SYSTEM) in out, out
assert str(PLACID_REGION) in out, out
print(f"   system {INTAKI_SYSTEM} and region {PLACID_REGION} both reported")

# EVERY station is listed, not one picked. Which station is "the hub" is
# a judgement, and several systems have more than one.
for station_id, name in _STATION_NAMES.items():
    assert str(station_id) in out, f"{station_id} missing from:\n{out}"
    assert name in out, f"{name!r} missing from:\n{out}"
print(f"   both stations listed with names, nothing auto-chosen")

# The output has to be copy-pasteable into the one place a hub is defined.
assert "TRADE_HUB_IDS" in out, out
assert '"region": 10000048' in out, out
print("   prints a TRADE_HUB_IDS line ready to paste")

print("=" * 72)
print("2. A genuine bug is NOT disguised as a lookup failure")
print("=" * 72)
# THE ACTUAL REGRESSION. With `except Exception`, any programming error
# inside the call was reported as "couldn't resolve that name", which
# sent the maintainer looking at his spelling instead of at my code.
def _broken(names):
    raise NameError("name 'esi_client' is not defined")


esi_client.resolve_universe_ids = _broken
try:
    out = run("Intaki")
except NameError:
    print("   a NameError propagates instead of being reported as 'couldn't "
          "resolve'")
else:
    raise AssertionError(
        "a NameError was swallowed and reported as output:\n" + out
        + "\nA broad except here turns my bug into what looks like the "
        "user's typo.")

print("=" * 72)
print("3. A real network failure IS reported, not raised")
print("=" * 72)
# The narrowing must not go so far that an unreachable ESI dumps a
# traceback: that one is not the user's problem to debug.
def _offline(names):
    raise requests.ConnectionError("no route to host")


esi_client.resolve_universe_ids = _offline
out = run("Intaki")
assert "Couldn't reach ESI" in out, out
assert "no route to host" in out, out
print(f"   {out.strip().splitlines()[0]}")

print("=" * 72)
print("4. An unknown name says so, and says what kind of name is wanted")
print("=" * 72)
esi_client.resolve_universe_ids = lambda names: {}
out = run("Nowhere At All")
assert "no solar system" in out, out
print(f"   {out.strip().splitlines()[0]}")

# A name that matches something OTHER than a system is a likely mistake
# -- naming the station instead of the system -- so it is called out.
esi_client.resolve_universe_ids = lambda names: {
    "stations": [{"id": STATION_A, "name": "Intaki Prime - Federation Navy Anchorage"}]}
out = run("Intaki Prime - Federation Navy Anchorage")
assert "SOLAR SYSTEM" in out, out
assert "stations" in out, out
print("   a station name is reported as the wrong kind of name, with a hint")

print("=" * 72)
print("5. An ambiguous name lists the candidates instead of guessing")
print("=" * 72)
esi_client.resolve_universe_ids = lambda names: {
    "systems": [{"id": 30000001, "name": "Otela"},
                {"id": 30000002, "name": "Otelen"}]}
out = run("Otel")
assert "matches 2 systems" in out, out
assert "30000001" in out and "30000002" in out, out
print("   both candidates listed, nothing chosen")

print("=" * 72)
print("6. A system with no NPC station cannot be a hub, and says why")
print("=" * 72)
# Station trading and hub-station price filtering both need one. A
# wormhole or a bare lowsec system would otherwise produce a hub entry
# with no station id -- the dangerous half, where prices silently come
# from the whole region.
esi_client.resolve_universe_ids = lambda names: {
    "systems": [{"id": 31000001, "name": "J123456"}]}
esi_client.fetch_universe_system = lambda sid: {
    "name": "J123456", "constellation_id": 21000001, "stations": []}
esi_client.fetch_universe_constellation = lambda cid: {
    "name": "X", "region_id": 11000001}
out = run("J123456")
assert "NO NPC STATIONS" in out, out
assert "cannot be a trade hub" in out, out
print("   reported as unusable rather than offered as a hub")

print("")
print("ALL FIND HUB CASES PASSED")
