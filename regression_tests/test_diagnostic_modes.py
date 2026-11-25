"""
Every mode of diagnose_blueprint.py actually runs.

The maintainer, 2026-10-26, asked for a QA pass over the session's work. This is
what it found first: renaming a step's `jobs` key to `runs` (because it
never held a job count, and a real one had just arrived beside it) broke
`python diagnose_blueprint.py "<name>"` with a KeyError. The rename's
own grep missed it -- the line used single quotes -- and nothing failed,
because this script had no test of any kind.

That is the worst place for a silent break. The diagnostic is what he
runs when the app is telling him something he doesn't believe, so it
fails exactly when he has already lost confidence in the main screen.

A SMOKE TEST, DELIBERATELY. It asserts each mode runs and prints
something, not what the numbers are -- those are covered where they are
computed (test_restock_scope_reporting, test_job_count). What was
missing was anything at all that would notice the script had stopped
working.
"""
import contextlib
import io
import tempfile
import time

import test_support
test_support.install_stubs()

import db

scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

JITA, CHAR = 60003760, 1001
T1_BP, T2_BP, ITEM, TRIT = 4501, 4502, 4503, 34

conn = db.get_connection()
conn.execute("INSERT INTO stations (location_id, name, system_id, is_structure) "
             "VALUES (?, 'Jita IV - Moon 4', 30000142, 0)", (JITA,))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, added_at) "
             "VALUES (?, 'Pilot Alpha', 1, 1, ?)", (CHAR, time.time()))
for type_id, name in [(T1_BP, "Widget I Blueprint"), (T2_BP, "Widget II Blueprint"),
                      (ITEM, "Widget II"), (TRIT, "Tritanium")]:
    conn.execute("INSERT INTO items (type_id, name) VALUES (?, ?)", (type_id, name))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
             "product_type_id, quantity) VALUES (?, 1, ?, 1)", (T2_BP, ITEM))
conn.execute("INSERT INTO sde_blueprint_materials (blueprint_type_id, activity_id, "
             "material_type_id, quantity) VALUES (?, 1, ?, 100)", (T2_BP, TRIT))
conn.execute("INSERT INTO sde_blueprint_products (blueprint_type_id, activity_id, "
             "product_type_id, quantity, probability) VALUES (?, 8, ?, 10, 0.34)",
             (T1_BP, T2_BP))
# A T2 copy, a T1 original to invent from, a delivered job, a plan line
# and a sale -- enough that every mode has something real to print.
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
             "location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (9940, ?, ?, ?, -2, 10, 20, 5)", (CHAR, T2_BP, JITA))
conn.execute("INSERT INTO character_blueprints (item_id, character_id, type_id, "
             "location_id, quantity, material_efficiency, time_efficiency, runs) "
             "VALUES (9941, ?, ?, ?, -1, 0, 0, -1)", (CHAR, T1_BP, JITA))
conn.execute("INSERT INTO character_industry_jobs (job_id, character_id, activity_id, "
             "blueprint_type_id, blueprint_id, product_type_id, runs, status, "
             "start_date, end_date, facility_id, cost) "
             "VALUES (99001, ?, 1, ?, 9940, ?, 2, 'delivered', "
             "'2026-09-01T00:00:00Z', '2026-09-02T00:00:00Z', ?, 10.0)",
             (CHAR, T2_BP, ITEM, JITA))
conn.execute("INSERT INTO build_plan_items (product_type_id, target_quantity, created_at) "
             "VALUES (?, 10, ?)", (ITEM, time.time()))
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
             "unit_price, is_buy, location_id) "
             "VALUES (1, '2026-10-20T00:00:00Z', ?, 5, 1000.0, 0, ?)", (ITEM, JITA))
conn.execute("INSERT INTO transactions (transaction_id, date, type_id, quantity, "
             "unit_price, is_buy, location_id) "
             "VALUES (2, '2026-10-19T00:00:00Z', ?, 5, 500.0, 1, ?)", (ITEM, JITA))
conn.execute("INSERT INTO flips (type_id, buy_transaction_id, sell_transaction_id, "
             "quantity, gross_profit, fees_total, net_profit, closed_date) "
             "VALUES (?, 2, 1, 5, 2500.0, 0.0, 2500.0, '2026-10-20T00:00:00Z')", (ITEM,))
conn.commit()
conn.close()

import diagnose_blueprint as diag

# THE SUITE MUST NOT TOUCH THE NETWORK. --lots reaches
# manufactured_lots, whose cost-basis sanity gate calls
# industry_calculator.get_adjusted_prices() -- a real ESI request to
# /markets/prices/.
#
# This leak predates today and hid for weeks because that helper caches
# to disk: on any machine that had run the app for real the cache was
# warm and no request went out, so the network scan came back clean. It
# only appears on a cold cache, which is exactly the state a fresh
# checkout or a CI box is in. A test that passes only because of
# leftover local state is not passing.
test_support.block_market_prices()

# --standing reaches the live hub order book, which no test may do. The
# screen itself is covered by test_standing_order_discovery; what is
# being smoke-tested here is that the MODE still runs and still prints
# both halves of its output -- the half that was the whole reason for
# adding it is the distribution, and a diagnostic that quietly stops
# printing it would leave the thresholds unexaminable.
import market_history
import standing_orders
import station_trading

# --standing syncs market history for real, which is right in the maintainer's
# terminal and forbidden here: the suite must never touch ESI (the
# no-network rule, 2026-10-30). Stubbed rather than relying on the
# best-effort try/except inside the finder -- a call that fails is
# still a call, and six of them is also what turned this file from
# half a second into a two-minute timeout.
market_history.ensure_history_synced = lambda region_id, type_id, force=False: None

JITA_REGION = 10000002
station_trading._verify_hub_station = lambda hub_name: None
station_trading.HUB_STATIONS = dict(station_trading.HUB_STATIONS, Jita=JITA)
station_trading.get_or_build_full_hub_caches = lambda force_refresh=False: {"Jita": None}
station_trading._station_orders = lambda hub_cache, location_id: {
    ITEM: {"buy": [{"price": 100.0, "location_id": JITA}] * 3,
           "sell": [{"price": 130.0, "location_id": JITA}] * 3},
}
station_trading._add_item_names = lambda rows: [
    r.update({"name": "Widget II"}) for r in rows]
import arbitrage_calculator
arbitrage_calculator.get_effective_fee_components = lambda: (0.075, 0.025, "test")

_hist_conn = db.get_connection()
for _day in range(30):
    _hist_conn.execute(
        "INSERT INTO market_history (region_id, type_id, date, average_price, "
        "highest_price, lowest_price, order_count, volume) VALUES (?,?,?,?,?,?,?,?)",
        (JITA_REGION, ITEM, f"2026-10-{_day + 1:02d}", 100.0, 105.0, 95.0, 20, 900))
_hist_conn.execute("INSERT INTO market_history_sync (region_id, type_id, fetched_at) "
                   "VALUES (?,?,?)", (JITA_REGION, ITEM, time.time()))
_hist_conn.commit()
_hist_conn.close()

# --scopes reads token FILES, so it gets a scratch token directory with
# one token whose JWT is missing exactly one scope -- the shape that
# produced the maintainer's 2026-11-01 corp-jobs 401.
import base64
import json as _json
import auth as _auth

_token_dir = tempfile.mkdtemp()
_auth.TOKENS_DIR = __import__("pathlib").Path(_token_dir)


def _fake_jwt(scopes):
    """A JWT-shaped string: header.payload.signature, payload base64url
    with the padding stripped the way CCP sends it."""
    def seg(obj):
        raw = base64.urlsafe_b64encode(_json.dumps(obj).encode()).decode()
        return raw.rstrip("=")
    return f"{seg({'alg': 'RS256'})}.{seg({'scp': scopes})}.signature"


JOBS_SCOPE = "esi-industry.read_corporation_jobs.v1"
_granted = [sc for sc in _auth.SCOPES if sc != JOBS_SCOPE]
with open(_auth._token_path(CHAR), "w") as _f:
    _json.dump({"access_token": _fake_jwt(_granted),
                "refresh_token": "r", "expires_at": 0}, _f)

# A second character in the SAME corp who does hold the scope. This is
# the case that decides whether re-logging anyone would help: the corp
# sync tries every member, so one holder is enough, and a failure then
# is the in-game role rather than the scope.
CORP, MATE = 777001, 1002
_conn = db.get_connection()
_conn.execute("INSERT INTO corporations (corporation_id, name, fetched_at) "
              "VALUES (?, 'Test Corp', ?)", (CORP, time.time()))
_conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, "
              "added_at, corporation_id) VALUES (?, 'Scoped Mate', 0, 1, ?, ?)",
              (MATE, time.time(), CORP))
_conn.execute("UPDATE characters SET corporation_id = ? WHERE character_id = ?",
              (CORP, CHAR))
_conn.commit()
_conn.close()
with open(_auth._token_path(MATE), "w") as _f:
    _json.dump({"access_token": _fake_jwt(list(_auth.SCOPES)),
                "refresh_token": "r", "expires_at": 0}, _f)

MODES = [
    ("--profit", diag.profit_breakdown, ("24h",)),
    ("--lots", diag.lot_coverage, ()),
    ("--materials", diag.material_buying_report, ("Jita", "30")),
    ("--jobcost (missing job)", diag.job_cost_breakdown, (999999,)),
    ("--profit all", diag.profit_breakdown, ("all",)),
    ("--scopes", diag.scope_audit, ()),
    ("--standing", diag.standing_screen, ("Jita", 50_000)),
    ("name search (the default)", diag.main, ("Widget",)),
    ("--jobs", diag.job_check, ("Widget",)),
    ("--assets", diag.asset_check, ("Widget",)),
    ("--restock", diag.restock_funnel, ()),
    ("--flags", diag.flag_census, ()),
    ("--sync", diag.sync_health, ()),
    ("--plan", diag.plan_dump, ()),
]

print("=" * 72)
print("1. Every mode runs and prints something")
print("=" * 72)

for label, function, args in MODES:
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        function(*args)          # an exception here fails the test, which is the point
    output = buffer.getvalue()
    assert output.strip(), f"{label} printed nothing at all"
    print(f"   {label:<26} {len(output.splitlines()):>3} lines")

print("=" * 72)
print("1a. --scopes names the missing scope, and never prints a token")
print("=" * 72)

buffer = io.StringIO()
with contextlib.redirect_stdout(buffer):
    diag.scope_audit()
output = buffer.getvalue()
assert "esi-industry.read_corporation_jobs.v1" in output, (
    "the whole job of this mode is naming the scope that is absent", output)
assert "MISSING" in output, output
assert "Factory Manager" in output, (
    "and saying which role it would be instead, if the scope were there",
    output)
assert "Log them in again" in output, (
    "a refresh renews what was granted and cannot add a scope -- the mode "
    "has to say what actually fixes it", output)
# Paste-safety is a property of this script, not an accident of what the
# fixture happens to contain.
assert "eyJ" not in output and "signature" not in output, (
    "a token value reached the output -- this script's entire value is "
    "that what it prints can be pasted into a chat without thinking",
    output)
print("   names the gap, names the fix, prints no token")

# Scope-per-character is only half of it. The corp sync walks every
# member, so one holder is enough -- and saying "log them in again"
# when a corp already has a holder sends the maintainer to fix the wrong thing.
assert "Test Corp" in output, output
assert "CAN ask for jobs" in output and "Scoped Mate" in output, (
    "a corp with ONE member holding the scope can already read jobs -- the "
    "output has to say so, or a failure there gets blamed on the scope",
    output[output.find("PER CORPORATION"):][:700])
assert "NOT the scope" in output, output[output.find("PER CORPORATION"):][:700]
assert "Factory Manager" in output
print("   and per corp, whether anyone there can read jobs at all")

print("=" * 72)
print("1b. --standing prints the distributions, not just the tally")
print("=" * 72)

buffer = io.StringIO()
with contextlib.redirect_stdout(buffer):
    diag.standing_screen("Jita", 50_000)
output = buffer.getvalue()
for needed in ("Why candidates fell out", "What the measured candidates actually looked like",
               "daily volume", "competing orders", "price movement", "round-trip cycle"):
    assert needed in output, (
        "the distribution half is the reason this mode exists -- a tally alone "
        "cannot say whether a threshold is in the right place", needed, output[-600:])
assert "band is" in output and "cutoff is" in output, (
    "each distribution has to print the threshold that acts on it, or the "
    "percentiles have to be compared against a number read out of the source",
    output[-600:])
assert "p50=" in output, output[-600:]
print("   tally, percentiles and the thresholds beside them all present")

print("=" * 72)
print("2. The name search reports the step chain it found")
print("=" * 72)

buffer = io.StringIO()
with contextlib.redirect_stdout(buffer):
    diag.main("Widget")
output = buffer.getvalue()
assert "expand_steps produces" in output, output[-500:]
assert "Manufacture x" in output, (
    "the step chain has to render. This is the line that broke on the jobs->runs "
    "rename, and it broke by raising rather than by printing something odd -- so "
    "any assertion at all here would have caught it", output[-500:])
print("   the chain renders, with its step sizes")

print("=" * 72)
print("3. ...and on a name that matches nothing, it says so instead of raising")
print("=" * 72)

buffer = io.StringIO()
with contextlib.redirect_stdout(buffer):
    diag.main("Nothing Called This")
assert buffer.getvalue().strip(), "a no-match search still has to say something"
print("   a no-match search comes back cleanly")

print()
print("ALL CASES PASSED")
