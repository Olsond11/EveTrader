"""
One message a day, and it never quietly omits a section.

The maintainer, 2026-10-30, step 4: a daily or weekly digest of expiring and stale
orders and new candidates.

The undercut alert is an interrupt -- something just happened, decide
now. Everything a slow order needs noticing for is the opposite: an
order up for three weeks, one lapsing on Thursday, a spread that opened
on an item he doesn't trade. Not urgent, easy to never see.

CASE 4 IS THE LOAD-BEARING ONE. An empty section says it is empty, and a
section that could not be built says why. A digest that silently drops
"expiring soon" during the week something expires is worse than no
digest at all, because by then it is being relied on.
"""
import tempfile
import time
from datetime import datetime, timedelta, timezone

import test_support
test_support.install_stubs()
# No ESI from the suite -- see test_support.block_location_lookups.
test_support.block_location_lookups()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA, FORGE, CHAR = 60003760, 10000002, 1001
LAPSING, OLD, FINE = 6001, 6002, 6003

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, "
             "added_at) VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
for type_id, name in [(LAPSING, "Lapsing Widget"), (OLD, "Ancient Widget"),
                      (FINE, "Healthy Widget")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))


def add_order(order_id, type_id, issued_days_ago, duration, first_seen_days_ago=None):
    issued = (datetime.now(timezone.utc) - timedelta(days=issued_days_ago)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    conn.execute(
        "INSERT INTO character_orders (order_id, type_id, is_buy_order, price, "
        "volume_remain, issued, duration, location_id, region_id) "
        "VALUES (?,?,0,1000.0,100,?,?,?,?)",
        (order_id, type_id, issued, duration, JITA, FORGE))
    if first_seen_days_ago is not None:
        # The only record of when an order really went up: ESI resets
        # `issued` on every modification (998 of 998 observed), so the
        # change log's earliest old_issued is the lower bound.
        old_issued = (datetime.now(timezone.utc)
                      - timedelta(days=first_seen_days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")
        conn.execute(
            "INSERT INTO order_change_log (order_id, type_id, detected_at, "
            "old_price, new_price, old_issued) VALUES (?,?,?,?,?,?)",
            (order_id, type_id, old_issued, 1001.0, 1000.0, old_issued))


# A 3-day order, 2 days old: about to lapse, but NOT old. The two
# sections have to be able to disagree about the same order.
add_order(7001, LAPSING, issued_days_ago=2, duration=3)
add_order(7002, OLD, issued_days_ago=1, duration=90, first_seen_days_ago=40)
add_order(7003, FINE, issued_days_ago=1, duration=90, first_seen_days_ago=2)
conn.commit()
conn.close()

import undercut_check
import report
undercut_check.get_order_book_for_check = lambda region_id, type_id: None
report.get_cost_basis_by_type = lambda: {}

import digest

print("=" * 72)
print("1. The right orders land in the right sections")
print("=" * 72)

built = digest.build_digest()
assert built["orders_seen"] == 3, built
names = lambda section: {s["name"] for s in built[section]}
assert names("expiring") == {"Lapsing Widget"}, names("expiring")
assert names("stale") == {"Ancient Widget"}, (
    "an order first seen 40 days ago is stale even though ESI says it was "
    "`issued` yesterday -- repricing resets that field", names("stale"))
assert "Healthy Widget" not in names("expiring") | names("stale")
print(f"   expiring: {names('expiring')}")
print(f"   stale   : {names('stale')} (despite `issued` saying 1 day)")
print(f"   quiet   : Healthy Widget appears in neither")

print("=" * 72)
print("2. Sections are ordered by what makes them a section")
print("=" * 72)

add_sooner = db.get_connection()
add_sooner.execute("INSERT INTO items (type_id, name) VALUES (6004, 'Sooner Widget')")
add_sooner.execute(
    "INSERT INTO character_orders (order_id, type_id, is_buy_order, price, "
    "volume_remain, issued, duration, location_id, region_id) "
    "VALUES (7004, 6004, 0, 1000.0, 100, ?, 3, ?, ?)",
    ((datetime.now(timezone.utc) - timedelta(days=2.8)).strftime("%Y-%m-%dT%H:%M:%SZ"),
     JITA, FORGE))
add_sooner.commit()
add_sooner.close()

built = digest.build_digest()
assert [s["name"] for s in built["expiring"]][0] == "Sooner Widget", (
    "soonest first -- the one lapsing in hours is the one to read first",
    [(s["name"], s["days_left"]) for s in built["expiring"]])
print("   expiring is soonest-first")

print("=" * 72)
print("3. It reads as a message")
print("=" * 72)

text = digest.format_digest(built, period="Daily")
assert "**Daily order digest**" in text
assert "Expiring soon" in text and "Sooner Widget" in text
assert "Standing a long time" in text and "Ancient Widget" in text
assert "up at least" in text, (
    "the age has to be hedged -- it is a lower bound, and printing it bare "
    "quotes an estimate as a fact", text)
print("   " + text.replace("\n", "\n   ")[:700])

print("=" * 72)
print("4. Empty is stated; broken is named; neither is silence")
print("=" * 72)

empty = {"expiring": [], "stale": [], "underwater": [], "candidates": [],
         "errors": [], "orders_seen": 0, "candidates_checked": None}
text = digest.format_digest(empty)
assert "Expiring soon" in text and "nothing lapsing" in text, text
assert "Standing a long time" in text and "nothing up longer" in text, (
    "an empty section still has to appear -- a heading that vanishes when "
    "there is nothing to say is indistinguishable from one that vanished "
    "because the code broke", text)
print("   empty sections still print, and say they are empty")

broken = dict(empty, errors=["could not read your orders: RuntimeError: no token"])
text = digest.format_digest(broken)
assert "Could not build a section" in text and "no token" in text, text
print("   a section that failed names the reason")

# And a real failure has to become an error line, not an empty digest.
def boom():
    raise RuntimeError("ESI is down")
undercut_check.get_order_statuses = boom
failed = digest.build_digest()
assert failed["errors"] and "ESI is down" in failed["errors"][0], failed
assert "Could not build a section" in digest.format_digest(failed)
print("   an order fetch that raises reports, rather than digesting nothing")

print("=" * 72)
print("5. Discord's length limit cannot silently eat the message")
print("=" * 72)

posted = {}
undercut_check.requests = type("R", (), {
    "post": staticmethod(lambda url, json, **kw: posted.update(json) or type(
        "Resp", (), {"status_code": 204, "text": ""})())})()
undercut_check.DISCORD_WEBHOOK_URL = "https://example.invalid/hook"

undercut_check.post_to_discord("line\n" * 2000)
sent = posted["content"]
assert len(sent) <= undercut_check.DISCORD_MAX_CHARS + 120, len(sent)
assert "trimmed" in sent, (
    "Discord REFUSES an over-long message rather than truncating it, so an "
    "untrimmed digest does not arrive at all -- and nothing would say so",
    sent[-200:])
print(f"   a 10,000-character digest arrives trimmed at {len(sent)} chars, and says so")

print("=" * 72)
print("6. Running the digest must not start the app's background watchers")
print("=" * 72)

# This is a one-shot script meant for a scheduler. It used to find the
# default hub via app.get_default_hub(), and importing app starts the
# watchers -- app._START_BACKGROUND_WATCHERS is deliberately true when
# the module is merely imported rather than run. So `python digest.py`
# was quietly starting the alert watcher (which sweeps every hub pair
# against ESI every five minutes) and the character-data watcher, in a
# process whose entire job is to print one message.
import subprocess
import sys as _sys

# The lookup is LAZY, so a bare `import digest` never reached app
# either way -- the probe has to call the function that resolves the
# hub, which is what `digest.py --candidates` does when no hub is named.
probe = (
    "import sys; sys.path.insert(0, 'regression_tests');\n"
    "import test_support; test_support.install_stubs();\n"
    "import digest;\n"
    "digest._default_hub();\n"
    "import threading;\n"
    "print('APP', 'app' in sys.modules, 'THREADS', threading.active_count())\n"
)
result = subprocess.run([_sys.executable, "-c", probe], capture_output=True,
                        text=True, cwd="..")
assert "APP False" in result.stdout, (
    "importing digest must not import app -- that import has side effects, "
    "and a scheduled digest has no business starting a watcher",
    result.stdout, result.stderr[-500:])
assert "THREADS 1" in result.stdout, (
    "and it must not leave a background thread behind", result.stdout)
print("   digest imports cleanly: no app, no watcher threads")

print()
print("ALL CASES PASSED")
