# Session handover

Written 2026-12-10, at the end of a long working session, so the next
session can start without re-deriving everything.

Contains no account data: no character or corporation names, no IDs from
anyone's account, no figures from a live wallet. It is safe to publish,
and `publish.py` will include it.

## Conventions this codebase holds to

These are not style preferences. Each one was learned from a bug, and
several are enforced by tests.

- **One implementation of any one piece of arithmetic.** Where a figure
  appears in two places, one of them drifts, and the drifted one is
  usually the newer screen. Formatting happens server-side for the same
  reason.
- **Absent is never zero.** A missing price, volume, run count or
  timestamp is reported with a stated reason, never defaulted. "Nobody
  has looked" and "we looked and found nothing" are different facts and
  are kept apart -- see `market_history.peek_history` (None vs `[]`) and
  `standing_orders.daily_volume_detail`.
- **A figure that disappears without a stated reason** is the most
  expensive recurring bug here. Rows that cannot be scored are listed
  with the reason rather than filtered out.
- **Revert-test every claim.** After writing a test, break the
  behaviour it covers and confirm the test fails. Several assertions in
  this repo were found to prove nothing this way.
- **Clear `__pycache__` or set `PYTHONDONTWRITEBYTECODE=1` when
  revert-testing.** Python validates cached bytecode on (mtime, size),
  so a revert that only reorders lines keeps the file the same size and
  can run stale bytecode -- producing a false "not load-bearing" result.
  This happened and wasted real time.
- **Windows first.** No POSIX-only calls, `tempfile.gettempdir()` not
  `/tmp`, and `encoding="utf-8"` on every `open()` -- the console is
  cp1252 and a stray non-ASCII character fails there.
- **No test may touch the network.** `test_support` has blockers;
  `block_market_prices` exists because `/markets/prices/` caches to disk
  and so passes on a warm machine while failing on a cold checkout.

## Checks to run before shipping anything

```
cd regression_tests && python run_all.py
python publish.py --check --no-tests
```

Plus: revert-test new behaviour, confirm no test reaches the network,
and confirm new files decode as cp1252.

## Where things live

- Code: the project folder (this directory).
- Database: `%APPDATA%\EveTrader\eve_trader.db` -- deliberately NOT in
  the synced folder, because WAL needs a local filesystem.
- GitHub publish target: a separate clone; `publish.py` copies the
  scrubbed allowlisted subset into it.

## ESI (the game's API)

Everything live comes through `esi_client.py`; the login flow is in
`auth.py`. Read this section before touching either.

### Reaching it from a cloud session at all

A Claude session can only reach hosts on its own allowlist, and **the
allowlist is read once when the session starts** -- adding a host to an
already-running session does nothing, which is confusing because the
setting saves fine and looks applied. The hosts this app needs:

- `esi.evetech.net` -- all live game data.
- `fuzzwork.co.uk` (or `www.` and `market.` separately, if exact hosts
  are wanted) -- the corporation list for the LP store, and market
  aggregates.

Allowed under Settings -> Capabilities on a paid individual plan. A
session that was continued or resumed from an earlier one can inherit
that session's network settings, so a genuinely new task is what picks
up a change. Symptom when it has not: `connect_rejected, HTTP 403` from
the proxy, which is a settings refusal and not worth retrying.

### Authentication

PKCE native flow -- **there is no client secret anywhere**, by design, so
the client ID is a public identifier and safe to bake into a build.
Resolution order, first non-empty wins: `ESI_CLIENT_ID` in the
environment (including a `.env` beside the code), then
`esi_client_id.txt` beside `auth.py`, then `auth.py`'s
`DEFAULT_CLIENT_ID` (deliberately empty -- a build others will run wants
it filled in by whoever owns the registration).

The registered application's callback URL must be **exactly**
`http://localhost:8080/callback`.

Tokens live under `%APPDATA%\EveTrader\tokens\`, one per character. A
legacy single `token.json` at the project root is migrated on first run.

**Scopes have to be enabled on the registration at
developers.eveonline.com before the app can request them.** If one is
not, SSO refuses the whole request with `invalid_scope`, the browser
lands on EVE's own error page, and nothing is ever redirected back -- so
from the app's side login simply hangs until `LOGIN_CALLBACK_TIMEOUT`.
That failure looks like a bug in the callback server and is not one.
After enabling a scope there, the affected character must log in again
from the Characters page to get a token that actually carries it.

### The error budget -- the one that bites

ESI allows **100 errors per 60 seconds, shared across every endpoint**.
Exceed it and ESI returns **HTTP 420 for everything**, including calls
that were succeeding -- so a burst of errors in one feature takes down
unrelated features for the rest of the window.

**404s count.** This is the trap: asking about something that has gone
away is not a free lookup, it spends budget. The public contract scanner
hit 420 exactly this way, by carrying forward candidate contracts that
had since expired -- every one a guaranteed 404. The fix was not retry
logic, it was not generating the errors: only contracts present in the
latest full listing pass are ever fetched.

Supporting machinery, all in `esi_client.py`:

- `note_error_budget(resp)` records `X-ESI-Error-Limit-Remain` and
  `-Reset`. It must be called **before** `raise_for_status()`, or the
  error responses -- the only ones that matter -- are never recorded.
- `error_budget()` reports remaining budget and a `low` flag.
- `ERROR_BUDGET_FLOOR = 25` -- stop issuing optional calls below this
  rather than spending down to zero.

### Other standing ESI notes

- **Every request needs an explicit timeout** (`ESI_REQUEST_TIMEOUT`).
  `requests` has no default, and an ESI that accepts the connection but
  never answers will block forever -- which presents as the whole app
  having frozen, not as an error. This already caused one round of
  "My Orders never finishes loading".
- **ESI has no loyalty-point transaction log**, and an LP store purchase
  does not appear in `/wallet/transactions/` at all, so there is no buy
  transaction and no cost basis for anything bought with points. The
  only record of the ISK side is the `lp_store` wallet-journal ref_type,
  which carries no `type_id` -- it is timestamped, and that timestamp is
  the only hook for correlating against a blueprint appearing in
  `/blueprints/`.
- **Never commit or paste `.env`, `esi_client_id.txt`, or `token.json`.**
  `publish.py` excludes all three; they hold the registration and live
  refresh tokens.

## Recently completed

- **LP store ranking** (`lp_store.py`) -- ranks a loyalty store's offers
  by ISK per LP, the scarce resource being points rather than ISK.
  Three routes are costed per offer and the best wins: build it, sell
  the blueprint copy by contract, or sell the item on. Runs are stored
  **per offer**, not per blueprint, because a store sells the same
  blueprint several times at different prices granting different run
  counts. Rows are grouped by whether the item actually sells.
- **Public contract scanning** (`public_contracts.py`) -- blueprint
  copies are contract-only, so copy resale prices come from ESI's
  public contracts. Affordable because a blueprint is 0.01 m3 and the
  region listing publishes volume, so only lone-blueprint contracts are
  opened. Only contracts present in the latest full listing count, and
  only single-item contracts set a price.
- **Contracts page** (`contracts.py`, `templates/contracts.html`) -- the
  capture layer made browsable, sharing its figures with
  `diagnose_blueprint.py --contracts`.
- **Two trade hubs added**, and `market_universe.TRADE_HUB_IDS` is now
  the single definition of a hub (region, system and station together).
  Previously those three ids lived in three modules and a hub could be
  half-added -- and a hub with no station id does not fail loudly, it
  silently prices against the whole region.
- **WAL journal mode** (`db.py`) -- a writer used to block every reader,
  which surfaced as "database is locked" once a second process started
  writing in bursts.
- **Sellability bands on Opportunities** (`standing_orders.sellability`,
  `_ranked_opportunities`) -- margin is ISK per build with no time in it,
  so a 300% margin that moves twice a month used to outrank a 4% one that
  moves daily. Rows now group into sells / not checked / no recorded
  sales, measured on traded history rather than on the order book, and
  the margin selector orders rows within a group. "not checked" sits
  above "no recorded sales" deliberately: a measured zero is a fact about
  the item, an unmeasured one is a fact about us. The old
  `if not liquid: continue` is gone, so nothing is dropped for being
  quiet; a thin order book is a flag on the row instead. A Sold/day
  column carries the figure the three-way band can't, and the
  `/production/opportunities/fetch_history` button fills the gap for the
  rows on screen, stopping at `ERROR_BUDGET_FLOOR`. **Potential
  Inventions got the same treatment** the same day, through the same
  `_sort_by_band_then` and the same fetch route (`tab` picks which set of
  rows it reads), so the two tabs cannot come to rank rows differently.
  One caution for anyone adding a band to either template: the row loop
  sits inside the per-band loop and must iterate `band_rows`, not the
  whole list -- iterating the whole list renders every row under every
  heading, which shipped for about an hour and was caught only by
  revert-testing the second copy of the loop.
- **Courier fee model removed** -- the fee priced a third-party service
  the user does not buy. Cargo capacity (`max_cargo_m3`) was kept: it
  is a fact about ships, not a service, and freight mode uses it to cap
  trades at a size that fits.

## Open items

Ordered by what seemed to matter most.

1. **Unverified: do the two new hubs actually command a premium?** This
   gates all the sell-side work below. The measurement is Production ->
   Opportunities with the hub set to one of the new ones. Three
   outcomes: rows appear; empty (the scanners' order-count and ISK-depth
   floors are rejecting the hub, and want to be per-hub); or a cold
   market cache (let a Station Trading scan finish first). Note the
   order-count/depth floors no longer remove rows from EITHER Production
   scanner as of 2026-12-11, so an empty table now means the hub itself
   has no order book rather than that demand was screened out.
2. **Profit per day is the sharper version of the sellability bands, and
   all three inputs are now on the row.** `net_margin / units_per_run`
   times `daily_volume` times `standing_orders.get_market_share()` is
   ISK per day, which is what actually reconciles "wide margin, sells
   twice a month" against "thin margin, sells daily". Bands were the
   deliberate first step (they have somewhere honest to put an unknown
   volume, which a product cannot); adding this as a third sort option
   beside Margin % and Margin (ISK) is now small. Worth doing once it is
   clear whether the Sold/day column alone answers the question.
3. **`industry_calculator/pricing.py` has a broad `except Exception` in
   its live-fetch path.** It once disguised a `NameError` as a missing
   market price and cost a confusing debug session. It will hide real
   ESI failures the same way.
4. **The Manufacturing tab's install-cost override is still
   reload-only.** Only the Invention side updates in place.
5. **Unknown whether the public contract scan ever finished.** One run
   of `--contracts-scan` will say.
6. **Nothing from this session is on GitHub.** Needs a `publish.py` run
   and a push.
7. Older deferred items: buy-order market share is still hardcoded at
   20%; the repair overstatement line; unmatched sales with no cost
   basis on record; pairing buy and sell for round-trip margin;
   scheduling the digest; refactoring the three older Production tabs
   onto `_production_context_defaults()`; moving the newest tests onto
   `test_support.new_scratch_db()`.
8. Housekeeping: rename the GitHub clone folder, remove the old publish
   folder, recreate the virtualenv, add a LICENSE, decide on read-only
   tester access, and the `.github` files are not in the repo.
   `publish.py` also over-reports changed files -- line-ending churn.

## Things deliberately NOT done

Recorded so they are not re-proposed.

- **A "where should I sell what I've built" module.** Written and
  discarded: `_compare_against_hubs` on My Orders already compares hub
  prices for anything listed, and a second answer to a question the app
  already answers is the duplication this codebase avoids.
- **Fuzzwork's own ISK/LP figures.** They assume a different hub basis
  and a fixed ME. The app knows the real hub, ME and fee rates;
  importing theirs would put two answers to one question on screen.
- **Historical correction of blueprint copies already consumed.** Not
  worth the work for a handful of items; the fix is forward-only.
- **The `arbitrage.html` copy of the click-to-sort script.** It carries
  page-specific behaviour and has no tests, so folding it into
  `templates/_sortable.html` is its own change with its own
  verification.
