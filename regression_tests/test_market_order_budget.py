"""
Staying out of ESI's market-order rate limit, and getting out once in it.

MEASURED, not inferred. The maintainer ran a single request from his own machine on
2026-12-17 while every market scan was failing:

    429
    {'Retry-After': '1', 'X-Ratelimit-Group': 'market-order',
     'X-Ratelimit-Limit': '12000/15m', 'X-Ratelimit-Remaining': '0'}

12,000 tokens per 15 minutes, in a FLOATING window -- tokens return as
individual requests age out, so recovery happens only while you are NOT
spending. Per ESI's rate-limiting docs a 2XX costs 2 tokens, a 304 costs
1, and a 4XX costs FIVE.

THE PRICING IS THE TRAP, and it is why three rounds of fixes aimed at
request volume did not stop the error. A refused request costs two and a
half times a successful one. The warm fetched pages concurrently and each
one backed off and retried three times on its own, so a single failed
warm spent hundreds of tokens learning the same fact twenty times over --
and spent it out of the budget that recovery depends on. The client could
pin itself at zero indefinitely, which from the outside looks exactly like
a server problem.

So the budget is READ from every response and the refusal is SHARED: the
first 429 stops everything else before it asks.

NOT TESTED HERE: the real numbers. 12000/15m is CCP's to change, and a
test that hardcoded it would be asserting a fact about their servers.
What is asserted is the behaviour when they say no.
"""
import sys
import time
import types

import test_support
test_support.install_stubs()

import market_universe as mu

failures = []


def check(label, condition, detail=""):
    if condition:
        print(f"   OK  {label}")
    else:
        print(f"   FAIL {label}")
        if detail:
            print(f"        {detail}")
        failures.append(label)


def reset():
    with mu._RATE_LIMIT_LOCK:
        mu._LAST_SCAN_FAILURE.update({"at": None, "reason": None})
        mu._RATE_LIMIT_STATE.update({"remaining": None, "remaining_at": None, "limit": None,
                                     "group": None, "observed_at": None,
                                     "limited_until": 0.0})


# The maintainer's own headers, verbatim.
REFUSED = {"Retry-After": "1", "X-Ratelimit-Group": "market-order",
           "X-Ratelimit-Limit": "12000/15m", "X-Ratelimit-Remaining": "0"}
HEALTHY = {"X-Ratelimit-Group": "market-order",
           "X-Ratelimit-Limit": "12000/15m", "X-Ratelimit-Remaining": "11840"}

print("=" * 72)
print("1. The budget is read from EVERY response, not just refusals")
print("=" * 72)

reset()
mu.note_rate_limit(HEALTHY, 200)
state = mu.rate_limit_state()
check("a healthy response records what is left",
      state["remaining"] == 11840 and state["limit"] == "12000/15m",
      f"got {state!r} -- knowing the budget is LOW is the only way anything "
      "can slow down before it is gone, which is what ESI's own guidance asks")
check("and does not claim we are limited",
      state["limited_for"] == 0 and mu.limited_for_seconds() == 0,
      f"got {state!r}")

print("=" * 72)
print("2. A refusal is recorded with ITS OWN wait, and shared")
print("=" * 72)

reset()
mu.note_rate_limit(REFUSED, 429)
check("the refusal sets a wait for everybody",
      0 < mu.limited_for_seconds() <= 1.0,
      f"limited_for_seconds()={mu.limited_for_seconds()!r} against Retry-After: 1")
check("remaining is recorded as zero",
      mu.rate_limit_state()["remaining"] == 0,
      f"got {mu.rate_limit_state()!r}")

# A later, LONGER refusal must win; a later shorter one must not shorten
# the wait, or one lucky page would release the rest to go spend again.
mu.note_rate_limit({**REFUSED, "Retry-After": "30"}, 429)
longer = mu.limited_for_seconds()
check("a longer wait replaces a shorter one", longer > 25, f"{longer!r}")
mu.note_rate_limit({**REFUSED, "Retry-After": "1"}, 429)
check("but a shorter one does not cut it short",
      mu.limited_for_seconds() > 25,
      f"{mu.limited_for_seconds()!r} -- one page being told 1s must not send "
      "the others back in while the group is still refusing")

# A 429 with no Retry-After still has to produce a wait.
reset()
mu.note_rate_limit({"X-Ratelimit-Remaining": "0"}, 429)
check("a refusal without Retry-After still waits",
      mu.limited_for_seconds() > 0,
      f"{mu.limited_for_seconds()!r} -- the fallback exists for this")

print("=" * 72)
print("2b. A wait shorter than the request is not a wait")
print("=" * 72)

# Retry-After can be a fraction of a second. Blocking on one costs more
# to report than to serve -- and the refusal said "wait 0s", which reads
# as a bug rather than a rate limit. Found when the new gate tripped an
# existing test whose stub answered Retry-After: 0.01.
reset()
mu.note_rate_limit({**REFUSED, "Retry-After": "0.01"}, 429)
check("a sub-second wait reports as clear",
      mu.limited_for_seconds() == 0,
      f"{mu.limited_for_seconds()!r} -- anything that rounds to '0s' in a "
      "message must not be refusing calls")
check("the epsilon is smaller than a real Retry-After of 1s",
      0 < mu._RATE_LIMIT_CLEAR_EPSILON_SECONDS < 1.0,
      f"{mu._RATE_LIMIT_CLEAR_EPSILON_SECONDS!r} -- at 1s or above it would "
      "swallow the shortest wait ESI actually sends")

reset()
mu.note_rate_limit({**REFUSED, "Retry-After": "1"}, 429)
check("...but a one-second wait is still honoured",
      mu.limited_for_seconds() > 0,
      f"{mu.limited_for_seconds()!r} -- ESI sent exactly this to the maintainer")

print("=" * 72)
print("3. While limited, NOTHING is requested")
print("=" * 72)

# The expensive mistake: a request made while refused is a 4XX at five
# tokens. Twenty pages each discovering that separately is how a failed
# warm made things worse.
import market_browser

reset()
mu.note_rate_limit(REFUSED, 429)
mu.note_rate_limit({**REFUSED, "Retry-After": "60"}, 429)

sent = []
real_get = market_browser.requests.get
market_browser.requests.get = lambda url, params=None, timeout=None: sent.append(url)
try:
    try:
        market_browser.fetch_region_order_book(10000032, 34)
        raised = None
    except Exception as exc:                       # noqa: BLE001
        raised = exc
finally:
    market_browser.requests.get = real_get

check("the per-item fetch refuses without sending anything",
      sent == [] and isinstance(raised, market_browser.RateLimited),
      f"sent={sent!r} raised={raised!r} -- a 4XX costs 5 tokens, the most "
      "expensive way to learn something already known")
check("and says how long to wait",
      "wait" in str(raised) and "Nothing was requested" in str(raised),
      f"{raised!r}")
print(f"      {raised}")

print("=" * 72)
print("4. A full scan is not started on a spent budget")
print("=" * 72)

import asyncio

reset()
mu.note_rate_limit({**REFUSED, "Retry-After": "120"}, 429)
try:
    asyncio.run(mu.build_all_hub_caches_async())
    refused = None
except mu.MarketOrdersRateLimited as exc:
    refused = exc
except Exception as exc:                           # noqa: BLE001
    refused = exc
check("a limited warm is refused up front",
      isinstance(refused, mu.MarketOrdersRateLimited),
      f"got {refused!r} -- hundreds of pages on an empty bucket buys a "
      "part-finished cache and starves the interactive screens")
check("and the message explains how it recovers",
      "refills" in str(refused) or "idle" in str(refused),
      f"{refused!r}")
print(f"      {refused}")

# ...and on a LOW but not refused budget, which is the case that actually
# precedes a lockout.
reset()
mu.note_rate_limit({**HEALTHY, "X-Ratelimit-Remaining": "300"}, 200)
try:
    asyncio.run(mu.build_all_hub_caches_async())
    low = None
except mu.MarketOrdersRateLimited as exc:
    low = exc
except Exception as exc:                           # noqa: BLE001
    low = exc
check("a nearly-empty budget also stops the scan before it starts",
      isinstance(low, mu.MarketOrdersRateLimited)
      and "300" in str(low),
      f"got {low!r} against a floor of {mu.WARM_TOKEN_FLOOR}")
check("the floor leaves room for the interactive screens",
      0 < mu.WARM_TOKEN_FLOOR < 12_000,
      f"{mu.WARM_TOKEN_FLOOR!r} -- a floor of zero is no floor, and one at "
      "the whole budget never lets a scan run")

# A HEALTHY budget must not be blocked. A gate that refuses everything is
# indistinguishable from an outage, and would be a worse bug than the one
# it prevents.
reset()
mu.note_rate_limit(HEALTHY, 200)
check("a healthy budget does not block the scan",
      mu.limited_for_seconds() == 0
      and mu.rate_limit_state()["remaining"] > mu.WARM_TOKEN_FLOOR,
      f"got {mu.rate_limit_state()!r}")

print("=" * 72)
print("4b. The ASYNC fetcher -- the path that actually caused this")
print("=" * 72)

# NOTHING DROVE THIS FUNCTION BEFORE. Revert-testing found both the
# shared refusal and the header reading could be deleted from
# _fetch_json_with_etag without a single test noticing -- in the one
# place whose twenty concurrent pages are what emptied the bucket. The
# cases above only ever exercised the synchronous per-item path and the
# warm's pre-flight.
#
# aiohttp is stubbed out in the suite, so the session is a hand-rolled
# double: get() returns an async context manager over one response.
class _FakeResponse:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self._body = body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self):
        return self._body

    def raise_for_status(self):
        if self.status >= 400:
            raise AssertionError(f"raise_for_status on {self.status}")


class _FakeSession:
    def __init__(self, response):
        self._response = response
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(params)
        return self._response


class _Semaphore:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


async def _fetch(session):
    return await mu._fetch_json_with_etag(
        session, "https://esi.evetech.net/latest/markets/10000032/orders/",
        {"order_type": "all", "page": 1}, {}, _Semaphore())


# (a) limited -> no request is made at all
reset()
mu.note_rate_limit({**REFUSED, "Retry-After": "90"}, 429)
session = _FakeSession(_FakeResponse(200, HEALTHY, [{"price": 1.0}]))
try:
    asyncio.run(_fetch(session))
    outcome = None
except mu.MarketOrdersRateLimited as exc:
    outcome = exc
except Exception as exc:                           # noqa: BLE001
    outcome = exc
check("a limited page is refused before it is sent",
      isinstance(outcome, mu.MarketOrdersRateLimited) and session.calls == [],
      f"raised {outcome!r}, calls {session.calls!r} -- twenty pages each "
      "spending 5 tokens to learn this is what pinned the bucket at zero")

# (b) a healthy response records the budget
reset()
session = _FakeSession(_FakeResponse(200, HEALTHY, [{"price": 1.0}]))
body, _headers = asyncio.run(_fetch(session))
check("a served page records what is left",
      mu.rate_limit_state()["remaining"] == 11840 and body == [{"price": 1.0}],
      f"state {mu.rate_limit_state()!r} body {body!r} -- without this the warm "
      "runs blind right up to the moment it is refused")

# (c) a refusal mid-run sets the wait for everything behind it
reset()
session = _FakeSession(_FakeResponse(429, {**REFUSED, "Retry-After": "45"}, []))

# The backoff sleeps for real, and Retry-After here is 45s: without this
# the case waits over two minutes (three retries) before asserting
# anything. Patched rather than shortened, because a Retry-After small
# enough to wait out would fall under the clear-epsilon and test nothing.
_real_sleep = mu.asyncio.sleep
_slept = []


async def _no_wait(seconds):
    _slept.append(seconds)


mu.asyncio.sleep = _no_wait
try:
    try:
        asyncio.run(_fetch(session))
        refused_mid_run = None
    except Exception as exc:                       # noqa: BLE001
        refused_mid_run = exc
finally:
    mu.asyncio.sleep = _real_sleep

check("a refused page tells the rest of the run to stop",
      mu.limited_for_seconds() > 40,
      f"{mu.limited_for_seconds()!r} -- the whole point of sharing it")
check("and its own retry gives up against the shared answer",
      isinstance(refused_mid_run, mu.MarketOrdersRateLimited)
      and len(session.calls) == 1,
      f"raised {refused_mid_run!r} after {len(session.calls)} call(s) -- the "
      "retry loop should hit the gate on its next turn rather than spending "
      "5 more tokens")
print(f"      backed off {_slept!r}s, then stopped at the gate")

# (d) THE MESSAGE WHEN A PAGE EXHAUSTS ITS OWN RETRIES. This is the one
# The maintainer kept pasting: "429, message='Too Many Requests', url='...page=49'",
# which names a page and says nothing about what to do. Reaching it needs
# a Retry-After UNDER the clear-epsilon -- otherwise the shared gate stops
# the retry loop first, which is case (c).
reset()
session = _FakeSession(_FakeResponse(429, {**REFUSED, "Retry-After": "0.01"}, []))
mu.asyncio.sleep = _no_wait
try:
    try:
        asyncio.run(_fetch(session))
        exhausted = None
    except Exception as exc:                       # noqa: BLE001
        exhausted = exc
finally:
    mu.asyncio.sleep = _real_sleep

check("an exhausted page raises MarketOrdersRateLimited, not aiohttp's error",
      isinstance(exhausted, mu.MarketOrdersRateLimited),
      f"raised {type(exhausted).__name__}: {exhausted!r}")
check("and its message says what happened, not which URL",
      "budget ran out" in str(exhausted) and "http" not in str(exhausted),
      f"{exhausted!r} -- a page number is not something anyone can act on")
check("after exactly the agreed number of attempts",
      len(session.calls) == mu.MAX_RATE_LIMIT_RETRIES + 1,
      f"{len(session.calls)} attempts")
print(f"      {exhausted}")

print("=" * 72)
print("4c. A failed scan keeps what it learned, and probes before starting")
print("=" * 72)

# The maintainer, 2026-12-18: refused at PAGE 49 of The Forge -- so the scan began
# with budget and ran out partway. Two things made that worse than it had
# to be.
import pathlib
import tempfile as _tempfile

# _FakeResponse and reset() come from case 4b above; this case depends on
# running after it.

# (a) THE ETAGS OF A FAILED RUN. _save_etag_cache sat after the gather, so
# a run refused at page 49 discarded what its first 48 pages had earned --
# and the next attempt paid 2 tokens apiece for pages that would have
# cost 1 as 304s. A failing warm made the next warm twice as expensive,
# out of a budget that only refills while idle.
etag_path = pathlib.Path(_tempfile.mkdtemp()) / "etags.json"
real_load, real_save = mu._load_etag_cache, mu._save_etag_cache
saved = {}


def _fake_load(*a, **k):
    return {"https://esi.evetech.net/latest/markets/10000002/orders/?page=1":
            {"etag": "earned-earlier", "body": []}}


def _fake_save(cache, cache_path=None):
    saved.clear()
    saved.update(cache)


class _BoomSession:
    def __init__(self):
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append(params)
        raise AssertionError("the probe should not have been reached")

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


reset()
mu.note_rate_limit(HEALTHY, 200)          # budget known and healthy
mu._load_etag_cache = _fake_load
mu._save_etag_cache = _fake_save
real_session = mu.aiohttp.ClientSession
mu.aiohttp.ClientSession = lambda *a, **k: _BoomSession()
try:
    try:
        asyncio.run(mu.build_all_hub_caches_async())
    except Exception:
        pass
finally:
    mu.aiohttp.ClientSession = real_session
    mu._load_etag_cache, mu._save_etag_cache = real_load, real_save

check("a failed scan still writes its ETag cache",
      saved, "nothing saved -- the next attempt re-fetches at 2 tokens a page "
             "what it could have had for 1")
check("and does NOT prune it down to the pages it reached",
      "https://esi.evetech.net/latest/markets/10000002/orders/?page=1" in saved,
      f"saved {list(saved)!r} -- pruning a partial run deletes the ETags for "
      "every page it never got to, which is the same loss by another route")

# (b) THE PROBE. The floor can only act on what some response has said,
# and a freshly started process has been told nothing -- so the first
# scan after a restart charged in blind. One page answers it for 2 tokens.
probe_calls = []


class _ProbeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def get(self, url, params=None, headers=None, timeout=None):
        probe_calls.append((url, params))
        # Answer the probe with a budget UNDER the floor, so the scan must
        # stop right here rather than walk five regions.
        return _FakeResponse(200, {**HEALTHY, "X-Ratelimit-Remaining": "120"},
                             [{"price": 1.0}])


reset()                                    # remaining is None: nothing known
mu._load_etag_cache = lambda *a, **k: {}
mu._save_etag_cache = lambda *a, **k: None
mu.aiohttp.ClientSession = lambda *a, **k: _ProbeSession()
try:
    try:
        asyncio.run(mu.build_all_hub_caches_async())
        probed = None
    except mu.MarketOrdersRateLimited as exc:
        probed = exc
    except Exception as exc:                       # noqa: BLE001
        probed = exc
finally:
    mu.aiohttp.ClientSession = real_session
    mu._load_etag_cache, mu._save_etag_cache = real_load, real_save

check("an unknown budget is probed with a single page",
      len(probe_calls) == 1 and probe_calls[0][1]["page"] == 1,
      f"calls {probe_calls!r} -- the alternative is finding out at page 49")
check("and a short budget stops the scan there",
      isinstance(probed, mu.MarketOrdersRateLimited) and "120" in str(probed),
      f"got {probed!r}")
print(f"      {probed}")

print("=" * 72)
print("4d. Every scan says what it cost")
print("=" * 72)

# The maintainer, 2026-12-18: "Would that help with the recent issues?" -- a fair
# question that could not be answered, because nothing recorded what a
# scan spends. Three rounds of fixes had gone out on arithmetic over
# assumptions. The point of this line is to replace the next guess with a
# number, so it has to appear on the FAILURE path above all.
import io
import contextlib

# Tokens are derived from the budget delta rather than counted per
# request, so the figure cannot drift from ESI's own pricing -- and the
# tokens-per-page ratio reports the 304 mix for free.
buffer = io.StringIO()
with contextlib.redirect_stdout(buffer):
    mu._log_warm_budget(11_900, 11_480, 213, 8.4, True)
line = buffer.getvalue()
check("a finished scan reports pages, time and budget",
      "213 distinct page" in line and "11,900 -> 11,480" in line
      and "8.4s" in line,
      f"got {line!r}")
check("and the tokens it spent, per page, flagged as an upper bound",
      "420 tokens" in line and "1.97/page" in line and "upper bound" in line,
      f"got {line!r} -- anything else spending at the same time is inside "
      "that delta, and overstating a scan's cost is the safe direction")
print(f"      {line.strip()}")

buffer = io.StringIO()
with contextlib.redirect_stdout(buffer):
    mu._log_warm_budget(2_000, 0, 49, 12.0, False)
failed_line = buffer.getvalue()
check("a FAILED scan says how far it got",
      "FAILED" in failed_line and "49 distinct page" in failed_line,
      f"got {failed_line!r} -- this is the informative case: how far it got "
      "before running out is what says whether a scan is affordable")
print(f"      {failed_line.strip()}")

# A SCAN CANNOT SPEND MORE THAN 2 TOKENS A PAGE -- 2 for a 2XX, 1 for a
# 304. The failure line above divides out to 40/page, which is not a rate
# but evidence that something else was spending in the same window. The
# first version printed it as though a page had cost 40 tokens, which is
# the kind of number that sends the next person measuring the wrong
# thing.
check("an impossible per-page rate is explained, not printed",
      "40.82" not in failed_line and "more than 2/page" in failed_line,
      f"got {failed_line!r}")

# Unknown budget must not print nonsense: before the first response of a
# session there is nothing to subtract.
buffer = io.StringIO()
with contextlib.redirect_stdout(buffer):
    mu._log_warm_budget(None, None, 0, 0.1, False)
unknown_line = buffer.getvalue()
check("an unknown budget says unknown rather than a fake number",
      "unknown" in unknown_line and "tokens" not in unknown_line,
      f"got {unknown_line!r}")

# And it can never be the thing that breaks a scan.
try:
    with contextlib.redirect_stdout(io.StringIO()):
        mu._log_warm_budget("nonsense", object(), -1, None, True)
    survived = True
except Exception as exc:                           # noqa: BLE001
    survived = False
    print(f"        raised: {exc!r}")
check("and it never raises, whatever it is handed",
      survived,
      "a diagnostic at the end of a scan must not fail the scan that earned "
      "the data")

print("=" * 72)
print("4e. ...and the scan itself actually writes that line")
print("=" * 72)

# THE WIRING, not the formatter. Case 4d calls _log_warm_budget directly,
# so it kept passing with the call deleted from build_all_hub_caches_async
# altogether -- revert-testing caught that, and it is the whole point of
# the change: the number has to reach the maintainer's log file, not merely be
# formattable.
def _order(type_id, price, location_id=60003760, is_buy=False):
    return {"order_id": type_id * 10, "type_id": type_id, "price": price,
            "location_id": location_id, "is_buy_order": is_buy,
            "volume_remain": 500, "volume_total": 500, "min_volume": 1,
            "duration": 90, "issued": "2026-12-01T00:00:00Z", "range": "station",
            "system_id": 30000142}


class _ServingSession:
    """Answers every page with one tiny, well-formed order book."""

    def __init__(self, headers):
        self.headers = headers
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, params))
        return _FakeResponse(200, self.headers,
                             [_order(34, 5.0), _order(34, 4.0, is_buy=True)])


reset()
serving = _ServingSession({**HEALTHY, "X-Ratelimit-Remaining": "11500"})
mu._load_etag_cache = lambda *a, **k: {}
mu._save_etag_cache = lambda *a, **k: None
mu.aiohttp.ClientSession = lambda *a, **k: serving
logged = io.StringIO()
try:
    with contextlib.redirect_stdout(logged):
        asyncio.run(mu.build_all_hub_caches_async())
    completed = True
except Exception as exc:                           # noqa: BLE001
    completed = False
    print(f"        scan raised: {exc!r}")
finally:
    mu.aiohttp.ClientSession = real_session
    mu._load_etag_cache, mu._save_etag_cache = real_load, real_save

out = logged.getvalue()
check("a completed scan writes its cost line",
      completed and "Market scan finished" in out,
      f"completed={completed} output={out.strip()[:200]!r}")
# DISTINCT pages, which is one fewer than the request count: the probe
# fetches page 1 of the first region and the walk fetches it again (as a
# 304, thanks to the ETag the probe earned). Asserting the request count
# here would be asserting that the probe does NOT happen.
distinct_pages = len({(url, params["page"]) for url, params in serving.calls})
check("naming the distinct pages it walked",
      completed and f"{distinct_pages} distinct page" in out,
      f"{len(serving.calls)} requests over {distinct_pages} distinct pages, "
      f"output {out.strip()[:200]!r}")
check("and the request count exceeds it by exactly the probe",
      len(serving.calls) == distinct_pages + 1,
      f"{len(serving.calls)} requests vs {distinct_pages} pages -- the probe "
      "re-reads one page, and nothing else should be duplicated")
for line in out.splitlines():
    if "Market scan" in line:
        print(f"      {line.strip()}")

# And on the failure path, which is the one worth having.
reset()
mu.note_rate_limit(HEALTHY, 200)
mu._load_etag_cache = lambda *a, **k: {}
mu._save_etag_cache = lambda *a, **k: None
mu.aiohttp.ClientSession = lambda *a, **k: _BoomSession()
logged = io.StringIO()
try:
    with contextlib.redirect_stdout(logged):
        try:
            asyncio.run(mu.build_all_hub_caches_async())
        except Exception:
            pass
finally:
    mu.aiohttp.ClientSession = real_session
    mu._load_etag_cache, mu._save_etag_cache = real_load, real_save

failed_out = logged.getvalue()
check("a failed scan writes one too",
      "Market scan FAILED" in failed_out,
      f"output {failed_out.strip()[:200]!r} -- this is the case that says "
      "whether a scan is affordable at all")

print("=" * 72)
print("4f. A low reading expires -- it must not lock scanning out for good")
print("=" * 72)

# The maintainer, 2026-12-22: "Cache warm failed: only 1377 of ESI's market-order
# budget is left" -- the same 1,377 for eight hours. Refused scans make
# no request, so nothing ever replaced the number they were refused on.


def _scan(session):
    """(exception or None, log) from one scan against a fake ESI."""
    mu._load_etag_cache = lambda *a, **k: {}
    mu._save_etag_cache = lambda *a, **k: None
    mu.aiohttp.ClientSession = lambda *a, **k: session
    out, raised = io.StringIO(), None
    try:
        with contextlib.redirect_stdout(out):
            asyncio.run(mu.build_all_hub_caches_async())
    except Exception as exc:                       # noqa: BLE001
        raised = exc
    finally:
        mu.aiohttp.ClientSession = real_session
        mu._load_etag_cache, mu._save_etag_cache = real_load, real_save
    return raised, out.getvalue()


def _age_reading(seconds):
    with mu._RATE_LIMIT_LOCK:
        mu._RATE_LIMIT_STATE["remaining_at"] -= seconds


LOW = {**HEALTHY, "X-Ratelimit-Remaining": "1377"}

reset()
mu.note_rate_limit(LOW, 200)
session = _ServingSession({**HEALTHY, "X-Ratelimit-Remaining": "11500"})
raised, _out = _scan(session)
check("a low reading from just now still refuses, without asking",
      isinstance(raised, mu.MarketOrdersRateLimited) and not session.calls,
      f"got {raised!r} after {len(session.calls)} request(s)")

_age_reading(15 * 60)
raised, _out = _scan(session)
check("the same reading fifteen minutes later is asked again, and scans",
      raised is None and session.calls,
      f"got {raised!r} after {len(session.calls)} request(s)")

reset()
mu.note_rate_limit(LOW, 200)
_age_reading(15 * 60)
mu.note_rate_limit({}, 502)                # a response with no budget header
session = _ServingSession({**HEALTHY, "X-Ratelimit-Remaining": "11500"})
raised, _out = _scan(session)
check("a response without the header does not make an old number look new",
      raised is None, f"got {raised!r}")

reset()
mu.note_rate_limit(LOW, 200)
_age_reading(15 * 60)
session = _ServingSession({**HEALTHY, "X-Ratelimit-Remaining": "900"})
raised, _out = _scan(session)
check("asked again and STILL low: refused on the new number, for one page",
      isinstance(raised, mu.MarketOrdersRateLimited) and "900" in str(raised)
      and len(session.calls) == 1,
      f"got {raised!r} after {len(session.calls)} request(s)")
raised, _out = _scan(session)
check("and the next caller gets the same plain reason, at no cost",
      isinstance(raised, mu.MarketOrdersRateLimited) and len(session.calls) == 1,
      f"got {raised!r} after {len(session.calls)} request(s)")

print("=" * 72)
print("4g. One failed scan is not repeated by everyone waiting for it")
print("=" * 72)


class _FailingSession(_ServingSession):
    def get(self, url, params=None, headers=None, timeout=None):
        self.calls.append((url, params))
        raise ConnectionError("ESI went away")


reset()
session = _FailingSession(HEALTHY)
raised, out = _scan(session)
check("the log says WHY a scan failed",
      "ESI went away" in out and "ConnectionError" in out, f"logged {out!r}")
first = len(session.calls)
raised, _out = _scan(session)
check("the next caller in the queue is told, and requests nothing",
      isinstance(raised, mu.MarketScanJustFailed)
      and "ESI went away" in str(raised) and len(session.calls) == first,
      f"got {raised!r}, {len(session.calls) - first} further request(s)")
print(f"      {raised}")

mu._LAST_SCAN_FAILURE["at"] -= mu.SCAN_FAILURE_COOLDOWN_SECONDS + 1
raised, _out = _scan(_ServingSession(HEALTHY))
check("a minute later a scan may run again", raised is None, f"got {raised!r}")
check("and a success clears the failure", mu._LAST_SCAN_FAILURE["at"] is None)

print("=" * 72)
print("5. Concurrency is named once, and is not the old burst")
print("=" * 72)

check("the warm's concurrency has a single name",
      isinstance(mu.WARM_MAX_CONCURRENT_REQUESTS, int)
      and mu.WARM_MAX_CONCURRENT_REQUESTS > 0,
      f"{mu.WARM_MAX_CONCURRENT_REQUESTS!r}")
check("and it is below the 20 that was bursting",
      mu.WARM_MAX_CONCURRENT_REQUESTS < 20,
      f"{mu.WARM_MAX_CONCURRENT_REQUESTS!r} -- 12,000 tokens per 15 minutes is "
      "about 13 a second, or six successful pages; twenty in flight asks for a "
      "multiple of that every round trip")
source = __import__("inspect").getsource(mu)
check("both entry points use that name rather than a literal",
      "max_concurrent_requests=20" not in source,
      "a hardcoded 20 left behind is a second opinion about concurrency")

print("=" * 72)
print("6. Recording the budget never breaks the request it rode in on")
print("=" * 72)

# This runs inside the response handler of every market-order call,
# including the ones a user is waiting on. Junk headers are not worth an
# error page.
reset()
for headers in ({}, {"X-Ratelimit-Remaining": "not a number"},
                {"X-Ratelimit-Remaining": None}, {"Retry-After": "soon"}):
    try:
        mu.note_rate_limit(headers, 429)
        mu.note_rate_limit(headers, 200)
        ok = True
    except Exception as exc:                       # noqa: BLE001
        ok = False
        print(f"        raised on {headers!r}: {exc!r}")
    check(f"survives {headers!r}", ok)
check("and a 429 with an unreadable Retry-After still waits",
      mu.limited_for_seconds() > 0,
      f"{mu.limited_for_seconds()!r}")

print()
if failures:
    print(f"{len(failures)} CASE(S) FAILED: {failures}")
    sys.exit(1)
print("ALL CASES PASSED")
