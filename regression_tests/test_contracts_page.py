"""
The Contracts page.

The maintainer, 2026-11-30: "Where is the contract section in the app?" It wasn't
anywhere. The capture layer had been running since the scope was granted
and was readable only through `diagnose_blueprint.py --contracts`.

WHAT MATTERS HERE IS NOT THAT A PAGE RENDERS. It is that the figures on
it are the same figures the CLI reports, from the same place. The totals
include a reconciliation check on each other -- every stored contract
must appear in exactly one detail line -- and two implementations of
numbers that check each other is precisely the arrangement that lets
them disagree. So the page and the CLI both read contracts.summary(),
and the cases below assert the behaviours that were paid for in blood
the first time round:

  * a FREE TRANSFER is its own line, not folded into sales. An earlier
    version filtered finished item exchanges to price > 0 and silently
    dropped them: one contract in the summary, zero in the detail, and
    nothing saying why.
  * "never synced" is distinguished from "synced, nothing to show".
    Before characters.contracts_synced_at existed this was guessed, and
    always guessed "misconfigured" -- wrong, and alarming, for a
    character who simply has not traded by contract.
  * "items not read yet" is distinguished from "contract held nothing".
"""
import tempfile
import time

import test_support
test_support.install_stubs()

import db
scratch = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
scratch.close()
db.DB_PATH = scratch.name
db.run_schema_migrations()

CARBON, BPC_TYPE = 16274, 1001
SYNCED_CHAR, NEVER_CHAR = 1001, 1002

conn = db.get_connection()
conn.execute("INSERT OR REPLACE INTO items (type_id, name) VALUES (?, ?)",
             (CARBON, "Carbon"))
conn.execute("INSERT OR REPLACE INTO items (type_id, name) VALUES (?, ?)",
             (BPC_TYPE, "Vexor Navy Issue Blueprint"))
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, "
             "added_at, contracts_synced_at) VALUES (?, 'Main', 1, 1, ?, ?)",
             (SYNCED_CHAR, time.time(), time.time()))
# Active, and has NEVER had a successful contracts sync. The usual cause
# is the scope not being granted, and that is the one row on this page
# worth acting on.
conn.execute("INSERT INTO characters (character_id, name, is_primary, is_active, "
             "added_at, contracts_synced_at) VALUES (?, 'Alt', 0, 1, ?, NULL)",
             (NEVER_CHAR, time.time()))


def contract(cid, ctype, status, price=None, volume=None, reward=None,
             collateral=None, issued="2026-11-20T10:00:00Z", items_read=True):
    conn.execute("""
        INSERT INTO contracts (contract_id, seen_by_character_id, type, status,
                               price, volume, reward, collateral, date_issued,
                               items_fetched_at, for_corporation)
        VALUES (?,?,?,?,?,?,?,?,?,?,0)
    """, (cid, SYNCED_CHAR, ctype, status, price, volume, reward, collateral,
          issued, time.time() if items_read else None))


# One sale, one free transfer between his own characters, one still open,
# one cancelled, one courier.
contract(1, "item_exchange", "finished", price=5_000_000.0, volume=12.5)
contract(2, "item_exchange", "finished", price=0.0, volume=880.0)
contract(3, "item_exchange", "outstanding", price=24_000_000.0, volume=0.01)
contract(4, "item_exchange", "cancelled", price=1_000.0)
contract(5, "courier", "finished", reward=900_000.0, collateral=50_000_000.0,
         volume=12_000.0)
# Contents never read: must read as "not read yet", NOT as an empty one.
contract(6, "item_exchange", "finished", price=3_000_000.0, volume=1.0,
         items_read=False)

conn.execute("INSERT INTO contract_items (record_id, contract_id, type_id, "
             "quantity, is_included, is_singleton, raw_quantity) "
             "VALUES (1, 1, ?, 29, 1, 0, NULL)", (CARBON,))
# raw_quantity -2 is how ESI marks a blueprint COPY (-1 is an original).
conn.execute("INSERT INTO contract_items (record_id, contract_id, type_id, "
             "quantity, is_included, is_singleton, raw_quantity) "
             "VALUES (2, 3, ?, 1, 1, 1, -2)", (BPC_TYPE,))
conn.commit()
conn.close()

import contracts as contracts_module
import app as flaskapp
flaskapp.get_or_refresh_character_data = lambda *a, **k: None
client = flaskapp.app.test_client()

print("=" * 72)
print("1. The page exists and is in the nav")
print("=" * 72)
page = client.get("/contracts").get_data(as_text=True)
assert "Contracts" in page
assert 'href="/contracts"' in page, (
    "the page is reachable but not linked -- which is how the capture layer "
    "stayed invisible for a week")
print("   /contracts renders and is linked from the nav")

print("=" * 72)
print("2. The figures reconcile, and the page says so when they don't")
print("=" * 72)
data = contracts_module.summary()
assert data["total"] == 6, data["total"]
assert data["reconciled"] is True, (
    f"{data['total']} stored but {data['reported']} accounted for -- every "
    "contract must appear in exactly one detail line")
# A DISTINCTIVE phrase, not a common word. The first version asserted
# "missing" was absent and failed against the word appearing in a
# JavaScript comment inside the shared sortable partial -- a page-wide
# substring search will eventually collide with prose it has nothing to
# do with.
assert "bug in this page" not in page, (
    "the page is warning about unaccounted contracts when they all reconcile")
# `reported` must be the SUM OF THE PUBLISHED PARTS, asserted here
# rather than taken on trust.
#
# AN HONEST LIMIT ON THIS CASE: the reconciled flag itself cannot be
# falsified from data. The detail queries are exhaustive by construction
# -- other_types catches whatever is neither item exchange nor courier --
# so no fixture makes the real computation return False, and a revert
# hardcoding it to True breaks nothing. What IS protected is the sum
# below: dropping courier contracts from it is caught, and that is the
# mistake the flag exists to catch. The flag earns its keep against a
# FUTURE detail line being added and left out of the tally, not against
# anything today's data can produce.
ie_check = data["item_exchange"]
expected = (ie_check["sold"]["count"] + ie_check["free_transfer"]["count"]
            + ie_check["outstanding"]["count"] + ie_check["other"]
            + sum(c["count"] for c in data["courier"]) + data["other_types"])
assert data["reported"] == expected, (
    f"reported says {data['reported']} but the published parts sum to "
    f"{expected} -- the tally and the lines on screen disagree, so one of "
    "them is not describing the data")
assert data["reported"] == data["total"], (
    f"{data['total']} stored, {data['reported']} in the detail lines")
print(f"   {data['total']} stored, {data['reported']} accounted for "
      f"(parts sum to {expected}), reconciled")

print("=" * 72)
print("3. A free transfer is its own line, never folded into sales")
print("=" * 72)
# THE BUG THIS EXISTS TO PREVENT: filtering finished item exchanges to
# price > 0 drops zero-ISK transfers entirely. Moving stock between your
# own characters is a real event and the volume is the point of it.
ie = data["item_exchange"]
# TWO paid sales: contract 1 at 5M and contract 6 at 3M. Contract 6 is
# finished and priced; that its contents have not been read yet has
# nothing to do with whether it sold, and an earlier draft of this test
# assumed otherwise.
assert ie["sold"]["count"] == 2, ie["sold"]
assert ie["sold"]["isk"] == 8_000_000.0, ie["sold"]
assert ie["free_transfer"]["count"] == 1, ie["free_transfer"]
assert ie["free_transfer"]["volume"] == 880.0, ie["free_transfer"]
# The 880 m3 transfer must NOT be in the sold ISK: 8M is the two priced
# contracts and nothing else.
assert ie["sold"]["isk"] == 5_000_000.0 + 3_000_000.0, (
    "the free transfer leaked into the sold ISK total, inventing revenue "
    "that was never earned")
assert ie["free_transfer"]["volume"] not in (
        ie["sold"]["volume"], ie["sold"]["volume"] + 880.0), (
    "the transferred volume was folded into the sold volume")
assert ie["outstanding"]["count"] == 1 and ie["other"] == 1, ie
print(f"   sold {ie['sold']['count']} ({ie['sold']['isk']:,.0f} ISK), "
      f"free transfer {ie['free_transfer']['count']} "
      f"({ie['free_transfer']['volume']:,.0f} m3), "
      f"outstanding {ie['outstanding']['count']}, other {ie['other']}")
assert "880" in page, "the transferred volume isn't shown on the page"
assert "free transfer" in page.lower(), page[-700:]
print("   and both lines appear on the page")

print("=" * 72)
print("4. 'Never synced' is distinguished from 'nothing to show'")
print("=" * 72)
sync = {r["name"]: r for r in data["sync"]}
assert set(sync) == {"Main", "Alt"}, sync
assert sync["Main"]["synced_at"], sync["Main"]
assert sync["Alt"]["synced_at"] is None, (
    "the alt has never had a successful contracts sync and must report so -- "
    "collapsing that into 'no contracts' is what made this guess wrong, and "
    "alarming, for characters who simply had not traded")
assert "never" in page.lower(), page[-700:]
print("   Main has a timestamp; Alt reports never, and the page shows it")

print("=" * 72)
print("5. 'Not read yet' is distinguished from 'held nothing'")
print("=" * 72)
rows = {r["contract_id"]: r for r in contracts_module.recent()}
assert rows[6]["items_read"] is False, rows[6]
assert rows[1]["items_read"] is True and rows[1]["items"], rows[1]
assert data["items_unread"] == 1, data["items_unread"]
assert "not read yet" in page, page[-700:]
print(f"   contract 6 is unread; contract 1 holds "
      f"{rows[1]['items'][0]['quantity']} x {rows[1]['items'][0]['name']}")

print("=" * 72)
print("6. A blueprint COPY is flagged as one")
print("=" * 72)
# A contract for a copy and one for an original are wildly different
# trades at similar-looking prices, and raw_quantity is the only thing
# that tells them apart.
bpc = rows[3]["items"][0]
assert bpc["is_copy"] is True, bpc
assert bpc["is_original"] is False, bpc
assert "(copy)" in page, (
    "the copy marker isn't rendered, so a copy and an original look the same")
print(f"   contract 3 holds {bpc['name']}, flagged as a copy")

print("=" * 72)
print("7. The list filters by type and status from what's stored")
print("=" * 72)
only_courier = contracts_module.recent(kind="courier")
assert [r["contract_id"] for r in only_courier] == [5], only_courier
finished = contracts_module.recent(status="finished")
assert set(r["contract_id"] for r in finished) == {1, 2, 5, 6}, finished
print(f"   kind=courier -> {[r['contract_id'] for r in only_courier]}; "
      f"status=finished -> {sorted(r['contract_id'] for r in finished)}")

# A filter value the data cannot produce must not be honoured silently.
page_bad = client.get("/contracts?kind=nonsense").get_data(as_text=True)
assert "courier" in page_bad, (
    "an unknown filter value emptied the table instead of being ignored")
print("   an unknown filter value is ignored rather than emptying the table")

print("=" * 72)
print("8. The 30-day limit is stated on the page")
print("=" * 72)
# ESI serves 30 days and nothing can backfill it. A user who does not
# know that will read a short span as a bug rather than as missed
# refreshes, which is the one thing here they could still act on.
assert "30 days" in page, page[-700:]
assert "can't be fetched later" in page, page[-700:]
print("   the page says the window only grows and cannot be backfilled")

print("=" * 72)
print("9. When the figures DON'T reconcile, the page says so loudly")
print("=" * 72)
# A revert that hardcoded reconciled=True broke nothing, because every
# case above has figures that balance -- so the warning path had never
# been executed. A self-check that is never seen to fire is not a
# self-check, and this one exists to catch the exact bug the free
# transfer caused: a contract counted in the totals and shown in no
# detail line.
_real_summary = contracts_module.summary


def _mismatched():
    data = _real_summary()
    # One more stored than accounted for, as a dropped detail line would
    # produce.
    data["total"] = data["reported"] + 1
    data["reconciled"] = False
    return data


contracts_module.summary = _mismatched
try:
    page_bad = client.get("/contracts").get_data(as_text=True)
finally:
    contracts_module.summary = _real_summary

assert "bug in this page" in page_bad, (
    "the figures disagree and the page said nothing -- a contract counted in "
    "the totals and shown nowhere is the fault this check exists for")
assert "accounted for" in page_bad, page_bad[-700:]
print("   a forced mismatch is reported on the page as a bug in the page")

# And the warning is gone again once they balance, so it is driven by
# the figures rather than pinned on.
page_ok = client.get("/contracts").get_data(as_text=True)
assert "bug in this page" not in page_ok, (
    "the warning is unconditional, which makes it noise rather than a signal")
print("   and absent again when they balance")

print("")
print("ALL CONTRACTS PAGE CASES PASSED")
