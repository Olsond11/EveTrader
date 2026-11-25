import sys, types, os, time

import test_support
test_support.install_stubs()

# Force this process's local time zone to US/Eastern -- same mechanism
# The maintainer's own Windows machine uses (the OS's configured zone), just set via
# TZ + tzset() here since that's how a POSIX test sandbox simulates "the
# machine is set to a specific zone" without actually changing the host.
# time.tzset() is POSIX-only -- absent on Windows entirely -- so this
# process cannot have its local zone forced here. Rather than fail
# (which reads as "the app is broken" to anyone running the suite on
# Windows) this exits 2, which run_all.py reports as SKIP. Exiting 0
# would be worse than failing: a test that quietly does nothing while
# claiming to pass is exactly what this suite exists to prevent.
#
# The behaviour itself is still covered -- on Linux and macOS this runs
# in full. Only the simulation mechanism is unavailable here.
if not hasattr(time, "tzset"):
    print("SKIPPED: time.tzset() is POSIX-only and absent on this platform,")
    print("so the local time zone cannot be forced for this process.")
    print("This test runs in full on Linux and macOS.")
    sys.exit(2)

os.environ["TZ"] = "America/New_York"
time.tzset()

import trade_timing as tt

# --- 1. A transaction timestamped just after UTC midnight lands on the
# PREVIOUS calendar day in US Eastern (UTC-4 during EDT) -- this is
# exactly the case a naive UTC-only weekday reading would get wrong. ---
# 2026-09-02T02:00:00Z -> 2026-09-01T22:00:00 EDT: Wednesday in UTC,
# Tuesday in Eastern.
wd = tt._local_weekday_index("2026-09-02T02:00:00Z")
assert wd == 1, f"expected Tuesday (1) in Eastern, got weekday index {wd}"  # Monday=0
print("OK: _local_weekday_index shifts a near-UTC-midnight transaction back to the correct Eastern calendar day")

# --- 2. A transaction comfortably mid-UTC-day (unaffected by the ~4h Eastern offset) stays on the same day. ---
wd2 = tt._local_weekday_index("2026-09-02T16:00:00Z")  # 12:00 EDT, same Wednesday
assert wd2 == 2, f"expected Wednesday (2), got {wd2}"
print("OK: a transaction well inside the UTC day is unaffected by the Eastern offset and stays the same weekday")

# --- 3. market_history's date-only bucket (noon-UTC midpoint anchor)
# stays on the same calendar date once converted to Eastern, since a 4-5h
# offset never crosses noon UTC to the next/previous date. ---
mwd = tt._local_weekday_index_for_market_day("2026-09-02")  # Wednesday
assert mwd == 2, f"expected Wednesday (2), got {mwd}"
print("OK: _local_weekday_index_for_market_day's noon-UTC-anchor approach keeps the same calendar date under Eastern")

# --- 4. get_local_timezone_label reports a real Eastern abbreviation + a -04:00/-05:00 offset ---
label = tt.get_local_timezone_label()
assert "EDT" in label or "EST" in label, label
assert "-04:00" in label or "-05:00" in label, label
print(f"OK: get_local_timezone_label reports {label!r} -- a real Eastern zone name and UTC offset")

print()
print("ALL LOCAL-TIMEZONE CASES PASSED")
