"""
The log file that replaced the console window.

The maintainer, 2026-12-12: "if pushing to get rid of the console and create logs
makes it easier for testing and bugs, go ahead." The console went
(console=False in the spec) and app_log took over what it was for.

THE TWO FAILURE MODES WORTH FEARING, and why most of this file exists:

1. A log that silently isn't there. Every failure path in app_log is
   swallowed on purpose -- an app that won't launch because it couldn't
   open its own log file is a worse bug than any it was installed to
   diagnose. The cost of that choice is that "logging is broken" looks
   exactly like "nothing happened". Cases 1 and 2 pin down that output
   really lands in the file.
2. A log that takes the app down. The redirect sits in front of ~127
   print() calls, on background threads as well as the request path, so
   a stream object that raises on an unusual input would break features
   that have nothing to do with logging. Case 5 feeds it the awkward
   cases.

NOT TESTED HERE: that console=False actually suppresses the window. That
is PyInstaller's behaviour at build time and cannot be exercised from a
checkout; test_packaged_launch.py asserts the spec setting instead.
"""
import io
import os
import sys
import tempfile
from pathlib import Path

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

import app_log

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"   OK  {label}", file=sys.__stdout__)
    else:
        print(f"   FAIL {label}", file=sys.__stdout__)
        if detail:
            print(f"        {detail}", file=sys.__stdout__)
        failures.append(label)


def say(text):
    print(text, file=sys.__stdout__)


# Every case below drives _Tee directly rather than calling install():
# install() swaps the real sys.stdout, and a test that redirects its own
# output has no way to report what it found.
def tee_to(console=None):
    handle = io.StringIO()
    return app_log._Tee(console, handle), handle


say("=" * 72)
say("1. Lines reach the file, timestamped")
say("=" * 72)
tee, handle = tee_to()
tee.write("hello world\n")
written = handle.getvalue()
check("the text is in the file", "hello world" in written, repr(written))
import re
check("and it carries a timestamp the reader can act on",
      re.match(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} hello world\n$", written) is not None,
      f"got {written!r} -- a timestamp is most of what makes a log worth sending")

say("=" * 72)
say("2. print()'s two-call pattern produces ONE stamped line")
say("=" * 72)
# print() writes the text and the newline SEPARATELY. Stamping on every
# write() would put a timestamp in the middle of a line and produce
# something harder to read than no log.
tee, handle = tee_to()
tee.write("EVE Trader listening at http://127.0.0.1:5000")
mid = handle.getvalue()
check("a partial line is held back, not stamped early",
      mid == "", f"got {mid!r} -- the line had no newline yet")
tee.write("\n")
done = handle.getvalue()
check("and completing it emits exactly one stamped line",
      done.count("\n") == 1 and "listening at http://127.0.0.1:5000" in done,
      repr(done))

tee, handle = tee_to()
tee.write("first\nsecond\nthird\n")
lines = handle.getvalue().strip().split("\n")
check("several lines in one write become several stamped lines",
      len(lines) == 3 and all(re.match(r"^\d{4}-", l) for l in lines),
      repr(lines))

say("=" * 72)
say("3. With a console, output goes to BOTH -- and only the file is stamped")
say("=" * 72)
console = io.StringIO()
tee, handle = tee_to(console)
tee.write("visible line\n")
check("the console copy is present", "visible line" in console.getvalue())
check("the console copy is NOT timestamped",
      console.getvalue() == "visible line\n",
      f"got {console.getvalue()!r} -- stamps are noise when watching live, and this is "
      "what a dev checkout sees")
check("the file copy IS timestamped",
      re.search(r"\d{2}:\d{2}:\d{2} visible line", handle.getvalue()) is not None,
      repr(handle.getvalue()))

say("=" * 72)
say("4. A broken console does not cost you the log")
say("=" * 72)


class _ExplodingConsole:
    def write(self, text):
        raise OSError("the console went away")

    def flush(self):
        raise OSError("still gone")


tee, handle = tee_to(_ExplodingConsole())
try:
    tee.write("important line\n")
    tee.flush()
    raised = None
except Exception as exc:
    raised = exc
check("writing does not raise", raised is None, f"raised {raised!r}")
check("and the line still reached the file",
      "important line" in handle.getvalue(),
      "a dead console is exactly when the file matters most")

say("=" * 72)
say("5. The awkward inputs, because this sits in front of every print()")
say("=" * 72)
tee, handle = tee_to()
for label, value in [("an empty string", ""), ("a bare newline", "\n"),
                     # Written as escapes so this FILE stays pure ASCII (the Windows
    # console is cp1252) while still feeding the Tee real non-ASCII.
    ("non-ASCII", "ISK \u00d7 1000 \u2014 done\n"),
                     ("a non-string", 12345)]:
    try:
        tee.write(value)
        ok = True
        err = None
    except Exception as exc:
        ok, err = False, exc
    check(f"{label} is handled", ok, f"raised {err!r}")
check("write() reports a length, as callers expect",
      isinstance(tee.write("x\n"), int))
check("flush() exists and is safe", tee.flush() is None)
check("isatty() answers without a console", tee.isatty() is False)

# A trailing partial line is the last thing written before a crash --
# losing it loses the most interesting line in the file.
tee, handle = tee_to()
tee.write("died halfway through this")
tee.close()
check("close() flushes a trailing partial line",
      "died halfway through this" in handle.getvalue(),
      f"got {handle.getvalue()!r}")

say("=" * 72)
say("5b. BYTES, because Flask's banner arrives as bytes on Windows")
say("=" * 72)
# FROM A REAL FROZEN RUN (2026-12-12). Click writes Flask's startup
# banner to the stream as bytes on Windows. _Tee used str() on
# non-strings, which gives the REPR -- so the log contained literal
# b" * Serving Flask app 'app'\r\n" text, and because a repr escapes the
# newline instead of containing one, the line buffer never flushed and
# three unrelated messages ran together on one line.
#
# Not reproducible in a checkout: there stdout is an ordinary text stream
# and nothing writes bytes at it. Only the packaged build exercised this,
# which is why it survived the suite.
tee, handle = tee_to()
tee.write(b" * Serving Flask app 'app'\r\n")
out = handle.getvalue()
check("bytes are decoded, not repr'd",
      "Serving Flask app" in out and "b\"" not in out and "b'" not in out,
      f"got {out!r}")
check("and the line terminates instead of running into the next one",
      out.count("\n") == 1,
      f"got {out!r} -- a repr's escaped newline left the buffer unflushed")
check("the trailing carriage return is stripped",
      "\r" not in out,
      f"got {out!r} -- a stray CR makes a reader's terminal overwrite the line")

tee, handle = tee_to()
tee.write(b"")
tee.write(b"first\r\n")
tee.write("then text\n")
lines = [l for l in handle.getvalue().split("\n") if l]
check("bytes and text interleave into separate lines",
      len(lines) == 2 and "first" in lines[0] and "then text" in lines[1],
      f"got {lines!r}")

# Anything reaching for the binary stream must find one. Probed rather
# than accessed directly: a missing .buffer must come back as a FAIL on
# this one line, not an AttributeError that aborts the file and takes the
# remaining cases with it.
tee, handle = tee_to()
try:
    binary = tee.buffer
    binary.write(b"via the buffer\n")
    landed = "via the buffer" in handle.getvalue()
    why = f"got {handle.getvalue()!r}"
except Exception as exc:
    landed = False
    why = f"{type(exc).__name__}: {exc}"
check(".buffer exists and forwards to the log",
      landed,
      why + " -- without it, a caller wanting raw bytes either raises "
      "AttributeError or falls back to pushing bytes at write(), which is how this was found")

say("=" * 72)
say("6. install() is idempotent and never breaks startup")
say("=" * 72)
with tempfile.TemporaryDirectory() as tmp:
    saved_dir, saved_out, saved_err = db.DATA_DIR, sys.stdout, sys.stderr
    saved_flag = app_log._INSTALLED
    db.DATA_DIR = Path(tmp)
    app_log._INSTALLED = False
    try:
        path = app_log.install()
        first = sys.stdout
        print("after install")
        again = app_log.install()
        second = sys.stdout
        print("after the second install")
        sys.stdout.flush()
        body = Path(path).read_text(encoding="utf-8")
    finally:
        # Windows won't delete a folder with an open file in it.
        if sys.stdout is not saved_out:
            sys.stdout._handle.close()
        sys.stdout, sys.stderr = saved_out, saved_err
        db.DATA_DIR, app_log._INSTALLED = saved_dir, saved_flag

    check("it returns the path it wrote to", path is not None and Path(path).exists())
    check("a second call does not stack another Tee",
          first is second and again == path,
          "two layers would double every line in the file")
    check("lines written after install are in the file", "after install" in body, body[:200])
    check("each line appears once",
          body.count("after install\n") == 1,
          f"found {body.count('after install')} copies -- see the idempotence check above")
    check("the file records that the app started",
          "EVE Trader starting" in body,
          "a run boundary is what lets someone reading this tell two sessions apart")

# An unwritable location must leave the streams alone and return None.
saved_dir, saved_flag = db.DATA_DIR, app_log._INSTALLED
saved_out, saved_err = sys.stdout, sys.stderr
db.DATA_DIR = Path(tempfile.gettempdir()) / "no" / "such" / "place" / "at" / "all"
app_log._INSTALLED = False
try:
    result = app_log.install()
finally:
    streams_untouched = (sys.stdout is saved_out and sys.stderr is saved_err)
    sys.stdout, sys.stderr = saved_out, saved_err
    db.DATA_DIR, app_log._INSTALLED = saved_dir, saved_flag
check("an unopenable log returns None rather than raising", result is None)
check("and leaves sys.stdout/stderr exactly as they were",
      streams_untouched,
      "half-installing would be worse than not installing: output would vanish into a "
      "stream with nowhere to write")

say("=" * 72)
say("7. Rotation keeps it sendable")
say("=" * 72)
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / app_log.LOG_FILENAME
    path.write_text("x" * (app_log.MAX_BYTES + 10), encoding="utf-8")
    app_log._rotate(path)
    check("an oversized log is moved aside",
          not path.exists() and path.with_suffix(path.suffix + ".1").exists(),
          f"dir now: {sorted(p.name for p in Path(tmp).iterdir())}")

    # Roll it twice more; the oldest must fall off rather than accumulate.
    for _ in range(3):
        path.write_text("y" * (app_log.MAX_BYTES + 10), encoding="utf-8")
        app_log._rotate(path)
    kept = sorted(p.name for p in Path(tmp).iterdir())
    check(f"only {app_log.KEEP} older files are kept",
          len(kept) <= app_log.KEEP + 1,
          f"kept {kept} -- an unbounded log is one nobody can attach to a message")

    # A small log is left alone: rotating on every start would throw away
    # the previous session for no reason.
    path.write_text("small", encoding="utf-8")
    app_log._rotate(path)
    check("a log under the limit is not rotated",
          path.exists() and path.read_text(encoding="utf-8") == "small")

say("=" * 72)
say("8. The app installs it before anything else can print")
say("=" * 72)
project = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
src = open(os.path.join(project, "app.py"), encoding="utf-8").read()
install_at = src.find("app_log.install()")
check("app.py calls app_log.install()", install_at != -1)
for marker, what in [("db.migrate_legacy_data_directory()", "the data-directory migration"),
                     ("run_schema_migrations()", "the schema upgrade"),
                     ("print(", "the first print")]:
    at = src.find(marker)
    check(f"install() runs before {what}",
          at == -1 or install_at < at,
          f"install() at {install_at}, {marker} at {at} -- a log that starts after the "
          "interesting part has already happened is no log at all")

spec = open(os.path.join(project, "eve_trader.spec"), encoding="utf-8").read()
check("the spec builds a windowed app",
      "console=False" in spec,
      "the log replaces the console; leaving console=True would mean neither decision was made")

print()
if failures:
    print(f"{len(failures)} FAILED:", file=sys.__stdout__)
    for f in failures:
        print(f"  - {f}", file=sys.__stdout__)
    sys.exit(1)
say("All app_log tests passed.")
