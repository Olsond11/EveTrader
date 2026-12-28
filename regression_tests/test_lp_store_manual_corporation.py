"""
Adding a loyalty store that Fuzzwork has never heard of.

The maintainer, 2026-12-16: "Can you add 2026 Nexust FreeNet LP Store to the LP
tab?" The ranking work went in first, and then the store still could not
be opened -- because the ID WAS UNREACHABLE, not because the ranking was
wrong:

    >> .\\.venv\\Scripts\\python.exe diagnose_blueprint.py --lp 1000513
    Nothing matches '1000513'.

Two gates, both reading the same stored list: the picker is a <select>
built from it, and --lp matches against it. `evaluate_offers` never
needed the list at all -- it takes a corporation id. So a store that
exists, that ESI serves, and that the app can rank perfectly well, was
reachable only by hand-typing a URL.

WHAT MAKES THIS MORE THAN A MISSING FORM: the stored list is REPLACED
WHOLESALE on every refresh (store_lp_corporations does DELETE then
reinsert, deliberately -- a corporation that drops off the published list
has no store any more). So a row added by hand used to work right up
until somebody pressed Refresh, which is the worst kind of working: it
looks fixed, and the thing that breaks it is a button labelled as
harmless. Hence a `source` column, and a delete scoped to the rows the
fetch owns.
"""
import sys
import tempfile
import time

import test_support
test_support.install_stubs()
test_support.block_item_names()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

NEXUS = 1000513
FED_NAVY = 1000120

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"   OK  {label}")
    else:
        print(f"   FAIL {label}")
        if detail:
            print(f"        {detail}")
        failures.append(label)


def names():
    return {c["corporation_id"]: c for c in db.list_lp_corporations()}


print("=" * 72)
print("1. A fetched list and a hand-added store coexist")
print("=" * 72)

db.store_lp_corporations([{"corporation_id": FED_NAVY, "name": "Federation Navy"}])
db.add_lp_corporation(NEXUS, "Nexus FreeNet")

stored = names()
check("both are listed", set(stored) == {FED_NAVY, NEXUS}, f"got {sorted(stored)}")
check("and each says where it came from",
      stored[FED_NAVY]["source"] == db.LP_SOURCE_FUZZWORK
      and stored[NEXUS]["source"] == db.LP_SOURCE_MANUAL,
      f"got {[(c['name'], c['source']) for c in stored.values()]}")

print("=" * 72)
print("2. A REFRESH DOES NOT DESTROY THE HAND-ADDED ONE")
print("=" * 72)

# The whole point. A refresh is the ordinary thing a user does when a
# store is missing, and before the source column it silently undid the
# fix they had just applied.
db.store_lp_corporations([
    {"corporation_id": FED_NAVY, "name": "Federation Navy"},
    {"corporation_id": 1000125, "name": "Caldari Navy"},
])
stored = names()
check("the hand-added store is still there after a refresh",
      NEXUS in stored,
      f"after refresh: {sorted(stored)} -- a refresh must not undo an addition "
      "the user made because the refresh had nothing to offer")
check("the fetched rows were replaced as before",
      1000125 in stored and stored[1000125]["source"] == db.LP_SOURCE_FUZZWORK,
      f"got {sorted(stored)}")

# ...and a corporation that DROPS OFF the published list still goes. That
# is the behaviour the wholesale delete exists for and it must survive.
db.store_lp_corporations([{"corporation_id": FED_NAVY, "name": "Federation Navy"}])
stored = names()
check("a corporation that leaves the published list is still dropped",
      1000125 not in stored and NEXUS in stored,
      f"got {sorted(stored)} -- scoping the delete must not turn it into an upsert")

print("=" * 72)
print("3. Removing one, for when the event ends")
print("=" * 72)

check("a hand-added store can be removed", db.remove_lp_corporation(NEXUS) is True)
check("and is gone", NEXUS not in names(), f"got {sorted(names())}")
check("removing it twice is a no-op, not an error",
      db.remove_lp_corporation(NEXUS) is False)

# The fetched list belongs to the refresh. Deleting from it here would
# mean a corporation reappearing on the next refresh with no explanation.
check("a FETCHED corporation cannot be removed this way",
      db.remove_lp_corporation(FED_NAVY) is False
      and FED_NAVY in names(),
      f"got {sorted(names())}")

print("=" * 72)
print("4. Re-adding an id the publisher has since picked up")
print("=" * 72)

db.add_lp_corporation(FED_NAVY, "Federation Navy (by hand)")
stored = names()
check("adding an id already in the list converts it rather than failing",
      stored[FED_NAVY]["source"] == db.LP_SOURCE_MANUAL,
      f"got {stored[FED_NAVY]!r} -- corporation_id is the primary key, so a "
      "plain INSERT would raise here")

# AND THE PUBLISHER TAKES IT BACK when its list starts carrying that id.
# I first wrote this case asserting the opposite -- that a manual row is
# sacred -- and the code disagreed. The code is right: once Fuzzwork
# carries a store, their list is the authority on its name, the row keeps
# working either way, and the only thing lost is a label somebody typed
# as a workaround for the gap that has just closed. The invariant that
# matters is case 2's: a manual row the publisher does NOT list survives.
db.store_lp_corporations([{"corporation_id": FED_NAVY, "name": "Federation Navy"}])
taken_over = names()[FED_NAVY]
check("a refresh reclaims an id the publisher now lists",
      taken_over["source"] == db.LP_SOURCE_FUZZWORK
      and taken_over["name"] == "Federation Navy",
      f"got {taken_over!r}")
check("and it is still selectable, which is all the user wanted",
      FED_NAVY in names(), f"got {sorted(names())}")

print("=" * 72)
print("5. The upgrade an existing database actually goes through")
print("=" * 72)

# NOT a simulation on the fresh schema -- that one declares the column
# NOT NULL DEFAULT 'fuzzwork' and cannot hold a NULL at all, which is how
# the first version of this case failed. A database that already exists
# takes the OTHER path: ALTER TABLE ADD COLUMN, which sqlite can only add
# as nullable, so every pre-existing row reads NULL. The maintainer's database has
# 181 of them. So build the old shape and run the real migration over it.
upgraded = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
upgraded.close()
db.DB_PATH = upgraded.name
conn = db.get_connection()
conn.execute("""CREATE TABLE lp_corporations (
                    corporation_id INTEGER PRIMARY KEY,
                    name           TEXT NOT NULL,
                    fetched_at     REAL NOT NULL)""")
conn.execute("INSERT INTO lp_corporations (corporation_id, name, fetched_at) "
             "VALUES (?,?,?)", (1000051, "Republic Fleet", time.time()))
conn.commit()
conn.close()

db.run_schema_migrations()      # the actual upgrade, not a stand-in

check("the migration runs over a populated pre-column table",
      1000051 in names(), f"got {sorted(names())}")
check("a NULL source reads as fetched",
      names()[1000051]["source"] == db.LP_SOURCE_FUZZWORK,
      f"got {names()[1000051]!r}")
db.store_lp_corporations([{"corporation_id": 1000084, "name": "Amarr Navy"}])
check("and a refresh replaces those rows",
      1000051 not in names() and 1000084 in names(),
      f"got {sorted(names())} -- a NULL read as manual would leave every "
      "pre-column row stuck in the list forever, unrefreshable")
db.add_lp_corporation(1000513, "Nexus FreeNet")
db.store_lp_corporations([{"corporation_id": 1000084, "name": "Amarr Navy"}])
check("and an addition made after the upgrade still survives one",
      1000513 in names(), f"got {sorted(names())}")

print()
if failures:
    print(f"{len(failures)} CASE(S) FAILED: {failures}")
    sys.exit(1)
print("ALL CASES PASSED")
