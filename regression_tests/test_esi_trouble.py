"""
What the app does when EVE's servers are having a bad moment (2026-12-22).

Every case here is in the maintainer's log for the ten days before: a 504 on the names
endpoint that stopped skills, assets and blueprints from updating; a journal
refused eleven times in forty minutes; one bad page losing a thousand-page
market scan, 45 times; two threads saving the same login at once. None of
them were anybody's fault and none of them should have cost more than the
one request.
"""
import asyncio
import contextlib
import io
import os
import tempfile
import threading
import time
import types
from pathlib import Path

import test_support
test_support.install_stubs()
test_support.new_scratch_db()

import db
db.run_schema_migrations()

import aiohttp
import requests

import auth
import esi_client
import market_universe as mu

HTTPError = requests.exceptions.HTTPError
esi_client.RETRY_PAUSE_SECONDS = 0


class Reply:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}
        self.ok, self.text = status < 400, "<html>\n  Bad\n  Gateway</html>"

    def json(self):
        if self._body is None:
            raise ValueError("not json")
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise HTTPError(f"{self.status_code} error", response=self)


asked = []


def answering(*replies):
    """requests.get that gives these in turn, then keeps giving the last."""
    left = list(replies)
    asked.clear()

    def get(url, **kwargs):
        asked.append(url)
        reply = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(reply, Exception):
            raise reply
        return reply
    return get


def quietly(fn, *args, **kwargs):
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        result = fn(*args, **kwargs)
    return result, said.getvalue()


print("1. One request")
TOKEN = {"access_token": "x"}
requests.get = answering(Reply(503), Reply(200, [{"id": 1}], {"X-Pages": "1"}))
assert esi_client.fetch_all_pages("http://esi/journal", TOKEN) == [{"id": 1}] and len(asked) == 2
requests.get = answering(requests.exceptions.ReadTimeout("slow"), Reply(200, []))
assert esi_client.fetch_all_pages("http://esi/journal", TOKEN) == []
requests.get = answering(Reply(503))
try:
    esi_client.fetch_all_pages("http://esi/journal", TOKEN)
    raise SystemExit("an outage has to be reported in the end")
except HTTPError:
    assert len(asked) == 2, ("asked again once, not for ever", asked)
print("   a server error or a timeout is asked about once more")

requests.get = answering(Reply(429, headers={"Retry-After": "120"}))
with contextlib.suppress(HTTPError):
    esi_client.fetch_all_pages("http://esi/journal", TOKEN)
try:
    esi_client.fetch_all_pages("http://esi/journal", TOKEN)
    raise SystemExit("expected a refusal")
except esi_client.EsiRateLimited as exc:
    assert "pause" in str(exc)
assert len(asked) == 1, ("told to wait two minutes, it must not ask again at once", asked)
assert issubclass(esi_client.EsiRateLimited, requests.exceptions.RequestException), (
    "every sync step catches RequestException, so this has to be one")
requests.get = answering(Reply(200, []))
assert esi_client.fetch_all_pages("http://esi/transactions", TOKEN) == [], "and nothing else is held up by it"
esi_client._REFUSED_UNTIL["http://esi/journal"] = time.time() - 1
assert esi_client.fetch_all_pages("http://esi/journal", TOKEN) == []
print("   told to wait, it waits, and asks again when the time is up")

print("2. Names are only asked for when there isn't one")
conn = db.get_connection()
conn.executemany("INSERT INTO items (type_id, name) VALUES (?, ?)", [(34, "Tritanium"), (35, "type_id 35")])
conn.commit()
conn.close()
assert esi_client.unnamed_type_ids({34, 35, 36}) == {35, 36}
esi_client.store_items([{"id": 34, "name": "Renamed", "category": "inventory_type"},
                        {"id": 35, "name": "Pyerite", "category": "inventory_type"},
                        {"id": 99, "name": "A character", "category": "character"}])
conn = db.get_connection()
assert dict(conn.execute("SELECT type_id, name FROM items")) == {34: "Tritanium", 35: "Pyerite"}
conn.close()
import app as flaskapp
import app_routes.character_data as cd
flaskapp.fetch_item_names = lambda ids: (_ for _ in ()).throw(HTTPError("504 on names"))
flaskapp.fetch_character_skills = lambda *a: {"skills": [{"skill_id": 34, "trained_skill_level": 5, "skillpoints_in_skill": 1}]}
flaskapp.fetch_character_blueprints = flaskapp.fetch_character_assets = lambda *a: []
flaskapp.fetch_character_industry_jobs = lambda *a, **k: []
flaskapp._refresh_contracts = cd._refresh_contracts = lambda *a: None
stored = []
flaskapp.store_character_skills = lambda char, data: stored.append(char)
quietly(cd._refresh_industry_data, 1, TOKEN)
assert stored == [1], "the names service being down stopped a sync that needed no names"
print("   and an outage there no longer stops a sync that needed none")

print("3. The wallet's two halves are separate")
flaskapp.sync_character_orders = lambda *a: None
flaskapp.fetch_wallet_transactions = lambda *a: (_ for _ in ()).throw(HTTPError("503"))
flaskapp.fetch_wallet_journal = lambda *a: ["entry"]
journal = []
flaskapp.store_journal_entries = journal.append
cd._REFRESH["problems"] = []
_, said = quietly(cd._refresh_trading_data, 1, TOKEN)
assert journal == [["entry"]], "a wallet that couldn't be read cost the journal its turn"
assert cd._REFRESH["problems"] == ["trades"] and "Traceback" not in said, (cd._REFRESH, said)
print("   one failing does not cost the other its turn, and the page is told which")

print("4. Market history is limited to 100 a minute")
sent = []
esi_client._get = lambda url, **k: sent.append(1) or Reply(200, [])
esi_client._HISTORY_SENT.clear()
esi_client.HISTORY_REQUESTS_PER_MINUTE = 3
esi_client.HISTORY_PATIENCE_SECONDS = 0.1
for _ in range(3):
    esi_client.fetch_market_history(1, 34)
try:
    esi_client.fetch_market_history(2, 34)          # another region counts too
    raise SystemExit("the fourth should have been held back")
except esi_client.EsiRateLimited:
    pass
assert len(sent) == 3
waited = []
real_sleep, esi_client.time = time.sleep, types.SimpleNamespace(
    time=time.time, monotonic=lambda: time.monotonic() + sum(waited), sleep=waited.append)
with esi_client.willing_to_wait():
    esi_client.fetch_market_history(2, 34)
assert len(sent) == 4 and 50 < sum(waited) <= 60, waited
print("   a page is told no; a scan stands in line")
esi_client._get = lambda url, **k: Reply(429)
with contextlib.suppress(HTTPError):
    with esi_client.willing_to_wait():
        esi_client.fetch_market_history(2, 34)
esi_client._HISTORY_SENT.clear()
try:
    esi_client.fetch_market_history(3, 34)
    raise SystemExit("a refusal should hold every region back")
except esi_client.EsiRateLimited:
    pass
esi_client.time = time
print("   and a refusal holds them all back for a minute")

print("5. A market scan survives one bad page")


class Page:
    def __init__(self, status, body, pages=1):
        self.status, self._body, self.headers = status, body, {"X-Pages": str(pages)}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def json(self):
        return self._body

    def raise_for_status(self):
        if self.status >= 400:
            error = aiohttp.ClientResponseError(f"{self.status}")
            error.status = self.status
            raise error


class Session:
    def __init__(self, answer):
        self.answer, self.tries = answer, {}

    def get(self, url, params=None, headers=None, timeout=None):
        page = params["page"]
        self.tries[page] = self.tries.get(page, 0) + 1
        return self.answer(page, self.tries[page])


ORDER = {"order_id": 1, "type_id": 34, "location_id": 5, "price": 2.0, "volume_remain": 3, "min_volume": 1,
         "is_buy_order": False, "issued": "2026-12-22", "range": "region", "duration": 90,
         "system_id": 7, "volume_total": 9}
mu.PAGE_RETRY_SECONDS = 0


async def scan(session):
    return await mu.fetch_region_orders_async(session, 1, {}, asyncio.Semaphore(4))

session = Session(lambda page, n: Page(502, None) if page == 2 and n == 1 else Page(200, [ORDER], 3))
orders = asyncio.run(scan(session))
assert len(orders) == 3 and session.tries == {1: 1, 2: 2, 3: 1}, session.tries
assert set(orders[0]) == set(mu._ORDER_FIELDS), ("the fields nothing reads are not kept", orders[0])
print("   a page that fails is asked for again, by itself")
session = Session(lambda page, n: Page(404, None) if page == 3 else Page(200, [ORDER], 3))
assert len(asyncio.run(scan(session))) == 2 and session.tries[3] == 1
print("   a last page that has gone is an empty page, not a failed scan")


class SlowPage(Page):
    finished = 0

    async def __aenter__(self):
        await asyncio.sleep(0.1)
        SlowPage.finished += 1
        return self


def dead(page, n):
    return Page(502, None) if page == 2 else (Page if page == 1 else SlowPage)(200, [ORDER], 40)


async def failing():
    try:
        await scan_many(Session(dead))
    except aiohttp.ClientError:
        left = len(asyncio.all_tasks()) - 1         # all but this one
        await asyncio.sleep(0.2)
        return left, SlowPage.finished
    raise SystemExit("a page that never answers must fail the scan in the end")


async def scan_many(session):
    return await mu.fetch_region_orders_async(session, 1, {}, asyncio.Semaphore(50))

left, finished = asyncio.run(failing())
assert (left, finished) == (0, 0), ("the other pages went on asking after the scan had failed", left, finished)
print("   and when it does fail, the rest stop")

print("6. A lookup that failed is not an answer")
down = HTTPError("503", response=Reply(503))
gone = HTTPError("404", response=Reply(404))


def raising(exc):
    def fetch(*a, **k):
        asked.append(a)
        raise exc
    return fetch


def rows(sql):
    conn = db.get_connection()
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()

conn = db.get_connection()
mu._ensure_stations_table(conn), mu._ensure_systems_table(conn)
conn.commit()
conn.close()
asked.clear()
mu._fetch_station_info = mu._fetch_system_info = mu._fetch_route_jumps = raising(down)
mu.ensure_station_names_cached([60003760])
mu.ensure_system_security_cached([30000142])
mu.ensure_jump_counts_cached([(1, 2)])
mu.ensure_system_adjacency_cached([30000142])
mu.ensure_system_regions_cached([30000142])
for table in ("stations", "systems", "jump_routes", "system_adjacency_resolved", "system_constellations"):
    assert rows(f"SELECT * FROM {table}") == [], f"{table} kept an outage as an answer"
n = len(asked)
mu.ensure_station_names_cached([60003760])
assert len(asked) == n, "a page must not wait on the same dead lookup every time"
assert mu.get_station_name(60003760) == "Station #60003760"
print("   nothing is written down when ESI couldn't be asked, and it isn't asked again at once")
mu._FAILED_LOOKUPS.clear()
mu._fetch_station_info = lambda loc: {"name": "Jita IV - Moon 4", "system_id": 30000142}
mu.ensure_station_names_cached([60003760])
assert mu.get_station_name(60003760) == "Jita IV - Moon 4"
mu._fetch_route_jumps = raising(gone)
mu.ensure_jump_counts_cached([(1, 2)])
assert rows("SELECT jumps FROM jump_routes") == [(None,)], "but 'there is no route' IS an answer"
print("   a real answer, including 'no such thing', is")
mu._fetch_system_info = lambda sid: {"stargates": [7, 8], "stations": []}
mu._fetch_stargate_destination = lambda gate: 30000144 if gate == 7 else raising(down)()
mu.ensure_system_adjacency_cached([30000142])
assert rows("SELECT * FROM system_adjacency_resolved") == [], "one gate unknown is a neighbour missing for good"
print("   a system with a gate that couldn't be looked up is not marked finished")

print("7. Logins")
auth.TOKENS_DIR = Path(tempfile.mkdtemp()) / "tokens"
CHAR = 1001
fresh = lambda n: {"access_token": f"a{n}", "refresh_token": "r", "expires_at": time.time() + 1200}
expired = {"access_token": "old", "refresh_token": "r", "expires_at": 0}
renewals = []


def renew(refresh_token):
    renewals.append(1)
    time.sleep(0.05)
    return fresh(len(renewals))

auth._refresh_access_token = renew
auth.save_token(CHAR, expired)
got = []
threads = [threading.Thread(target=lambda: got.append(auth.get_token(CHAR, allow_interactive=False)["access_token"]))
           for _ in range(8)]
with contextlib.redirect_stdout(io.StringIO()):
    [t.start() for t in threads]
    [t.join() for t in threads]
assert got == ["a1"] * 8 and len(renewals) == 1, ("eight callers at once is one renewal", got, len(renewals))
print("   renewed once however many ask at the same moment")

real_replace, refusals = os.replace, [PermissionError(13, "in use")] * 2


def busy(a, b):
    if refusals:
        raise refusals.pop()
    real_replace(a, b)

auth.TOKEN_SAVE_PAUSE_SECONDS = 0
os.replace = busy
auth.save_token(CHAR, fresh("kept"))
assert auth.load_token(CHAR)["access_token"] == "akept"
auth.save_token(CHAR, expired)
os.replace = lambda a, b: (_ for _ in ()).throw(PermissionError(13, "in use"))
token, said = quietly(auth.get_token, CHAR, allow_interactive=False)
os.replace = real_replace
assert token["access_token"].startswith("a") and "Using it anyway" in said, (token, said)
assert [p.name for p in auth.TOKENS_DIR.iterdir()] == [f"{CHAR}.json"], "a login must not be left lying about in a .tmp"
print("   a file something else has open is waited for, and never costs the login")

logins = []
auth.login_via_browser = lambda: logins.append(1) or (CHAR, fresh("in"))
auth._refresh_access_token = lambda r: (_ for _ in ()).throw(RuntimeError("EVE SSO token endpoint returned 502"))
auth.save_token(CHAR, expired)
try:
    quietly(auth.get_token, CHAR, allow_interactive=True)
    raise SystemExit("expected the outage to be reported")
except RuntimeError as exc:
    assert "502" in str(exc) and not logins, "their login server being down is no reason to open a login page"
auth._refresh_access_token = lambda r: (_ for _ in ()).throw(auth.LoginRefused("invalid_grant"))
quietly(auth.get_token, CHAR, allow_interactive=True)
assert logins == [1]
print("   a login page only opens when logging in would help")
requests.post = lambda *a, **k: Reply(502)
auth.require_client_id = lambda: "id"
try:
    auth._post_token_request({})
except auth.LoginRefused:
    raise SystemExit("a 502 is not a refusal")
except RuntimeError as exc:
    assert "\n" not in str(exc), "one line of a gateway's error page is plenty"
requests.post = lambda *a, **k: Reply(400, {"error_description": "expired"})
try:
    auth._post_token_request({})
    raise SystemExit("expected a refusal")
except auth.LoginRefused as exc:
    assert "expired" in str(exc)
print("   and EVE saying no is told apart from EVE not answering")
assert auth.CallbackHandler.timeout, "a silent browser connection would hold up the real one"

print("8. The recipe import")
import sde_import

sde_import._RETRY_FALLBACK_SECONDS = 0
sde_import.random = types.SimpleNamespace(uniform=lambda a, b: 0)


class Site:
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), 0

    def get(self, url, timeout=None):
        self.asked += 1
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


async def imported(site):
    return await sde_import._fetch_json(site, "http://ref/blueprints/1", asyncio.Semaphore(1))

for trouble in (Page(503, None), Page(429, None), asyncio.TimeoutError(), aiohttp.ClientConnectionError("dropped")):
    site = Site(trouble, trouble, Page(200, {"ok": 1}))
    assert asyncio.run(imported(site)) == {"ok": 1} and site.asked == 3, (trouble, site.asked)
for trouble, tries in ((Page(503, None), 5), (Page(404, None), 1), (asyncio.TimeoutError(), 5)):
    site = Site(trouble)
    try:
        asyncio.run(imported(site))
        raise SystemExit("it has to be reported in the end")
    except (aiohttp.ClientError, asyncio.TimeoutError):
        assert site.asked == tries, (trouble, site.asked)
print("   one bad answer in five thousand doesn't throw the rest away")

print("ALL CASES PASSED")
