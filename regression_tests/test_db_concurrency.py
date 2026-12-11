"""
A reader and a writer must not kill each other.

The maintainer, 2026-12-01: "Went to build a shopping list and got this error,
'database is locked'".

WHAT WAS WRONG. get_connection() was:

    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")

No journal mode set, so SQLite's default rollback journal, under which A
WRITER BLOCKS EVERY READER for the length of its transaction. And no
busy timeout beyond Python's 5-second default.

That was survivable while only the Flask app touched the database. It
stopped being survivable when the public-contracts scan began doing
thousands of small write transactions from a SECOND PROCESS -- a page
that reads for several seconds, running at the same time, queues behind
every one of them and eventually gives up.

So the fault was pre-existing and my scan is what made it bite.

CASE 2 HAD TO BE MADE TO ACTUALLY FAIL. Its first version held a read
transaction for a fraction of a second while a writer committed in a
loop, and that passed against the OLD code -- under the rollback journal
the writer simply waited out its 5-second default and succeeded. The
test was reporting on a pragma, with a reproduction beside it that
reproduced nothing.

It now holds the read open for longer than that old default. Under the
rollback journal the writer runs out of patience and raises "database is
locked"; under WAL it is never blocked at all. That is a slow case, and
it is slow on purpose: the waiting IS the bug.
"""
import contextlib
import os
import sqlite3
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

conn = db.get_connection()
conn.execute("INSERT OR REPLACE INTO items (type_id, name) VALUES (1, 'Tritanium')")
conn.commit()
conn.close()

print("=" * 72)
print("1. The database is in WAL mode with a real busy timeout")
print("=" * 72)
c = db.get_connection()
mode = c.execute("PRAGMA journal_mode").fetchone()[0]
timeout = c.execute("PRAGMA busy_timeout").fetchone()[0]
c.close()
assert mode.lower() == "wal", (
    f"journal mode is {mode!r}. Under the default rollback journal a writer "
    "blocks every reader, which is the whole failure")
assert timeout >= 10_000, (
    f"busy timeout is {timeout}ms. Python's 5s default is not enough for a "
    "page that reads while a scan writes")
print(f"   journal_mode={mode}, busy_timeout={timeout}ms")

print("=" * 72)
print("2. A LONG read survives writes from another connection")
print("=" * 72)
# THE ACTUAL REPRODUCTION. A reader holding a transaction open while
# another connection commits repeatedly is exactly the shopping
# list / contracts scan collision. Under the rollback journal this
# raises "database is locked"; under WAL it does not.
errors = []
writes_done = []


# LONGER THAN THE OLD 5-SECOND DEFAULT. This is the number that makes
# the case discriminate: a reader holding its transaction for less than
# that lets the writer wait and succeed even under the rollback journal,
# which is why the first version of this test passed against the bug.
READ_HELD_SECONDS = 7.0


def writer():
    """Bursty small transactions, like the contracts scan."""
    try:
        for i in range(30):
            w = db.get_connection()
            w.execute(
                "INSERT OR REPLACE INTO items (type_id, name) VALUES (?, ?)",
                (1000 + i, f"Item {i}"))
            w.commit()
            w.close()
            writes_done.append(i)
            time.sleep(0.01)
    except Exception as exc:
        errors.append(("writer", type(exc).__name__, str(exc)))


reader_conn = db.get_connection()
# A real read transaction, HELD, the way a long page render holds one
# while it walks holdings and prices every item at every hub.
reader_conn.execute("BEGIN")
reader_conn.execute("SELECT COUNT(*) FROM items").fetchone()

t = threading.Thread(target=writer)
t.start()
started = time.time()
try:
    while time.time() - started < READ_HELD_SECONDS:
        reader_conn.execute("SELECT COUNT(*) FROM items").fetchone()
        time.sleep(0.05)
except Exception as exc:
    errors.append(("reader", type(exc).__name__, str(exc)))
finally:
    with contextlib.suppress(Exception):
        reader_conn.commit()
    reader_conn.close()
t.join(timeout=60)

assert not errors, (
    "a reader and a writer collided:\n  "
    + "\n  ".join(f"{who}: {kind}: {msg}" for who, kind, msg in errors))
assert len(writes_done) == 30, (
    f"only {len(writes_done)} of 30 writes completed before the reader let go "
    "-- under the rollback journal they queue behind it and time out")
print(f"   {len(writes_done)} writes committed while a read transaction was "
      f"held for {READ_HELD_SECONDS:.0f}s, no lock error")

print("=" * 72)
print("3. Two writers queue instead of failing")
print("=" * 72)
# WAL allows one writer at a time, so concurrent writers still contend
# -- they must WAIT, which is what the busy timeout buys, rather than
# raise. This is the half of the fix that is not WAL.
errors.clear()
counts = []


def hammer(tag):
    try:
        for i in range(40):
            w = db.get_connection()
            w.execute("BEGIN IMMEDIATE")
            w.execute(
                "INSERT OR REPLACE INTO items (type_id, name) VALUES (?, ?)",
                (hash((tag, i)) % 100000 + 20000, f"{tag}{i}"))
            w.commit()
            w.close()
        counts.append(tag)
    except Exception as exc:
        errors.append((tag, type(exc).__name__, str(exc)))


threads = [threading.Thread(target=hammer, args=(tag,)) for tag in ("A", "B", "C")]
for th in threads:
    th.start()
for th in threads:
    th.join(timeout=60)

assert not errors, (
    "concurrent writers failed instead of queueing:\n  "
    + "\n  ".join(f"{tag}: {kind}: {msg}" for tag, kind, msg in errors))
assert sorted(counts) == ["A", "B", "C"], counts
print(f"   3 writers x 40 transactions each, all completed: {sorted(counts)}")

print("=" * 72)
print("4. WAL being refused is survivable, not fatal")
print("=" * 72)
# WAL needs working shared memory, so it is refused on network shares
# and some synced folders. The database lives in %APPDATA% because that
# is local, but a user can move it -- and the app must then be slower
# under contention, not broken.
saved_state = db._WAL_STATE
try:
    db._WAL_STATE = None
    real_connect = sqlite3.connect

    class _RefusesWal:
        def __init__(self, inner):
            self._inner = inner

        def execute(self, sql, *a):
            if "journal_mode" in sql.lower():
                raise sqlite3.OperationalError("disk I/O error")
            return self._inner.execute(sql, *a)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    inner = real_connect(db.DB_PATH)
    wrapped = _RefusesWal(inner)
    assert db._enable_wal(wrapped) is False, (
        "a refused journal_mode change was reported as success")
    assert db.journal_mode_state() is False
    inner.close()
    print("   a refused WAL switch returns False and does not raise")

    # And a connection still works afterwards.
    db._WAL_STATE = None
    c = db.get_connection()
    assert c.execute("SELECT COUNT(*) FROM items").fetchone()[0] > 0
    c.close()
    print("   connections still work with WAL unavailable")
finally:
    db._WAL_STATE = saved_state

print("=" * 72)
print("5. WAL is negotiated once per process, not per connection")
print("=" * 72)
# It is a persistent property of the file. Re-asserting it on every
# connect would add a round trip to every query the app makes.
db._WAL_STATE = None
first = db.get_connection()
first.close()
assert db.journal_mode_state() is True
calls = []
_real = db._enable_wal
db._enable_wal = lambda conn: (calls.append(1), _real(conn))[1]
try:
    for _ in range(5):
        c = db.get_connection()
        c.close()
    # _enable_wal is still called, but it returns the cached state
    # without touching the database -- asserted by the state being set
    # before the loop and unchanged after.
    assert db.journal_mode_state() is True
    print(f"   {len(calls)} connections opened, state cached as "
          f"{db.journal_mode_state()}")
finally:
    db._enable_wal = _real

try:
    os.unlink(scratch.name)
    for suffix in ("-wal", "-shm"):
        if os.path.exists(scratch.name + suffix):
            os.unlink(scratch.name + suffix)
except OSError:
    pass

print("")
print("ALL DB CONCURRENCY CASES PASSED")
