"""
app_log.py -- everything the app prints, kept in a file you can send.

The maintainer, 2026-12-12, on dropping the console window: "if pushing to get rid
of the console and create logs makes it easier for testing and bugs, go
ahead."

WHY A FILE BEATS A CONSOLE for the thing it is actually for. A console
window shows you what happened and then loses it: it scrolls away, it
gets screenshotted badly or partially, and closing it destroys the
evidence. "Send me %APPDATA%\\EveTrader\\eve_trader.log" gets the whole
run, in order, with timestamps, from someone who does not have to
understand what they are looking at.

WHY THIS REDIRECTS STREAMS RATHER THAN INTRODUCING A LOGGER. There are
~127 print() calls across the app, written over months, and rewriting
them onto logging.getLogger would be a large, risky, entirely mechanical
change whose only benefit is tidiness. Replacing sys.stdout instead
captures every one of them, including the ones in libraries and the ones
nobody remembers writing, and needs no call site to change. If this app
ever wants levels and filters, that is the moment to introduce logging --
not now.

WHAT IT DOES IN EACH ENVIRONMENT:

  * dev checkout (`python app.py`) -- stdout exists, so output goes to
    BOTH the console and the file. Nothing about working on this app
    changes.
  * packaged windowed build (console=False) -- PyInstaller sets
    sys.stdout to None, so output goes to the file alone.
  * packaged console build -- behaves like the dev checkout.

The console copy stays unprefixed; only the FILE copy gets timestamps.
Timestamps are what make a log worth receiving, and they are noise when
you are watching it live.

NOTHING HERE MAY PREVENT STARTUP. Every failure path leaves the streams
exactly as they were and returns. An app that will not launch because it
could not open its own log file would be a worse bug than any it was
installed to help diagnose.
"""
import datetime
import os
import sys

LOG_FILENAME = "eve_trader.log"

# Rotate at 1 MB, keeping two older files: enough to cover a long session
# and the one before it, small enough that someone can attach it to a
# message without thinking about it. A log nobody can send is the same as
# no log.
MAX_BYTES = 1024 * 1024
KEEP = 2

_INSTALLED = False


class _Tee:
    """
    A writable stream that forwards to the console (if there is one) and
    to the log file, timestamping only what goes to the file.

    Buffers until a newline because print() writes its text and its
    terminator as SEPARATE calls, so prefixing on every write() would
    stamp the middle of lines and produce a log that is harder to read
    than no log at all.
    """

    def __init__(self, console, handle):
        self._console = console
        self._handle = handle
        self._pending = ""

    # -- the parts of the file protocol anything actually probes --------
    @property
    def encoding(self):
        return getattr(self._console, "encoding", None) or "utf-8"

    def isatty(self):
        try:
            return bool(self._console) and self._console.isatty()
        except Exception:
            return False

    def writable(self):
        return True

    def readable(self):
        return False

    def seekable(self):
        return False

    def fileno(self):
        # Deliberately raises when there is no console: callers that want
        # a real descriptor (subprocess redirection) must be told so
        # rather than handed the log file's and silently writing into it.
        if self._console is None:
            raise OSError("no console attached")
        return self._console.fileno()

    @property
    def buffer(self):
        """
        A binary view, for callers that write bytes deliberately.

        A text stream on Python 3 normally exposes .buffer, and code that
        wants to emit raw bytes looks for it. Without one, such a caller
        either raises AttributeError or (as Click does) falls back to
        pushing bytes at write() -- the path that produced repr garbage in
        the log before this existed.
        """
        return _BinaryTee(self)

    # -- writing ---------------------------------------------------------
    def write(self, text):
        # BYTES ARE DECODED, NOT str()-ed. This said `str(text)`, which on
        # a bytes object produces its REPR -- so Flask's startup banner,
        # which Click writes as bytes on Windows, landed in the log as
        # literal b" * Serving Flask app 'app'\r\n" text. Worse, a repr
        # escapes the newline rather than containing one, so the line
        # buffer below never flushed and three unrelated messages ran
        # together on one line. Found in the first real frozen run
        # (2026-12-12); it cannot happen in a checkout, where stdout is a
        # normal text stream and nothing writes bytes to it.
        if isinstance(text, (bytes, bytearray, memoryview)):
            text = bytes(text).decode("utf-8", "replace")
        elif not isinstance(text, str):
            text = str(text)
        if self._console is not None:
            try:
                self._console.write(text)
            except Exception:
                # A broken console must not take the log down with it.
                pass
        try:
            self._pending += text
            while "\n" in self._pending:
                line, self._pending = self._pending.split("\n", 1)
                # Trailing \r: the bytes above arrive CRLF-terminated, and
                # a stray carriage return at the end of a logged line
                # makes a reader's terminal overwrite it.
                self._handle.write(f"{_stamp()} {line.rstrip(chr(13))}\n")
        except Exception:
            pass
        return len(text)

    def flush(self):
        for stream in (self._console, self._handle):
            try:
                if stream is not None:
                    stream.flush()
            except Exception:
                pass

    def close(self):
        # Flush a trailing partial line rather than losing it -- the last
        # thing written before a crash is usually the interesting one.
        try:
            if self._pending:
                self._handle.write(f"{_stamp()} {self._pending}\n")
                self._pending = ""
        except Exception:
            pass
        self.flush()


class _BinaryTee:
    """Bytes in, decoded text out, straight through to the _Tee."""

    def __init__(self, tee):
        self._tee = tee

    def write(self, data):
        self._tee.write(data)
        return len(data)

    def flush(self):
        self._tee.flush()

    def writable(self):
        return True


def _stamp():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log_path():
    """Where the log lives. Imported lazily so this module stays a leaf."""
    import db
    return db.DATA_DIR / LOG_FILENAME


def _rotate(path):
    """
    eve_trader.log -> .1 -> .2, oldest discarded.

    Done on startup rather than mid-write: a size check on every line
    would cost a stat() per print, and the precise byte at which a log
    rolls over does not matter. What matters is that it cannot grow
    without bound on a machine nobody is watching.
    """
    try:
        if not path.exists() or path.stat().st_size < MAX_BYTES:
            return
        # No explicit delete of the oldest file: Path.replace OVERWRITES
        # its destination, so the shuffle below discards it anyway. An
        # unlink here was dead code in the normal path and actively wrong
        # in one edge case -- with .1 missing but .2 present (someone
        # tidied up by hand), it deleted the only surviving history
        # before anything had been written to replace it. Found by
        # revert-testing: breaking the line changed no test result, which
        # is what a line doing nothing looks like.
        for n in range(KEEP - 1, 0, -1):
            src = path.with_suffix(path.suffix + f".{n}")
            if src.exists():
                src.replace(path.with_suffix(path.suffix + f".{n + 1}"))
        path.replace(path.with_suffix(path.suffix + ".1"))
    except OSError:
        # Can't rotate (file locked by another instance, read-only disk).
        # Appending to an oversized log is better than not logging.
        pass


def install():
    """
    Point sys.stdout and sys.stderr at the log file, keeping the console
    copy where one exists. Returns the path written to, or None.

    Idempotent: calling it twice does not stack two Tees, which would
    double every line.
    """
    global _INSTALLED
    if _INSTALLED:
        return log_path()

    try:
        path = log_path()
        _rotate(path)
        # buffering=1 is line buffering: the log is useful precisely when
        # the process died unexpectedly, and a half-flushed buffer loses
        # the lines that explain why.
        handle = open(path, "a", encoding="utf-8", buffering=1, errors="replace")
    except Exception:
        return None

    try:
        handle.write(f"\n{_stamp()} ---- EVE Trader starting "
                     f"(pid {os.getpid()}) ----\n")
        sys.stdout = _Tee(sys.__stdout__, handle)
        sys.stderr = _Tee(sys.__stderr__, handle)
    except Exception:
        try:
            handle.close()
        except Exception:
            pass
        return None

    _INSTALLED = True
    return path
