"""
backups.py -- a copy of what EVE won't give twice (2026-12-25).

EVE hands out the last 30 days of a wallet and the last 90 of finished jobs,
and says nothing at all about an order once it is gone. Everything older is in
one file on this PC, and until today there was no other copy of it: on the maintainer's
machine 8,800 purchases and sales, and every price he ever changed. Lose the
file and the profit history starts again from last month.

SO ONCE A DAY, after a data refresh, the database goes into a zip in the
Documents folder: out of the app's own folder, so that whatever happens to one
needn't happen to the other, and on many PCs a folder that is itself copied to
the cloud. The newest KEEP_DAILY stay, and after that one for each month.

WHAT IS LEFT OUT is what anybody can ask EVE for again (LEFT_OUT), prices
mostly: that is nine tenths of the file, 107 MB of his against 3 MB zipped.
LOGINS ARE NOT IN IT. They are files of their own (auth.py), and a copy of
those in a synced folder is a copy of the keys.

PUTTING ONE BACK (put_back) replaces everything the app has with what it had
that day, except the market data, which stays. First it makes a copy of how
things are now, so that a wrong choice can be undone the same way.
"""
import contextlib
import os
import re
import sqlite3
import tempfile
import threading
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import db

LEFT_OUT = ("market_history", "market_history_sync", "market_history_cache",
            "public_contracts", "public_contract_items", "public_contract_passes")
# Not to the minute: he opens the app at a different time every day.
EVERY_HOURS = 20
# After one that failed (a full disk, a folder that isn't there).
TRY_AGAIN_HOURS = 1
KEEP_DAILY = 14
KEEP_MONTHLY = 12

FOLDER_SETTING_KEY = "backup_folder"
ON_SETTING_KEY = "backup_daily"
TRIED_SETTING_KEY = "backup_tried_at"
ERROR_SETTING_KEY = "backup_error"

INSIDE = "eve_trader.db"
_NAME = re.compile(r"EVE Trader (\d{4}-\d\d-\d\d) (\d{4})( before putting one back)?\.zip$")
_ONE_AT_A_TIME = threading.Lock()


class CantBackUp(Exception):
    """With what to tell him."""


def _documents():
    """The Documents folder, wherever he has put it: with OneDrive it moves."""
    try:
        import ctypes
        import uuid
        wanted = uuid.UUID("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}").bytes_le
        found = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(wanted, 0, None, ctypes.byref(found)) == 0:
            folder = Path(found.value)
            ctypes.windll.ole32.CoTaskMemFree(found)
            return folder
    except Exception:
        pass                                # not Windows, or it won't say
    folder = Path.home() / "Documents"
    return folder if folder.is_dir() else Path(db.DATA_DIR)


def folder():
    """Where they go. EVE_TRADER_BACKUPS is for the tests, which must never touch his."""
    chosen = db.get_setting(FOLDER_SETTING_KEY)
    if chosen:
        return Path(chosen)
    return Path(os.environ.get("EVE_TRADER_BACKUPS") or _documents() / "EVE Trader backups")


def set_folder(path):
    """An empty one goes back to Documents. Raises CantBackUp for one that can't be written to."""
    path = (path or "").strip().strip('"')
    if path:
        if not Path(path).is_absolute():
            raise CantBackUp("Give the whole path of the folder, like D:\\Backups\\EVE Trader.")
        try:
            Path(path).mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryFile(dir=path):
                pass
        except OSError as exc:
            raise CantBackUp(f"That folder can't be written to ({exc.strerror or exc}).")
    db.set_setting(FOLDER_SETTING_KEY, path)


def is_on():
    return db.get_setting(ON_SETTING_KEY, "1") == "1"


def set_on(on):
    db.set_setting(ON_SETTING_KEY, "1" if on else "0")


def kept():
    """[{"name", "when" (local time), "bytes", "before"}], the newest first."""
    found = []
    with contextlib.suppress(OSError):
        for path in folder().iterdir():
            name = _NAME.match(path.name)
            if name:
                with contextlib.suppress(OSError, ValueError):
                    found.append({"name": path.name, "bytes": path.stat().st_size, "before": bool(name[3]),
                                  "when": datetime.strptime(f"{name[1]} {name[2]}", "%Y-%m-%d %H%M")})
    return sorted(found, key=lambda one: (one["when"], one["name"]), reverse=True)


def _tidy_up():
    """The newest KEEP_DAILY, then the newest of each month, KEEP_MONTHLY of them."""
    months = set()
    for one in kept()[KEEP_DAILY:]:
        month = one["when"].strftime("%Y-%m")
        if month not in months and len(months) < KEEP_MONTHLY:
            months.add(month)
            continue
        with contextlib.suppress(OSError):
            (folder() / one["name"]).unlink()


@contextlib.contextmanager
def _scratch():
    """A folder next to the database, not in Documents: OneDrive would start on it."""
    with tempfile.TemporaryDirectory(prefix="backup_", dir=db.DATA_DIR, ignore_cleanup_errors=True) as where:
        yield Path(where)


def _whole(conn):
    if conn.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
        raise CantBackUp("The copy came out damaged. Nothing was changed.")


def make(before=False, now=None):
    """
    Makes one now and returns its path. before: it is what put_back makes
    first. Raises CantBackUp.
    """
    with _ONE_AT_A_TIME:
        return _make(before, now or datetime.now())


def _make(before, now):
    into = folder()
    name = f"EVE Trader {now:%Y-%m-%d %H%M}{' before putting one back' if before else ''}.zip"
    try:
        into.mkdir(parents=True, exist_ok=True)
        with _scratch() as scratch:
            copy = scratch / INSIDE
            source, target = sqlite3.connect(str(db.DB_PATH), timeout=30), sqlite3.connect(str(copy))
            try:
                # All in one go, so it is the database of one moment however
                # much is being written meanwhile.
                source.backup(target)
                target.execute("PRAGMA journal_mode = DELETE")
                there = {row[0] for row in target.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
                for table in there.intersection(LEFT_OUT):
                    target.execute(f"DELETE FROM {table}")
                target.commit()
                target.execute("VACUUM")
                _whole(target)
            finally:
                source.close()
                target.close()
            # Under another name until it is whole: a half one must not look
            # like the newest.
            part = into / (name + ".part")
            with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED) as pack:
                pack.write(copy, INSIDE)
            os.replace(part, into / name)
    except (OSError, sqlite3.Error, zipfile.BadZipFile) as exc:
        raise CantBackUp(f"No copy could be made in {into} ({getattr(exc, 'strerror', None) or exc}).")
    _tidy_up()
    return into / name


def make_if_due(now=None):
    """
    After every data refresh, on the thread nobody waits for. True when it made
    one. What went wrong is kept for the Settings page, and tried again in an
    hour.
    """
    # A test's database, or a copy opened to look at something, is nobody's
    # history, and must not push the real ones out.
    if Path(db.DB_PATH) != Path(db.DATA_DIR) / INSIDE or not is_on():
        return False
    now = now or datetime.now(timezone.utc)
    tried, error = db.get_setting(TRIED_SETTING_KEY), db.get_setting(ERROR_SETTING_KEY)
    conn = db.get_connection()
    anything = conn.execute("SELECT 1 FROM transactions LIMIT 1").fetchone()
    conn.close()
    if not anything:
        return False                        # just installed: nothing to lose yet
    if tried and now - datetime.fromisoformat(tried) < timedelta(hours=TRY_AGAIN_HOURS if error else EVERY_HOURS):
        return False
    try:
        make(now=now.astimezone().replace(tzinfo=None))
        error = ""
    except CantBackUp as exc:
        print(f"Backup: {exc}")
        error = str(exc)
    db.set_setting(TRIED_SETTING_KEY, now.isoformat())
    db.set_setting(ERROR_SETTING_KEY, error)
    return not error


def last_error():
    return db.get_setting(ERROR_SETTING_KEY) or None


def put_back(name):
    """
    Everything as it was in that one, bar the market data. The app has to be
    started again after it: pages may still hold what was. Raises CantBackUp,
    and then nothing has changed.
    """
    if name not in {one["name"] for one in kept()}:
        raise CantBackUp("That copy isn't in the folder any more.")
    where, daily = db.get_setting(FOLDER_SETTING_KEY, ""), is_on()
    with _ONE_AT_A_TIME, _scratch() as scratch:
        old = scratch / INSIDE
        try:
            with zipfile.ZipFile(folder() / name) as pack:
                pack.extract(INSIDE, scratch)
            back = sqlite3.connect(str(old))
        except (OSError, KeyError, zipfile.BadZipFile, sqlite3.Error) as exc:
            raise CantBackUp(f"That copy can't be opened ({exc}). Nothing was changed.")
        live = None
        try:
            _whole(back)
            there = {row[0] for row in back.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            if not {"transactions", "app_settings", "characters"} <= there:
                raise CantBackUp("That isn't a copy of this app's data. Nothing was changed.")
            _make(True, datetime.now())
            # Newer market data than it had: keep that. By the names of the
            # columns, since a table may have got some in the meantime.
            back.execute("ATTACH DATABASE ? AS now", (str(db.DB_PATH),))
            for table in there.intersection(LEFT_OUT):
                columns = [row[1] for row in back.execute(f"PRAGMA table_info({table})")]
                has = {row[1] for row in back.execute(f"PRAGMA now.table_info({table})")}
                both = ", ".join(c for c in columns if c in has)
                if both:
                    back.execute(f"INSERT OR REPLACE INTO {table} ({both}) SELECT {both} FROM now.{table}")
            back.commit()
            back.execute("DETACH DATABASE now")
            live = sqlite3.connect(str(db.DB_PATH), timeout=30)
            back.backup(live)
        except sqlite3.Error as exc:
            raise CantBackUp(f"It couldn't be put back ({exc}). Nothing was changed.")
        finally:
            back.close()
            if live is not None:
                live.close()
    db.run_schema_migrations()              # it may be from an older version
    # Where they go isn't part of what was: the copy just made would drop off
    # the list with the folder that is in.
    db.set_setting(FOLDER_SETTING_KEY, where)
    set_on(daily)
