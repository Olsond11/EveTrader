"""
background_job.py

the maintainer, 2026-09-05: "do you have any idea on how to streamline the app...
kind of bloated and spread out." app.py had grown eight separate copies of
the same lock+status+thread shape -- one per background scan/cache-warm
(the hub-to-hub scanner's SCAN_PROGRESS, Station Trading, the Opportunities
and Trends cache warms, Top Movers, Best Days, the SDE import, and the
character-data refresh guard) -- each hand-rolled: a threading.Lock, a
status dict, sometimes a separate "last results" variable, a start_x()
function that checks/sets "running" under the lock then spawns a daemon
thread, and a worker() closure that stores the result and flips status to
"done" or "error" (with the lock re-acquired both times).

Four of those eight are genuinely identical in shape -- Top Movers, Best
Days, Station Trading, and the two cache-warm actions -- just
{status, message, updated_at} plus (for three of them) a separate result.
This class is that shape, written once. The other two -- the hub-to-hub
scanner's SCAN_PROGRESS (percent/ETA/step/hub-progress tracking woven
through scan_hub_against_all's own progress_callback) and SDE_IMPORT_STATUS
(a done/total/percent progress bar) -- are each their own genuinely
different shape and are NOT migrated onto this; forcing them in would make
this class more complicated for no real reduction in app.py's duplication,
since neither has a twin to be unified with.

Usage (see app.py's start_movers_scan/start_weekday_scan/
start_station_scan/start_opportunities_cache_warm/
start_trends_item_cache_warm for the real call sites):

    MOVERS_JOB = BackgroundJob()

    def start_movers_scan():
        return MOVERS_JOB.start(
            lambda: market_volatility.scan_top_movers(limit=20),
            running_message="Scanning curated event-linked items across all hubs...",
            done_message_fn=lambda result: f"Scanned {result['candidates_scored']} items.",
        )

    # in a route:
    status, results = MOVERS_JOB.snapshot()
"""
import threading
import time
import traceback


class BackgroundJob:
    """
    One lock-protected {status, message, updated_at} + last result, plus
    the start-a-daemon-thread-and-update-status-when-it-finishes machinery
    every one of app.py's simple background scans/cache-warms already
    hand-rolled. NOT for the two progress-bar-shaped jobs (the hub-to-hub
    scanner, the SDE import) -- see this module's docstring for why.
    """

    def __init__(self, idle_message="Ready"):
        self._lock = threading.Lock()
        self._status = {"status": "idle", "message": idle_message, "updated_at": None}
        self._result = None

    def start(self, work_fn, running_message, done_message_fn=None, error_message_fn=None,
              clear_result_on_error=False, clear_result_on_start=False, on_confirmed_start=None):
        """
        No-ops (returns False) if a previous call's thread is still
        running -- same "can't stack scans" guard every one of these sites
        already had. Otherwise marks this job "running" under the lock,
        then spawns a daemon thread that calls work_fn() (no arguments --
        whatever parameters the job needs are the caller's own closure,
        exactly like today's start_x_scan(...) wrapper functions already
        capture them) and, when it returns or raises, updates status/result
        under the lock again:

        - success: result = work_fn()'s return value, status "done",
          message = done_message_fn(result) if given else "Done."
        - failure: status "error", message = error_message_fn(exc) if
          given else f"Scan failed: {exc}" (matches most of these sites'
          existing wording; the two cache-warm jobs pass their own
          error_message_fn for "Cache warm failed:"/"Catalog load failed:"
          to keep their original wording unchanged)

        clear_result_on_error: the original blocks disagree with each
        other here and this preserves that rather than picking one -- Top
        Movers and Best Days keep showing their last successful result
        (with an error banner) if a later rescan fails, so their call
        leaves this False (the default); Station Trading's original code
        explicitly reset its result to None on error instead, so its call
        passes True. Not something this refactor changes either way, just
        makes explicit per-call rather than silently uniform.

        clear_result_on_start: a second, independent disagreement between
        the originals -- Station Trading's original code also wiped its
        result the moment a NEW scan started (not just on a later
        failure), so the page immediately drops back to its "run the
        scan" empty state for the whole duration of a rescan rather than
        showing stale results while it runs. Top Movers/Best Days never
        did this (they keep showing the last result throughout a rescan,
        swapping only once the new one lands). Defaults to False to match
        the more common behavior; Station Trading's call passes True.

        on_confirmed_start: an optional no-arg callback run WHILE STILL
        HOLDING THE LOCK, immediately after confirming this job isn't
        already running but before marking it "running" -- for the one
        caller (Station Trading) whose original code updated its own
        page-state (the "last params used" the form redisplays) inside the
        very same lock acquisition as the running-check, specifically so a
        request that gets refused (because a scan was already in
        progress) leaves that page-state untouched rather than overwriting
        it with the refused request's params. Most callers don't need
        this; it exists so this one caller's original atomicity doesn't
        have to be approximated with a separate, racy check-then-call.
        """
        with self._lock:
            if self._status["status"] == "running":
                return False
            if on_confirmed_start is not None:
                on_confirmed_start()
            if clear_result_on_start:
                self._result = None
            self._status["status"] = "running"
            self._status["message"] = running_message
            self._status["updated_at"] = time.time()

        def worker():
            try:
                result = work_fn()
                with self._lock:
                    self._result = result
                    self._status["status"] = "done"
                    self._status["message"] = done_message_fn(result) if done_message_fn else "Done."
                    self._status["updated_at"] = time.time()
            except Exception as exc:
                # The page gets one line of this. The log gets all of it.
                traceback.print_exc()
                with self._lock:
                    if clear_result_on_error:
                        self._result = None
                    self._status["status"] = "error"
                    self._status["message"] = (
                        error_message_fn(exc) if error_message_fn else f"Scan failed: {exc}"
                    )
                    self._status["updated_at"] = time.time()

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        return True

    def say(self, message):
        """Replace the running message, for work that takes long enough to wonder about."""
        with self._lock:
            if self._status["status"] == "running":
                self._status["message"] = message
                self._status["updated_at"] = time.time()

    def snapshot(self):
        """
        (status_dict, result), one lock acquisition -- mirrors exactly the
        `with LOCK: status = dict(STATUS); results = RESULTS` every route
        in app.py already did, so call sites barely change.
        """
        with self._lock:
            return dict(self._status), self._result

    def status_only(self):
        """Convenience for the routes that never touch the result (the two
        cache-warm actions have none worth exposing)."""
        with self._lock:
            return dict(self._status)

    def snapshot_with(self, extra_read_fn):
        """
        (status_dict, result, extra_read_fn()) -- for the one caller
        (Station Trading's page route) that needs one more piece of
        EXTERNAL state read atomically alongside this job's own
        status/result, because on_confirmed_start (see start() above)
        mutates that same external state inside this job's lock. Without
        this, a page load could -- in principle, on an extremely narrow
        timing window -- read a freshly-updated hub name next to a
        not-yet-updated result, mislabeling it (the exact class of bug
        the hub-to-hub scanner's own LAST_SCAN_PARAMS tracking was built
        to prevent, see app.py). Most callers don't need this; snapshot()
        covers them.
        """
        with self._lock:
            return dict(self._status), self._result, extra_read_fn()
