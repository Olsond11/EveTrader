"""
One unresolvable type_id must not cost 999 good names.

The maintainer, 2026-10-26, re-importing the SDE to pick up max_production_limit:

    3476 unnamed type_id(s), fetching...
    WARNING: name backfill failed (404 ... /universe/names/) -- sde_*
    tables are still fully written, just some type_ids may show without
    a name until the next successful sync.

/universe/names/ 404s the WHOLE request when a single id in it can't be
resolved, and fetch_item_names posts up to 1,000 at a time. So one dead
type_id took every other name in its batch with it. He confirmed the
endpoint itself was healthy -- `fetch_item_names([34])` returned
Tritanium -- which is what narrowed it to this.

It is not only the SDE import: the asset and blueprint syncs post batches
built straight from ESI's own data through the same function, and a
missing name is invisible until you happen to look at the one row that
has none.

NO NETWORK HERE. requests.post is replaced with a fake ESI that knows
which ids are real, so the test is about the batching strategy rather
than about what ESI happened to hold today.
"""
import test_support
test_support.install_stubs()

import esi_client

REAL = set(range(1000, 1200))        # 200 resolvable ids
DEAD = {1_300_001, 1_300_002}        # two ESI will not resolve

calls = []


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload or []

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise AssertionError(f"raise_for_status on {self.status_code} -- a "
                                 "bisectable status must never reach here")


# **kwargs, not a mirrored signature: esi_client now sends a User-Agent
# on every call (app_identity), and a stub that lists each parameter
# breaks on any addition without testing anything.
def fake_post(url, json=None, **kwargs):
    batch = list(json)
    calls.append(tuple(batch))
    if any(i not in REAL for i in batch):
        # ESI's real behaviour: the whole batch fails, naming nothing.
        return FakeResponse(404)
    return FakeResponse(200, [{"category": "inventory_type", "id": i,
                               "name": f"Item {i}"} for i in batch])


esi_client.requests.post = fake_post

print("=" * 72)
print("1. A clean batch is still one request")
print("=" * 72)

calls.clear()
esi_client._UNRESOLVABLE_TYPE_IDS.clear()
names = esi_client.fetch_item_names(sorted(REAL))
assert len(names) == len(REAL), len(names)
assert len(calls) == 1, (
    "nothing bad in the batch, so nothing to split -- the common path must not "
    "pay for the rare one", len(calls))
print(f"   {len(REAL)} good ids -> 1 request, {len(names)} names")

print("=" * 72)
print("2. Two dead ids no longer cost 200 good names")
print("=" * 72)

calls.clear()
esi_client._UNRESOLVABLE_TYPE_IDS.clear()
names = esi_client.fetch_item_names(sorted(REAL | DEAD))
got = {n["id"] for n in names}
assert got == REAL, (
    "every resolvable id has to come back. Before the bisect this returned "
    "NOTHING -- the 404 propagated and the caller logged a warning",
    len(got), len(REAL))
assert not (got & DEAD), got & DEAD
print(f"   {len(REAL) + len(DEAD)} ids, 2 of them dead -> {len(names)} names kept")
print(f"   cost: {len(calls)} requests (bisecting to isolate the 2)")

# The split has to stay logarithmic. Degenerating to one request per id
# would be a different bug with the same test passing.
assert len(calls) < 40, (
    "isolating 2 bad ids out of 202 should take on the order of 2*log2(202) "
    "requests, not a request per id", len(calls))

print("=" * 72)
print("3. The bad ids are identified exactly, not approximately")
print("=" * 72)

singles = [c for c in calls if len(c) == 1]
assert {c[0] for c in singles} >= DEAD, (
    "the recursion has to bottom out at single ids -- that is the only size at "
    "which 'ESI won't resolve this' is a fact about one id", singles)
assert esi_client._UNRESOLVABLE_TYPE_IDS == DEAD, esi_client._UNRESOLVABLE_TYPE_IDS
print(f"   identified exactly {sorted(DEAD)}")

# ...and remembered, so a second call in the same process doesn't pay
# the bisect again.
calls.clear()
again = esi_client.fetch_item_names(sorted(REAL | DEAD))
assert len({n["id"] for n in again}) == len(REAL), len(again)
assert len(calls) == 1, (
    "the known-bad ids are dropped before the request, so this is a clean "
    "batch again", len(calls))
print(f"   second call: {len(calls)} request, no re-bisecting")

print("=" * 72)
print("4. A server error is NOT a bad id")
print("=" * 72)

# Splitting on a 503 would turn one ESI outage into hundreds of requests
# against a service already struggling -- and would report healthy ids as
# unresolvable, poisoning the cache above for the rest of the process.
def flaky_post(url, json=None, **kwargs):
    calls.append(tuple(json))
    return FakeResponse(503)


esi_client.requests.post = flaky_post
calls.clear()
esi_client._UNRESOLVABLE_TYPE_IDS.clear()
try:
    esi_client.fetch_item_names(sorted(REAL))
except AssertionError as exc:
    # FakeResponse.raise_for_status stands in for requests' HTTPError.
    assert "503" in str(exc), exc
    raised = True
else:
    raised = False
assert raised, "a 5xx has to propagate, the way it always did"
assert [len(batch) for batch in calls] == [len(REAL)] * 2, (
    "asked once more, whole, and not bisected", [len(batch) for batch in calls])
assert not esi_client._UNRESOLVABLE_TYPE_IDS, (
    "nor may an outage mark good ids dead for the rest of the process",
    esi_client._UNRESOLVABLE_TYPE_IDS)
print("   503 -> asked twice, raised, nothing cached as unresolvable")

print()
print("ALL CASES PASSED")
