# Session handover

Written 2026-12-10, at the end of a long working session, so the next
session can start without re-deriving everything.

Contains no account data: no character or corporation names, no IDs from
anyone's account, no figures from a live wallet. It is safe to publish,
and `publish.py` will include it.

**Read `HOW_IT_WORKS.md` first.** It is the short version: what each page's
figures rest on, the traps, and what the maintainer has decided. This file is the
history. (2026-12-24, the maintainer: "You seem to be forgetting things we have gone
over before or how the app works. Are you able to leave yourself more
notes". He had just been told his corp's station was a structure that
wouldn't share its name. This file and two comments in the code said
otherwise.)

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

**Count the test files first, every time.** `run_all.py` reports what it
found, not what exists: the suite is currently **220 files**, and a run
reporting materially fewer means the copy being tested is incomplete, not
that everything passed.

This is not hypothetical. On 2026-12-11 an assistant working from a
partial copy ran 66 of 167 files for a full day and reported "0 failed"
each time. Four tests had been broken for days by the courier-fee removal
and nothing caught them, because the files that would have caught them
were not there. The number that matters is the TOTAL, not the failures:
`0 failed` out of a suite missing 100 files is worse than useless,
because it reads exactly like success.

**Once more as if on the maintainer's PC in the evening:** `TZ=America/New_York`, at an
hour when the date there and in UTC differ (19:00 to midnight). EVE's days are
UTC. On 2026-12-30 at 19:43 publish.py refused over two tests that counted back
from `date.today()`, and every run in a cloud session had been in UTC. In a test
a day is `datetime.now(timezone.utc)`.

Two further things that run only in some environments, and so go quiet
rather than red when they are absent:

* **Browser tests need `requirements-dev.txt`** (playwright + pytest) AND
  `python -m playwright install chromium`. The package and the browser
  binary are separate downloads. Neither is in `requirements.txt`,
  because `eve_trader.spec` excludes both from the bundle -- so
  recreating a virtualenv from `requirements.txt` alone silently drops
  them and eight UI tests start failing in ways that look like app bugs.
* **A virtualenv cannot be moved.** The `.exe` shims in `Scripts/` have
  the interpreter's absolute path written into them at install time, so
  renaming or moving the project folder breaks every one of them --
  `pyinstaller`, `pytest`, `pip`, `flask`. `python.exe` survives, because
  it resolves its base through `pyvenv.cfg`, which is why
  `.venv\Scripts\python.exe -m PyInstaller` works when
  `.venv\Scripts\pyinstaller.exe` does not. Recreate the venv rather than
  hunt the symptom: `python -m venv --clear .venv`.

## Where things live

- Code: the project folder (this directory).
- Log: `%APPDATA%\EveTrader\eve_trader.log` (plus `.1`, `.2`) -- what
  the console used to show; see `app_log.py`.
- Database: `%APPDATA%\EveTrader\eve_trader.db` -- deliberately NOT in
  the synced folder, because WAL needs a local filesystem.
- GitHub publish target: a separate clone; `publish.py` copies the
  scrubbed allowlisted subset into it.

## ESI (the game's API)

### The market-order budget -- the one that stopped a whole day's work

MEASURED on the maintainer's machine, 2026-12-17, with one request while every
scan was failing:

    429  Retry-After: 1
    X-Ratelimit-Group: market-order
    X-Ratelimit-Limit: 12000/15m
    X-Ratelimit-Remaining: 0

**12,000 tokens per 15 minutes, in a FLOATING window** -- tokens return
as individual requests age out, so it refills ONLY while you are not
spending. A 2XX costs 2 tokens, a 304 costs 1, a 4XX other than 429
costs 5 (developers.eveonline.com/docs/services/esi/rate-limiting).

**Market HISTORY has its own limit: 100 requests a minute per IP address**
(same page, "Monolith Rate Limits"), refused with a bare 429. One queue
for all of it, `esi_client._wait_for_history_turn`: a scan stands in line
(`willing_to_wait`), a page gives up after 15 seconds. A first Station
Trading or Arbitrage scan is slow because of this and not because of the
app; the answers are kept for a week.

CORRECTION (2026-12-22): a **429 costs nothing**. The same page says so,
and an earlier version of this note claimed the opposite. Retrying while
refused is still pointless and still impolite, but it is not what empties
the budget. The warm's twenty
concurrent pages each backed off and retried three times on their own:
hundreds of tokens per failed warm, learning one fact twenty times.

Now: `market_universe.note_rate_limit` reads the headers off EVERY
market-order response, `limited_for_seconds()` is the one shared answer,
and both the async warm and `market_browser`'s per-item path refuse
without sending while it is set. A warm will not start below
`WARM_TOKEN_FLOOR` (2,000) so the interactive screens keep working, and
concurrency is `WARM_MAX_CONCURRENT_REQUESTS` (8, was 20 -- the
sustained allowance is about 13 tokens a second, or six served pages).

A SCAN THAT FAILS PARTWAY used to make the next one worse, two ways
(found 2026-12-18, refused at page 49 of The Forge):

  * `_save_etag_cache` sat after the gather, so a failed run discarded
    every ETag its completed pages had earned -- and the retry then paid
    2 tokens apiece for pages that would have cost 1 as 304s. Now saved
    in a `finally`, and PRUNED only on success (`seen_keys` holds just
    what the run reached, so pruning a partial run deletes the ETags for
    everything it never got to).
  * the floor can only act on what some response has said, and a fresh
    process has been told nothing -- so the first scan after a restart
    charged in blind. It now probes with ONE page (2 tokens, and a page
    the run needs anyway) before committing to the walk.

EVERY SCAN NOW LOGS WHAT IT COST (2026-12-18), on both the success and
the failure path:

    Market scan finished: 213 distinct page(s) in 8.4s,
    budget 11,900 -> 11,480, about 420 tokens (1.97/page, upper bound)

Tokens are the BUDGET DELTA, not a per-request tally, so the figure
cannot drift from ESI's pricing -- and tokens-per-page then reports the
304 mix for free (near 1.0 = ETags working, near 2.0 = everything
re-downloaded). It is an upper bound and says so: anything else spending
in the same window is inside the delta. A ratio above 2 is impossible for
a scan alone, so the line names that rather than printing it as a rate.

READ THAT LINE BEFORE CHANGING ANYTHING ELSE HERE. Three rounds of fixes
went out on arithmetic over assumptions -- the LP store's call volume,
retry amplification, partial-run ETag loss -- and the error came back
twice, because nothing measured where the 12,000 tokens actually went. If
a scan costs ~400 tokens, it is 3% of the window and the spend is
somewhere else entirely (it was not My Orders: that fetcher is gone
and the whole question with it, 2026-12-22).

Next lever if it recurs: pace against the token budget rather than
bounding concurrency. Respect the 5-minute cache on these pages; there
is no benefit to polling faster.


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

- **THREE MONTHS OF PRICES FOR THE BLUEPRINTS HE DOESN'T HAVE** (2026-12-30, 0.6.4).
  The maintainer: "are you able to determine which BPOs I should buy that I don't have for the
  most profit?" The list that is for that ranked by today's prices, and had a thing
  on top that lost money for a month and made 80% on one day. Asked whether it should
  go by three months of prices: "yes". `blueprints_to_get._usual_rows`.
  * TRIED ON THE PAST before picking (18 months of Dodixie prices, 1,081 blueprints,
    11 days half a month apart, what each made in the 30 and 60 days after). The ten
    best by ISK a day, up to 500M: at the prices of the day 2.1B and promised 4.4B;
    the middle of 90 days 2.5B and 3.3B; that or the last 30 days, whichever is less,
    2.5B and 2.9B. Also letting the last five days pull it down: 2.4B. Holding bulk
    days to four ordinary ones was worth a tenth by itself.
  * The daily highs are the lowest sell order of the day (1.00 of it in the middle
    case, for 589 items), so the two lists can be held side by side.
  * A material last looked up in October counted at its price of October. Nothing asked
    for those. `wants_history` does now, and `normal_price` has none after 45 days.
  * test_when_eve_is_down still wrote a file twice within one tick of Windows' clock:
    one run in two failed there, so publish.py could have refused again. In the app now
    (`_save_adjusted_prices_cache`), not in the test.
  * A page of them takes about half a second longer: the scan runs twice, and once
    more at today's prices for the rows on the page.
- **MY BLUEPRINTS, AND THREE SMALL ONES** (2026-12-29, 0.6.4). The maintainer: "Can you give me
  a list of all the BPOs I own and their research levels?" He got a spreadsheet, and
  then yes to a page of it, with three things off the list of what was not done.
  * `my_blueprints.py`, Production > My blueprints. What a blueprint is in comes from
    `my_jobs.in_slots`; the times that count on are `_count_down.html`, which was
    part of jobs.html. It turned up six blueprints out of that winter's event that no
    page had ever mentioned: EVE's data here is older than they are.
  * A line he adds himself gets the best decryptor (HOW_IT_WORKS). Held against
    Potential inventions for all 152 things he can invent: the same one every time.
  * The daily look for a new version goes on while the app is open.
  * What to start has what nobody sells at the picked hub: 14 blueprints more on his
    data, 6 of them named as not worth taking anywhere. Running low the same.
  * NOT DONE: Opportunities and Potential inventions still skip those, silently.
- **THE DAYS HE HAD IT FOR SALE** (2026-12-28, 0.6.3). The maintainer, about how many he
  sells a day and the days of stock left: "It looks off to me, days to sell should
  only count days it was actually listed to sell." It was units over the last 30
  days, and the middle one of his items had been up on 11 of them.
  * `market_share.when_for_sale` has when each order was up, out of
    order_change_log. `restock.days_for_sale` counts the calendar days.
  * HELD AGAINST WHAT HE SOLD in the week after, at 1,074 moments since October:
    4.1 times out in the middle and 0.46 of it, now 2.2 times and 1.15. Tried and
    worse: by the hour, a floor of 3 or 7 days, halfway between the two.
  * On his list it went from 3 to 7 to start now, with batches up to twice the size.
- **A BUG TEST OF 0.6.0 TO 0.6.3** (2026-12-28). "Can you do a thorough bug test on
  the last few releases?" His log since Dec 26: no error. Then 1,152 pages, 975 odd
  addresses, every form with odd values, a new install, a 0.1.0 database, 60 pages
  in a browser at three sizes, and the build cost of 1,199 blueprints worked out by
  other code. What it found:
  * With EVE down and yesterday's adjusted prices just run out, every page of
    Production ended in an error. The last ones do now (`pricing._ask_eve`), and an
    empty list from EVE no longer wipes the ones there are.
  * Running low told him to build 31 of a thing whose one copy he had used up in
    October. It says he has no blueprint now, and never more than the runs there are.
  * Putting a backup back also put back which folder they go to.
  * What the pages say of one thing is the same everywhere: Opportunities,
    Manufacture and the ones he doesn't have, for 593 blueprints.
- **WITHOUT TECH 2** (2026-12-28, 0.6.3). The maintainer: "With the last blueprint addition,
  can you add a way to filter out tech 2 BPCs when needed?" Any tech / No Tech 2 /
  Only Tech 2, next to whose blueprints, on Opportunities and Manufacture. For his
  own as well, kept like the other one ("blueprints_tech"), and the page says how
  many it hides. Tech 2 is what is invented from a blueprint: not Tech 3, which
  comes from relics, and not the components, which have originals.
  * The names of a dozen ships at the end of Manufacture's list were in Chinese:
    special editions of the server there. Gone, with the other editions.
- **CHECK NOW** (2026-12-28, 0.6.3), Settings > The app. The maintainer had 0.6.2 out on
  GitHub, restarted the app at 15:23 and saw no banner. The last look was 15:33
  the day before, so it wasn't due for ten more minutes.
  * The button always asks, also with the daily look switched off, and leaves
    that switch alone. Settings says when it last looked, after a restart too.
  * A 404 now takes back a release seen before. It used to go on offering it.
- **WHY publish.py KEPT REFUSING** (2026-12-28). Three tests that passed here
  failed on the maintainer's PC, so nothing had gone to GitHub since Dec 11. Nothing was
  wrong with the app.
  * test_app_log deleted a folder with its own log still open in it. Windows
    won't. It had never passed there.
  * test_app_window asked for "only for Windows" while on Windows. Nor had it.
  * test_station_scan_flow ends with a scan running. When that printed while
    Python was closing down, the process was killed after every check had passed:
    1 run in 12 on 3.14 here. test_support now waits for one, for every test.
  * publish.py now prints the end of what a failing test said, not only its name.
- **BLUEPRINTS HE DOESN'T HAVE** (2026-12-28, 0.6.2). The maintainer: "I would like to
  bring in an option to include blueprints I don't own in opportunities and
  manufacturing. That way I can see which blueprints are worth picking up".
  * `blueprints_to_get.py` hands scan_manufacturing_opportunities candidates in
    the shape of his own blueprints (`others=`), so a row is the same sum. The
    key on a row is "to_get", because "get" on a dict in a template is dict.get.
  * On his data with the Dodixie, Hek and Intaki orders of Dec 25: 1,204 would
    make money, 422 lose it, 1,025 have no blueprint for sale. A third are Tech 2,
    many off a Tech 1 original of a few hundred thousand.
  * It needs sales figures (1,067 of them had none; 40 after each refresh while
    the option is on) and job times (4,500, once, when it is first turned on).
  * THE LIST TOOK SIX SECONDS AND NOW TAKES HALF OF ONE. Every install cost read
    all 17,000 adjusted prices from disk again (pricing._load_adjusted_prices_
    cache). My profiles had missed it: the harness fakes that function.
- **0.6.1 WAS NEVER UPLOADED** (found 2026-12-28). His `evetrader` folder still
  had the code of Dec 11 after a commit called "0.6.1", so publish.py had stopped
  before copying, or wasn't run. The app looked at 15:33 on Dec 27, found no
  release, and wasn't due again when he restarted it twice after that.
- **0.6.1 IS 0.6.0 WITH A HIGHER NUMBER** (2026-12-27). The maintainer: "I actually want to
  push this to github first and make sure it prompts me to update". His own copy
  says 0.6.0, and update_check only speaks up for a HIGHER number, so a v0.6.0
  release would have shown him nothing. Whatever goes on GitHub needs a number
  that no installed copy has. The check is made when the app starts, and only
  when the last one is over 24 hours old: publish first, then restart. A 404 (no
  release, or the project is private) counts as a check.
- **"2 OF THE ITEMS SAY THEY CAN'T BE PRICED"** (2026-12-27, still 0.6.0), on
  Running low. He thought prices were old and looked for a button. They weren't:
  Quantum Microprocessor was sold out at Dodixie that morning, and it is in both.
  Pressing Price now would have said the same. With two more sold out, 21 of his
  137 Potential inventions were off that list too, without a word.
  * price_materials now counts what nobody is selling at `market_history.
    usual_price`, for every page. Tested on the orders of Dec 25 with that
    component taken out: the same cost to the ISK (44,750 asked, 44,750 usual).
  * `market_unavailable` stays True on such a line and `usual_unit_cost` has the
    price. Look at `unpriced()` for "can't say", and at the flag for "can't buy".
  * manufactured_lots had a second copy of the same sum
    (_cost_of_the_unpriced). It is gone.
  * An old one found on the way: comparing two hubs, one that had none for sale
    came out as the cheaper, at nothing.
  * And one waiting to happen: an item that Running low had for Hek stayed on
    Hek, "can't price this", once nobody had one up there.
  * What his items are made of is looked up once a week with the other sales
    figures (blueprints.materials_within_reach). 59 of them never had been.
  Same message: "I would also like to see the selected hub price" (`home_price`,
  a column of its own), and Price now is on that tab too.
- **COMPONENTS** (2026-12-27, still 0.6.0). The maintainer: "Does the app take components
  into account for manufacturing? I know it take T1 if those are profitable to
  build, but what about smaller components? I have slots on lower skilled
  characters that could always be producing those if it is profitable". It did
  on the shopping list and the Build Plan and nowhere else, so the same gun cost
  less on the plan than on the list he picked it from. "Yes" to all of this:
  * `part_blueprints` has a third kind: any other part, while "Build parts" is
    on. Rows have `built_parts` (a list) where they had `t1_built`; answers
    stored before that are read as such in db.get_build_economics. With prices
    over an hour old the plan goes by the saved list, for components too.
  * What to start has a third side, Parts (`parts_to_make.py`). It counts what
    his jobs used, so it needs no list of components: R.A.M.s and T1 items are in
    it as well. Its lines on the Build Plan are `own_use`.
  * What stops the lower-skilled ones is one science skill at level 3 for each
    component. The page says which one, for whom, and what they could then make.
  * T1 items and components go to whoever can't do T2, also when they are slower
    (build_plan.suggest_characters). It was "among equals".
  * Blueprints to buy, on the same tab ("Also I would like the parts section
    added", 2026-12-27): `blueprints_to_buy` prices each with
    product_build_economics off a made-up market (`pricing.as_orders`, out of
    turned_out) of normal prices, and again of this week's. Its prices are
    looked up once a week with the other sales figures (wants_history). The
    part he spends the most on comes out not worth a blueprint: 4% at normal
    prices, a loss at that week's.
- **WHAT NOBODY WAS SELLING WAS FREE AGAIN** (2026-12-27). If he had some of it.
  price_materials values stock with no purchase on record at the lowest order;
  with no order it was 0, flagged, and nobody read the flag. Photon
  Microprocessor was What to start's best idea at 57M, out of 1,065 Phenolic
  Composites that nobody at Dodixie sells and that 16,000 of them need 90,000 of.
  Two faults: the 0 (pricing.unpriced now), and one run's cost times sixteen
  thousand (opportunities.build_together: a batch is costed as one, and is no
  bigger than there are materials for). Mobile Depot went from 31M to 5M.
- **THE BUILD PLAN WOULDN'T OPEN** (2026-12-26, still 0.6.0). He pasted the
  error page. `KeyError: 'sold_at'` in restock_scope, and the Overview had been
  leaving its Running low section out since the install, without a word.
  * The profits in `build_economics_cache` were stored by the version of the
    14th, which had no "sold_at". Running low read it for the first item that
    was both out of stock and priced at a loss. db.get_build_economics fills it
    in now. **ANYTHING READ BACK FROM THE DATABASE MAY HAVE BEEN WRITTEN BY AN
    OLDER VERSION**: a key added to a stored answer needs a default there.
  * It got past me because every look at the page on his data began with loading
    prices, which works all of them out again. **OPEN EVERY PAGE WITH NO PRICES
    LOADED AS WELL**, as it is after a restart.
  * Why they were twelve days old: the plan only took part in a price load when
    it was opened within five minutes of one. start_opportunities_cache_warm
    prices the plan and Running low itself now, through
    build_plan.work_out_prices, which "Price now" uses too.
  * Old prices (OLD_PRICES_SECONDS, a day) no longer hold back what he ran out
    of. They had held back one that made money by then. The list says how old
    they are, and a line's "288 hours ago" is days too.
  * A fault in Running low no longer takes the Build Plan with it: the tab says
    it couldn't be worked out, and so does the Overview.
  * Section 11 of test_best_hub, with exactly the keys the old version stored.

- **WHICH DECRYPTOR FOR WHICH JOB** (2026-12-26, still 0.6.0). The maintainer: "Does it
  make sense to have potential inventions have the option to add to jobs? Also
  the shopping list and job should show which decrypter goes with each job".
  * Potential inventions has "Add to my build plan", on the table and on its
    shopping list (`/production/potential_inventions/plan`), as What to start
    had. The Jobs page hands out what is on the Build Plan, so that is how a
    thing gets there; there is no second list of jobs.
  * The plan counts units, so a line is for the successes that many attempts
    can be expected to give, one at the least. One attempt typed in comes back
    as three at 44%.
  * The list has a Jobs part, and a decryptor's own line says what it is for.
    Jobs and the Build Plan name it on the invention, or say there is none. For
    one that is running nobody can say: EVE's list of jobs doesn't.

- **RUNNING LOW, AT EVERY HUB, AND WHAT HE HAS NONE OF** (2026-12-26, "yes",
  still 0.6.0).
  * What he has none of for sale is running low too. The list told a line he
    had given up by a month without a sale, and with none to sell there are
    none. So: sold in the last 90 days, none up now, and it would make money
    now (else "at_a_loss", said at the bottom). On his data that brought in
    four of seven. Expanded Cargohold II would lose, and he has 93 Hobgoblin
    II in the hangar.
  * Its rate is `restock.how_fast`: first sale to last, a month at the least.
    By 90 days a thing that was gone after 50 counts half. A line on the plan
    goes by it too.
  * `_at_their_best_hub` asks what_to_start.at_best_hub, with the build cost
    out of build_economics. How many is the smaller of what he sells himself
    and what goes there: Jita would take 641 Nanofiber a week, and he sells
    88. For more of a thing there is What to start.
  * The route's `_economics_for_page` is `build_plan.product_economics` now.
    Suggestions come with their own economics, for their own hub. While the
    prices are over five minutes old the last answer stands, hub and all; the
    Overview never works one out (refresh=False).

- **HOW LONG A BATCH TAKES** (2026-12-26, "Yes please", still 0.6.0). "A new
  batch takes 0.2" for 50 Ion Blaster Cannon II was a guess of six hours: he
  had never built one, so there was no past job to go by, and the 26 hours
  for the 50 Tech 1 ones weren't in it at all. It is 1 day 15 h.
  * `restock.lead_time_days` takes each step's own time (`_attach_time`) and
    his past jobs only where there is none. Those were out the other way too:
    29 hours for 100 Small Processor Overclocking Unit I was 38.
  * It is what goes one after the other that counts. A part he builds runs
    beside the copying and inventing, which for most of his Tech 2 items is
    the longer of the two. What is in a job already has only the rest to go.
  * A line with nothing left to start, and Running low, are asked about a
    batch of his days of stock (`_new_batch`), through the same
    `_attach_materials` as the plan's own lines, and after them.
  * Found on the way: Running low said his two best sellers "sell too seldom
    to tell how fast", with 256 and 333 sales in 90 days. He has had
    neither up for sale since November. They are under "without a sale in the last 30 days" now,
    with the date of the last one. The next entry has them suggested too.

- **ARBITRAGE SCANS WHAT IS PICKED** (2026-12-26, still 0.6.0). The maintainer: "If I
  am only comparing against 1 hub, it still seems to scan all of the hubs",
  and then "I select from Jita to Dodixie. But it is giving me results for
  both ways". Both so.
  * It worked out every hub whatever was ticked and threw the rest away, so
    that a change of the ticks was free. That was from before a scan asked
    for sales histories: 240 of those at 100 a minute is why his scans took
    three minutes, and for one hub 200 of them were for nothing. It also
    loaded all seven hubs' prices, about 1,040 pages.
  * Now only the picked hubs are loaded (`station_trading.get_or_build_hubs`,
    `build_all_hub_caches(hubs=...)`), worked out and asked about. What the
    pages share is used if it is under five minutes old. If it isn't, the
    hubs of a narrower scan are kept in `_SOME_HUBS`, NEVER in
    `_STATION_HUB_CACHE`: every other page takes that to be all of them. So
    a narrow scan doesn't freshen Production's prices, and one of every hub
    does.
  * One or two hubs ask for as many histories as a minute allows, which
    needs no waiting; from three on it is `HISTORY_LOOKUPS_EACH_WAY`.
  * The form reads "From Jita to Dodixie", and is one way unless "and back"
    is ticked. The hubs came out of the Limits menu, where nobody would
    look for them. The hub you are at keeps its tick, hidden: it used to
    come back unticked, and was then missing when you started from another.
  * A hub is its TRADE STATION now, and not its region ("yes please").
    EVE hands out regions, and a route could end at a lone seller six jumps
    from Dodixie; the cheapest one is elsewhere for a third of the items
    there. `get_or_build_hub_caches` keeps the station's orders and nothing
    else, so everything after it does. The security ticks went with it:
    picking hubs does that. "Its price at every hub" is the station's too.
    What to know: with "Sell at once", a buy order placed at another station
    but reaching the hub is left out. Its `range` isn't kept
    (`_ORDER_FIELDS`), here or on Station Trading.
  * Station Trading loads the one hub (`station_trading.orders_at`), and
    Quick haul another hub's region through the same store when it is close
    enough. So of the scans, only Arbitrage from or to every hub still
    fills the pages that share the prices; the rest is the "Get new prices"
    button. Its page says how old the prices of ITS lists are (`prices_at`),
    where it said how old the shared ones were.
  * Material buying still loads all seven for one hub. Left: it is a tab of
    Production, whose other tabs want them.

- **WHAT TO START SHOWED SEVEN THINGS, FOUR OF THEM FLUKES** (2026-12-25, night,
  an hour after he installed 0.6.0). "I like the idea of what to start, but it
  doesn't seem to pull that many items. The ones it does pull are mostly ones
  that are one off high markups". He was right on both.

  * NOT MANY: the Build Plan kept 34 of the 43 free slots, and the 67 other
    things worth making were a number at the bottom. They are rows now
    (`choose`'s "more"), under a band, not ticked.
  * FLUKES, first reason: the ranking went by an hour in a slot, so a job of
    ninety minutes beat a day's work four times its worth. He starts jobs 81
    times in 60 days, about ten hours apart, four at a go, with 40 slots empty.
    So it goes by the JOB now, ten hours at the least (AWAY_HOURS).
  * Second reason: a price far above normal was taken at its word. 3,971 cases of
    it since September 2025, everything he can build, Dodixie, five to fourteen days
    later: 0.67 of the rise was left in the middle (0.83 after 3-7 days, 0.54
    after 10-21). RISE_KEPT. What to start alone counts it that way.
  * "A day", how many of a day's sales would be his, is in the place of "Lasts",
    which was a week for nearly all of them. The tables sort by a click;
    `_sortable.html` keeps the rows under a tr.band under it.

- **THE TECH 1 ITEM AS A STEP ON THE BUILD PLAN** (2026-12-25, night, "Yes" to
  it, still 0.6.0). See HOW_IT_WORKS and `build_plan._attach_materials`.

  * The line's profit counted building it. The line itself said "buy 40" when it
    was for something he had never built (no station, so nowhere to look for the
    blueprint), and otherwise had its minerals on the copy list without a word
    about the job. Both came of prices no older than five minutes, so mostly
    neither did, and it said "buy".
  * It counts what is in jobs. Claude had just told him he only needed 40 Large
    Remote Armor Repairer I for one line. They were in a job he had started
    himself, with an hour to go.
  * `price_with_substitutions` has max_depth, only and even_if_not_on_sale now,
    so that the plan can ask for one level at a time and make a step of each.
  * `committed_materials` used to go its own way and never knew of a swap.
  * How long a new batch takes left the part's job out until the day after:
    see "HOW LONG A BATCH TAKES".

- **WHAT TO START LOOKS AT ALL HIS HUBS** (2026-12-25, late, "Start next on
  list", still 0.6.0). The rule is in HOW_IT_WORKS, the reasons in the
  docstring of `what_to_start.py`.

  * `opportunities.selling(hub, item, orders, units, cost)` is the half of a
    row that goes by where it is sold. Both scans had it written out. The rows
    came out the same to the last digit on his data. Potential inventions rows
    now call it `sell_price` and `revenue`, like the other list.
  * On his data with real orders for Dodixie, Hek and Intaki: 4 of the 24 things
    to build go to Hek. Jita, Amarr and Rens can't be seen from the sandbox.
    It does not add much to the total while there are more things worth making
    than free slots, 37 were left waiting.
  * A FLUKE LOOKS LIKE THE BEST HUB. 'Integrated' Hornet was 1.6M at Hek, far
    over its normal price there, and came out on top. That is what the test at
    the normal price is for.
  * Its sales figures: whatever he could build and somebody sells at the hub now,
    looked up again after a WEEK, not two days (`wants_history`, the third item
    of `also`). That is up to about 480 items at each of his other hubs, after
    everything else in the queue of 40 a refresh, so it takes days to fill.
    Until then they are under "whose sales aren't looked up yet".

- **A HAUL LIST, NEW HUBS, AND BACKUPS** (2026-12-25, evening, "Yes" to three
  things off the list, still 0.6.0).

  * `where_to_sell.load`, /orders/where/load?hub=: see HOW_IT_WORKS. Every tick
    is worked out again on the server, so there is one way of filling a ship.
    `compare` and `load` share `_judged`. The ship box is a macro now
    (`ship_options` in _macros.html), for Arbitrage too. Sizes and jumps that
    aren't known are looked up on the top-up thread (`look_up_for_the_trip`).
  * WHAT THE BUILD PLAN WILL USE is off Where to sell, when "leave out stock my
    plans have claimed" is on, as it is for him.
  * THE FIRST DAY OF WHERE TO SELL showed what was wrong with it. He took nine
    things to Jita at 12:26 because the page said so. Four hours later the ones
    the app gave under a day (164 Warp Scrambler I) hadn't sold one, while
    163,000 of 267,000 Toxic Metals had. It had used his Dodixie share there.
    `market_share.NEW_PLACE` is the answer. Hek went from 19 better items to 6
    with it. LOOK AT JITA AGAIN once those orders are a few days old: 0.4 rests
    on Intaki and on four hours.
  * order_change_log has region_id and gone_at, written when an order goes
    (`undercut_check.store_character_orders`). Before, one he took down at
    Dodixie and then sold at Jita was counted as not selling at Jita.
  * `backups.py`. Nobody had a copy of anything. Restoring keeps the newer
    market data, copies the present first, and asks for the app to be started
    again.
  * TEN TESTS WERE ASKING EVE for sales figures in the background, since Where
    to sell wants those of whatever is listed. A test that opens a page with
    `refresh_in_background` on it needs `cd.top_up_sales_figures` stubbed.

- **HOW FAST IT SELLS, AND WHERE** (2026-12-25, "You can work on 2 and 3",
  still 0.6.0).

  * `market_share.py` goes by whole ORDERS now, by the hour. It counted
    days: 45 drones that went in an hour were 45 out of a day's trade. Read
    its docstring, the numbers are in it. Each of his 439 sell orders since
    October was predicted with only what was known the day it went up: half
    of them were gone in 0.43 of the time the old way gave, and 0.83 the new
    way. What is usual for him went from 8% to 28%, so What to start asks
    for about three times as many of a thing he has never sold.
  * TRIED AND NOT USED, all scored the same way: the item's own record alone
    (much worse), a price above the usual one selling slower (true, half as
    fast, but it scored no better), windows of 30 to 60 days, a power of the
    size, the volume of the last 7 or 14 days (a little better for the last;
    everything else here uses 30).
  * CLAUDE HAD TOLD HIM the guess was too short by half, from batches: days
    from a job finishing to the last one sold. That is another question. For
    about 40% of that time nothing of his was up for sale, and older stock
    went first. With both counted the new estimate is right in the middle
    for batches too (0.95, 135 of them).
  * `market_share.days_to_sell` is the one place a number of days is worked
    out. Four had their own division.
  * `where_to_sell.py`, /orders/where, from a button on My Orders: which hub
    each thing he has would do best at. It had everything he builds for an
    hour. The maintainer: "I think this might work better showing me which listed item
    or items I have built but haven't sold yet." So: a line for each station
    something is LISTED at, and one for what he BUILT that is in hangars.
    What makes price and speed comparable is WAITING_COSTS, 1% a day,
    measured on his own orders. Staying where it is listed doesn't pay the
    broker again; moving does.
  * Its sales figures come from `top_up_buildable_history(also=...)`: his own
    hub first, the other hubs get what is left of the 40.
  * The script behind "Get new prices" is `_load_prices.html` now, for both
    pages that have the button.

- **FOUR THINGS OFF THE LIST** (2026-12-25, "do first 4", still 0.6.0).

  * "Price is high" on What to start, Opportunities, Potential inventions,
    Manufacture and the Build Plan.
  * Repricing counted on all of them. IT WAS WRONG WHERE IT WAS COUNTED:
    `reprice_rate` divided by the days the change LOG had been running, four
    months, and an order is up for days. One reprice a month, for somebody
    who moves an order nearly every day at first; and going on like that for
    years, for something slow, when he stops after ten days. `reprices_in` reads it
    off his orders by how long each had been up. An item's own record is no
    better at telling (tried on the second half of his orders going by the
    first), so the per-item rate is gone. What to start takes the row's
    figure, for a week of stock, back out before it puts in its own.
  * Overview, Loot and finds: `report.get_found_sales` in place of
    `get_unmatched_sales_by_item`.
  * On the pages about one blueprint, what is typed above works the job out in
    place. The page is fetched and `#job-result` taken out of it.
  * How they turned out held older batches against TODAY'S fee rates. His
    skills took 1.2 points off in December, and that read as 149M of extra
    fees on all of them, which he was told was repricing. It wasn't: with the
    fees of the month before each batch they come out a little under.

- **HOW THEY TURNED OUT** (2026-12-25, still 0.6.0). A second half to Jobs,
  `/jobs/results`: expected against got. `turned_out.py`, table
  `batch_forecasts`.

  * Nothing the app had said was on record, so for older jobs the same
    function (`build_economics.product_build_economics`) is fed the usual
    prices of the days before the job, from `market_history`. That works: over
    897 jobs it comes within 10% of the cost on record nine times in ten. It
    must not see today's: `price_to_expect` would swap in what people pay NOW,
    so the price that went in is taken back out (`asking_price`).
  * EVE forgets a job after 90 days and the two job tables with it. The dates
    and the cost are kept in `batch_forecasts`, and a job forgotten before
    this existed is read back from its row in `transactions`.
  * Prices that are missing are fetched with the sales figures
    (`turned_out.wants_history`).

- **A MATERIAL WITHOUT A PRICE COUNTED AS FREE in what a batch cost**
  (2026-12-25, found with the page above). `sync_manufactured_lots` threw
  `price_materials`' lines away and with them "market_unavailable". While ESI
  answered 429, a batch went on record at a thirteenth of its cost, for good.
  Now it waits. `is_counted_short` finds the old ones, which cost less than
  the lowest their materials had been in two months: 13.

- **A PART HE MADE COUNTS AT WHAT IT COST HIM** in the batch it goes into
  (2026-12-25, "fix that"). It counted at its market price since his builds
  moved to the corp hangar in October: `price_materials` leaves corp stock out
  for a finished job, and the part is gone from the hangar by then anyway.
  `parts_he_made` goes through the ledger instead, so no stock has to be
  looked at. Batches from before October have it right already, which is why
  `corrected_cost` first looks which of the two an old one is nearer to.
  Between them the two corrections touch 77 batches, once, when `note_batches`
  first writes down what was expected of them. The log names each.

- **CLEAR FINISHED ON THE BUILD PLAN** (2026-12-25, still 0.6.0). The maintainer: "I
  would like a button that clears all finished jobs at once". It archives, so
  nothing is lost. Doing it showed that `complete` meant nothing left to
  START: four of his twenty lines said "Done" with 0 delivered and all of it
  in jobs. Done is delivered now, and the others say "All started".

- **THE JOBS PAGE, AND DECRYPTORS** (2026-12-24, 0.6.0 too). The maintainer asked what
  else would improve the app and said "go ahead" to these two. Over the month
  before, 2 of his 48 manufacturing slots were busy on average.

  * `my_jobs.py`, `/jobs`. `build_plan.hand_out` shares the plan's jobs over
    the characters, and What to start uses it too: both used to take a COUNT
    of the plan's jobs off the total, so it could offer him a T2 job for a
    character whose last slot the plan needed. The jobs fewest characters can
    run go first: his plan's 31 only all fit that way.
  * A message when a job ends (`app_window.notify`): a small window of the
    app's own in the corner of the screen, with a switch and "Show me one"
    under Settings, The app. The first try was a Windows notification.
    Windows took four of them from his PC without an error and he saw none:
    it holds them back while something fills a screen. The maintainer saw the new one
    the same evening: "That worked". Don't go back to Windows' own.
  * `industry_calculator/decryptors.py`. 51 of the 150 things he could invent
    are better with one, 7 of them only pay with one: about 6.5M a day more
    if he kept all of them in stock. The guess that saves pricing each item
    nine times picked what pricing all nine would, for all 150.
  * A copy that has yet to be invented was planned at ME 0. It is what
    comes out of the invention now (`invented` on the manufacturing step).
  * What it still doesn't do: say which decryptor on the Invention tab, or
    look at a decryptor's price anywhere but the hub.

- **HOW LONG A JOB TAKES, AND WHAT TO INVENT** (2026-12-24, 0.6.0). The maintainer:
  "Keep building", to an offer of job times so that What to start could tell
  a two-hour job from a three-day one.

  * `industry_calculator/job_time.py`. The formula was fitted to his own jobs,
    not taken from a wiki: 751 manufacturing, 101 invention, 78 copying and
    218 research jobs all come out at a round number of seconds, the same for
    every job of a blueprint. Two things that were not obvious: a T2 blueprint's
    science skills take off 1% a level each but its rigging and harvesting
    skills nothing, and copying goes by copies x runs.
  * The times come from EVE Ref with the recipes, which this app had always
    downloaded and thrown away. A database from before 0.6.0 asks once at
    startup for the blueprints he has (`start_times_import_if_needed`, some
    480 small requests). Tried for real that evening: 2,026 times for 479
    blueprints in 12 seconds, none left without one, and 99% of his 1,372
    jobs that could be checked come out exactly or within a skill level or
    two he has trained since. "Job times:" in the log says it ran.
  * What to start ranks by what an hour of a slot earns, with 3 hours added to
    every job: he collects them 2.8 hours after they end in the middle case.
    `COLLECT_HOURS`.
  * `what_to_invent.py`, the Invent side of that tab. 15 of his 49 science
    slots were free, 75 of 150 inventions would pay, and 67 of those he had no
    copies of and under a week of stock. "Add to my build plan" hands a row to
    the Build Plan, which already knew how to follow copy, invent, build.
  * Two runs left on an old T1 copy used to be enough to say "invent": it
    copies first now unless what he holds is good for at least half of it.
  * `estimate_install_cost` can price copying. His last 30 copying jobs came
    out within 11% of what it says.
  * Three tests had been asking EVE for sales figures since 0.5.0, through the
    background refresh a page starts. A test that opens a page stubs
    `app_routes.character_data.top_up_sales_figures`.
  * What it still doesn't do: research jobs. Looked at, and not worth a list:
    15 of his 182 originals are under ME 10 and those are in the lab, and TE
    buys time his slots have plenty of.

- **WHAT TO START, NOT LISTED, AND WHAT PEOPLE PAY** (2026-12-24, 0.5.0).
  The maintainer: "lets keep building out more. What is the next step?", then yes to
  all three of these. They came out of his data that afternoon: 40 of 48
  manufacturing slots free, and hundreds of millions of finished goods in
  hangars with no order up.

  * `market_history.price_to_expect`. Every page that prices something he
    makes asked the lowest sell order what it sells for. 48 of his 243
    Opportunities rows ask over 10% more than anybody has been paying, and
    10 of those turned from a profit into a loss. Measured against his own
    811 item-days of sales at Dodixie: the middle one of the last FIVE daily
    highs is within 10% of what he got 81% of the time, of the last 14 days
    71%, of the last 30 (what arbitrage used) 62%. Arbitrage uses it now too.
  * It is only as good as the stored history, and nobody refreshed that for
    what he builds: ten days old for half of it. `top_up_sales_figures` does,
    on the background threads, after a refresh. NEVER from a page or a test.
  * `what_to_start.py`, a tab on Production. His Build Plan wanted 31 of the
    40 slots that day, so those are kept unless he ticks the box. Under 5%
    on what it costs is left out, and what is left out is named at the
    bottom.
  * `unlisted.py`, from a button on My Orders. About a quarter of what it
    finds would sell below what it cost him, which may well be why it isn't
    listed: hence the gain and loss filter. Only the primary character's
    orders are known, so an alt's listed goods can show up in it.

- **A T2 ITEM'S T1, AND FOUR THINGS HIS EXAMPLE TURNED UP** (2026-12-24,
  0.4.1). The maintainer: "How does potential inventions weigh t2 items when I can
  create the t1 cheaper? example is 425mm railgun 1 and 2". It always
  bought it. `test_building_the_t1.py` covers all of this.

  * Potential inventions builds the T1 when that saves 10%, or when none is
    for sale (`cost_build_from_type(parts_from=...)`, which uses the
    shopping list's own `evaluate_substitution`). The row says "T1 built".
  * What a hub couldn't supply was FREE in every total: ten needed, one on
    sale, one paid for (`_fill_sell_orders`).
  * `_get_blueprint_system_id` was given a corp Office and found no system,
    so the job page and Potential inventions used the SELLING hub's cost
    index: 7.76% for 3.49%. Checked against his real jobs: one run came to
    256,007 before, 164,987 now, and EVE charged about 161,500. Opportunities
    had it right all along, so two pages disagreed about the same job.
  * "Build parts that save 10%" compared an Office with a station and so had
    never suggested building anything from a corp blueprint, with the
    option on.
  * That rule also counted every character's minerals. It counts the
    builder's now, at what was paid, like the Manufacture tab.
  * Then "yes" to the same on Opportunities, Manufacture and the Build Plan.
    One function decides and prices it, `substitution.price_with_parts_built`,
    with his blueprint from `substitution.t1_blueprints`. Opportunities goes
    through `cost_build_from_type` now, not its own copy of those steps. On
    the job page the T1's job is a figure of its own (`t1_built`), because
    the install cost he can type in is only the other one's.
  * The Build Plan took EVERY install cost from the hub he sells at. It uses
    the station of the plan line now, or where he last built the item, or
    anything at all (`last_built_location(cur, None)`), and prices a line
    again when that changes. His came down by a third.
  * On his data it changed five T2 items out of all he has copies for. Two
    of them went from a small loss to about break-even.
  * 0.4.2: "Yes price R.A.M as built". The Build Plan couldn't price an item
    whose R.A.M. nobody was selling at the hub (Armor/Hull Tech at Dodixie).
    What comes several to a run (`in_batches` in `part_blueprints`) counts at
    its share of one, on all four pages, and stays on the materials list with
    `from_batches_of` on its line: charging a whole run to one item would
    have been a hundred times too much.
  * Also 0.4.2: a T1 whose price couldn't be looked up was called "not for
    sale" and built. It is left as it was, with "couldn't look up".

- **BROKER FEES ARE WHAT EVE CHARGES** (2026-12-23, also 0.4.0). The maintainer: "If
  a structure says it's fee you should assume that is correct, but leave me
  the option to change it if needed", then "Yes, please correct those" to
  the two things checking that turned up.

  * One lookup, `arbitrage_calculator.get_broker_fee_rate_for(location)`,
    believes in this order: typed in Settings, really charged, the
    structure's name (`broker_rate_in_name`), his skills.
    `get_effective_fee_components(location)` is what pages call. GIVE IT THE
    STATION THE ORDER GOES UP AT; without one it is only the skills.
  * Really charged: `note_charged_broker_rates`, at every refresh, from the
    order log and the wallet, kept in `charged_broker_rates`. It is exact
    (Dodixie 1.1497%, where the skills say 1.5%: standings). It needs two
    charges that agree, so a station with one order (Hek) still gets 1.5%.
  * A structure's fee is TWO journal entries. brokers_fee is the owner's
    share: exactly 0.300% at "Cheapest Market BE SMART 0.3%" in August,
    exactly 0.400% since September 1st with the old name still stored. The
    SCC's 0.5% is market_provider_tax, which was thrown away until 0.4.0 and
    now counts as a broker fee everywhere (`report.BROKER_FEES_SQL`).
    CONFIRMED 2026-12-24 in his own wallet: "SCC surcharge at <structure>",
    0.5% of every new order, 119 of 119 in the same second as the
    brokers_fee, and reduced by the relist discount on a reprice like it.
  * ESI goes back 30 days, so the SCC's share before that is lost. For him
    that is well under 1% of his profit.
  * A structure's name is read again once a day
    (`market_universe.reread_structure_names`); it used to be read once.
  * EVERY TEST HAS ITS OWN DATA FOLDER now (top of test_support.py). The
    JSON caches used to be the real ones, so running the suite on his PC,
    which publish.py does, could leave the app with made-up EVE prices for a
    day. Five older tests only passed because of what others left there.

- **EVERY PAGE HAS THE ONE-SCREEN LAYOUT, and three figures got better**
  (2026-12-23, version 0.4.0). The maintainer asked for the next improvements, got a
  list of five, and said "You can continue with all those changes".

  THE FIGURES:

  * `market_share.py` (worked out anew on 2026-12-25, see there): how much of
    what trades is really his, measured from
    his own orders, item by item, buying and selling apart. It was 20% for
    everything. On his database the middle item is 8% selling and 2.3%
    buying. Every "fills in N days", Standing orders, Material buying,
    Arbitrage's Days to sell and ISK/day go by it. Checked by measuring up
    to a date and predicting the two weeks after: nearer than 20% for 56 of
    73 items over three dates, and still only rough (a typical miss is
    three to eight times). Read its docstring before changing what counts
    as a trade of his: the price is what tells them apart.
    `get_market_share` is now only the fallback.
  * Production can rank by profit per day (`standing_orders.earning_rate`).
    The bands stay above it: he chose those first.
  * A price that could not be looked up is not "no sell orders" any more
    (`market_lookup_failed` on `price_materials` lines). ESI trouble is one
    line in the log; anything else leaves its traceback.
  * Trends > Movers ranked giveaways: a SKIN handed over for 0.01 ISK made
    the next ordinary sale a rise of 60,050,000,000%.
    `market_volatility._real_prices` leaves such days out.

  THE PAGES. What they share is in base.html, once: the `:where(.fill)`
  styles, and `wireTabs`, `wireRowStrip`, `openInGame` and the other
  EVE-client buttons, `say` (instead of alert), `askFirst` (instead of
  confirm), `iskInWords`, `data-seconds`/`data-old` ages, `data-sure`. Use
  those; four pages had four copies of the EVE buttons.

  * Station Trading and Arbitrage no longer draw their tables twice. The
    script's copies are gone: the page opens again when the scan is done,
    and picks a running one up if you left and came back. The arbitrage
    status answer has `hubs_ready`, not the routes.
  * Arbitrage is ONE table of every hub, both ways (`_all_routes`), and its
    own click-to-sort is gone, so `_sortable.html` is the only one. The
    limit on units still goes by what the whole market takes in N days;
    only the Days to sell column is his.
  * Its "freight" tick means the hauling service's m3 from Settings, not
    "no limit". There is no fee in it.
  * Build Plan: a list, with the picked line beside it.
  * Settings: sections on the left. Each keeps a form of its own.
  * Trends draws its chart on dates, at the size of the window.
  * An estimate of days goes through the `days` filter (app.py), which says
    "over a year" past 365. His list read "142105d".
  * My Orders hid a compared hub's prices behind the Open in EVE button at
    1440 wide. Its Item column is a `.name` column now, so it gives way.

- **PRODUCTION IS LAID OUT AGAIN, and the menu is spread down the window
  (2026-12-23, version 0.3.0; the maintainer's picks: "Production", "Spread it
  out").** Same look as the Overview and My Orders. What to know:

  * `production.html` is the frame: heading, tabs, scripts. Each tab is a
    file, `_production_*.html`, and what they share is in
    `_production_macros.html`. There is ONE shopping list and ONE materials
    table now; there were two and four.
  * The styles the one-screen pages share live in base.html, under
    `:where(.fill)`: no weight, so a page's own rule wins, and nothing
    outside a `.fill` page is touched. Use those for the next page.
  * A shopping list takes the table's place instead of going under it, and
    the table behind it keeps its ticks and runs (`picked`).
  * The one-job tabs have a list of blueprints instead of a dropdown. Its
    buttons belong to the form above it, and two things depend on the ORDER
    in the page: "Work it out" is the form's first button, so Enter presses
    it, and the hidden blueprint_item_id comes after the list, so a click
    beats the one already chosen.
  * `/production` with nothing after it goes to the page as it was left
    (`_LAST_VIEW`), in memory only.
  * Opportunities and Potential inventions show every row now
    (`OPPORTUNITIES_DEFAULT_LIMIT`); the before-fees figures are tooltips.
  * THE RANKED TABS USE PRICES UP TO AN HOUR OLD
    (`station_trading.peek_recent_hub_caches`), and always say how old. The maintainer
    said yes to that. They used to go after five minutes, in the middle of
    picking. The undercut checks, the shopping list and the Build Plan keep
    the five (`peek_full_hub_caches`): those are acted on at the price
    shown. Don't swap one for the other.
  * The icon is new too: a twin-hull freighter, "dark and cinematic", with the
    name on it from 48 pixels up. The ship is an original design and not one
    of the game's, on purpose. What drew it is in `Claude outputs`
    (`EVE Trader icon source.zip`), which is never published.
  * Getting new prices, looking up sales or ranking another way keeps what
    is ticked and typed (`keepPicks`), for that one step only, on purpose.

- **IT HAS ITS OWN WINDOW (2026-12-22, version 0.2.0).** `app_window.py`;
  read its docstring first. Points that are easy to undo by accident:

  * The window needs the main thread, so Flask runs on another one.
  * Nothing about the window may stop the app opening. Every way it can
    fail ends in the browser, and says why in the log ("Using the browser:
    ..." or "EVE Trader's own window couldn't be used: ...").
  * It was written without a Windows machine to run it on, from
    pywebview 6.2.1's source. The version is pinned for that reason: read
    `platforms/winforms.py` and `edgechromium.py` again before moving it.
    First things to check on a real one: right-click has Copy and Paste,
    Ctrl+F works, it reopens where it was, and the window on a second
    monitor with different scaling.
  * pywebview turns off the right-click menu and the browser shortcuts;
    `engine_ready` turns them back on. A new top-level link to another
    site opens in the browser by itself (`navigating`).
  * A window has no loading spinner: base.html shows a bar while a page is
    on its way.
  * One copy at a time is now decided by a Windows mutex
    (`app_lifecycle.wait_for_turn`), not only by asking the port. The
    installer looks for the same name.
  * The build is a folder now, `dist\EveTrader\`, and needs `-y`:
    `.\.venv\Scripts\python.exe -m PyInstaller -y eve_trader.spec`

- **A PASS OVER THE WHOLE APP (2026-12-22, "do a full thorough debugging of
  the entire app").** What changed that you would trip over:

  * PAGES DO NOT WAIT FOR ESI ANY MORE. `refresh_in_background` starts the
    refresh, the page draws what is stored, `/refresh/status` tells it when
    there is more, and it reloads itself only if nobody has touched it.
    Never call `get_or_refresh_character_data` from a page. The Overview
    never asks ESI for an order book (`known_order_statuses`).
  * PRICES HAVE FOUR SIGNIFICANT FIGURES. `price_tick.next_below/above` is
    the only way to make a suggested price.
  * ESI LEAVES OUT DAYS WITH NO TRADES. `market_history.per_day` divides by
    the days asked about. Never average the rows.
  * A FAILED LOOKUP IS NOT AN ANSWER, and must not be stored or counted as
    one. None means "couldn't be asked"; scans report how many as
    `not_checked`.
  * A finished build is stored as a purchase with a NEGATIVE
    transaction_id. Anything that means "bought" needs
    `transaction_id > 0`: Trends and Material Buying both forgot.
  * ESI lists a copy that is in a job at its full run count until the job
    is delivered. `get_blueprint_item_ids_in_use`.
  * One market scan serves Station Trading, Arbitrage and Material Buying
    (`get_or_build_full_hub_caches`); there is one order-book fetcher
    (`market_browser.fetch_region_order_book`). Since 2026-12-26 an
    Arbitrage scan of some of the hubs is the exception: see
    "ARBITRAGE SCANS WHAT IS PICKED".
  * `db.reuse_connections` keeps connections open for the length of a page,
    and `db.remembered` keeps an answer for the same length. Both are for
    speed only; anything committed clears the second.
  * Job costs are EVE's formulas and were checked against 1,275 real jobs
    (`test_science_job_fees`). Research weights are running totals.
  * Game data (recipes AND ores) downloads by itself and from Settings.
  * The suite no longer calls GitHub (`EVE_TRADER_NO_UPDATE_CHECK`).

  New tests: `test_esi_trouble`, `test_market_rules`,
  `test_pages_dont_wait`, `test_app_guards`, `test_plan_counts_once`,
  `test_science_job_fees`, `test_http_pool`.

  Known and left: `/holdings/tag` with a made-up type_id is a 500 (it
  shows the error page; nothing in the app can send it).

- **THE MENU IS ON THE LEFT, and the Overview and My Orders are laid out
  again (2026-12-22, the maintainer's picks: "A: menu on the left", "Overview and My
  Orders first").** Both fill the window. The character picker is in the
  menu, on every page, and keeps you where you are. Production followed on
  2026-12-23. The other pages have the menu and nothing else new, and are
  done one at a time after he has seen the last one.

- **CLOSING THE TAB CLOSES THE APP, AND THERE IS A QUIT BUTTON
  (2026-12-22, the maintainer asked for both).** `app_lifecycle.py`. Two signals:
  pages say "open" and "closed", and one page holds a connection open.
  Both are needed -- a browser that is shut down whole never sends
  "closed" (0 of 6 measured), and the connection cannot tell a closed
  browser from an unloaded tab. Read that module's docstring before
  changing it. Exits about ten seconds after the last tab, and waits for
  a data refresh to finish first. A tab hidden for over an hour when the
  whole browser is closed leaves the app running, on purpose.

- **THE ARBITRAGE ALERT WATCHER IS GONE (2026-12-22, the maintainer's yes).** It
  scanned about 1,040 order-book pages every five minutes, all day, with
  or without a tab open, to fill a panel he did not use. It was also the
  source of the back-to-back failed scans below: one attempt per hub.
  `app_routes/alerts.py` is now an empty file that can be deleted (it
  could not be deleted from the session). Consequence: the first
  Arbitrage scan after a while fetches the order books itself.

  The running app never sent undercut alerts. `undercut_check.py` does
  that only when run by hand with a Discord webhook set.

- **A LOW BUDGET READING LOCKED THE MARKET SCAN OUT FOR GOOD
  (2026-12-22).** Under the 2,000-token floor a scan was refused, a
  refused scan makes no request, and only a request updates the reading,
  so the app quoted the same number for eight hours. A reading older than
  `BUDGET_READING_MAX_AGE_SECONDS` is now re-read with one page first.

  What took it that low: a scan failed and every caller queued on the
  cache lock ran its own full scan in turn. A failure now holds off the
  next scan for `SCAN_FAILURE_COOLDOWN_SECONDS`.

  Why those scans failed is still only a guess (the log said FAILED and
  nothing else), but a single bad page is now asked for again, twice,
  and the log names the reason if it still fails.

  Measured cost: about 1,040 pages for five hubs, up to 2,080 tokens
  when every page has changed. One scan per five minutes fits easily.

- **STOCK THAT WAS USED LEAVES THE LEDGER (2026-12-22, the maintainer's yes).**
  Nothing removed fitted, consumed or lost units from `lots`, so FIFO
  matched new sales to purchases that were long gone and a good flip
  could show a loss. `used_up_stock.py` compares the ledger with what is
  on hand (assets, sell orders, open contracts; NOT rigs in rig slots)
  after each sync and records any shortfall with a date.
  `matching.run_matching` replays those records.

  The `used_up_stock` table is the one derived table that is NOT rebuilt
  each refresh. It holds when each shortfall was noticed, so later usage
  cannot rewrite an earlier sale. Do not clear it casually: the next run
  re-estimates all of history. First-run dates are an estimate (as early
  as possible without leaving any sale short); after that the gap is one
  refresh. Newest-first matching was considered and rejected -- it moves
  other items the wrong way.

  Known limit: removing a character makes its stock look used up. Adding
  it back within REAPPEAR_DAYS (7) undoes that; later does not.

- **"Net after fees" leaves out fees on stock with no purchase record
  (2026-12-22, the maintainer's yes).** Its revenue was never in the figure.
  `report.get_untracked_sell_fees`; the amount is shown on the card and
  in the table. The "Broker fees" card is still the whole account.

- **BROKER FEES WERE CHARGED TO THE WRONG UNITS (2026-12-22).** the maintainer
  reported a Profit by Item row showing a loss that was really a profit.
  `_prorate_fees_by_quantity` divided an item's broker fee by units sold
  WITH A PURCHASE ON RECORD plus units held. Anything in neither group
  -- looted, mined or built stock that was sold, or material used up in
  a job -- pushed its fee onto the units that were there. The time-range
  views did not divide at all: the whole range's fee went to whatever
  had sold.

  The rule now, in one place (`report._share_fees`): a fee is shared by
  every unit it was paid for, and units with no row keep their share.
  Sell side: sold (matched + unmatched) + open sell orders; a range
  counts only open orders whose `issued` falls inside it. Buy side:
  units bought. The remainder lands in the Overview's "Broker fees not
  charged to the sales above" line, which is a subtraction, so the page
  still foots.

  Unlisted hangar stock no longer shares a listing fee it never paid.
  That moves breakeven floors slightly, and `get_breakeven_by_type(
  listed_only=True)` scales the fee back to the listed units so a
  part-listed item's My Orders floor is not set too low.

  Also: sales tax the journal stamped one second after its sale was
  dropped, showing the sale as tax-free (`matching._realign_late_tax`).
  Test: `test_broker_fee_share.py`.

- `test_public_contracts.py` had a fixed expiry date in its fixtures and
  began failing on 2026-12-20 with nothing wrong in the app. Now
  relative to the clock.

- **SIX COPIES OF THE APP WERE RUNNING.** The actual root cause of four
  days of ESI rate-limit failures, found 2026-12-18 by listing processes
  rather than reading error text: twelve `EveTrader.exe` processes, six
  instances (bootloader + child each), the oldest up since the previous
  morning.

  `_select_app_port` scans upward from 5000 when the port is busy, so
  every launch after the first started a COMPLETE second application --
  its own Flask server, character-data watcher, alert watcher and update
  check -- all against one database, one token set and one log file. Six
  instances polling ESI from one IP with one application id is what
  drained the limits. The port scan was a kindness that turned "the user
  double-clicked the icon again" into "another copy runs for a day".

  It also explains the log that read like a single process looping:
  "Matching complete" three times in 26 seconds was three PROCESSES, each
  with its own in-memory refresh cache, each certain it was alone. (The
  TTL-from-cycle-start bug above was real too, and compounded it, but it
  was not the whole story and I would not have found this from the log.)

  A launch now asks `/__eve_trader_instance` whether an EVE Trader is
  already listening on 5000; if so it opens that window and exits. The
  port scan survives only for something that is NOT this app holding the
  port.

  **HOW TO FIND THIS CLASS OF BUG, because six rounds of mine did not:**
  the error text names the endpoint that was refused, never the thing
  doing the refusing. `Get-Process` answered in one line what four days
  of reading messages did not. When ESI says "too many requests", count
  the requesters first.

- **THE REFRESH LOOP** (`character_data.get_or_refresh_character_data`)
  -- the root cause of four days of "ESI keeps rate-limiting us", and it
  was not the market scan at all. `now = time.time()` was captured at the
  top of the function, before the lock and before any work, and
  `expires_at = now + TTL` was set at the END. So the next refresh fell
  due 300 seconds after a cycle BEGAN, making the real interval 300 minus
  the cycle duration -- and a cycle is six characters' wallet, journal,
  transactions, orders, assets, contracts, blueprints and jobs, plus
  every corp's assets/blueprints/jobs, manufactured lots and a full
  matching run.

  Once a cycle outlasts the TTL the expiry is already past when written,
  so the next page view starts another, and each thread queued on the
  lock re-checks against its own clock and runs its own. The maintainer's log,
  2026-12-18: `Matching complete` at 00:10:22, 00:10:46 and 00:10:48 --
  three full cycles in 26 seconds on a five-minute timer, with a 429 on
  `wallet/journal` in the middle of them. A DIFFERENT rate-limit group
  from the market one, which is what finally pointed away from the scan.

  SELF-SUSTAINING, which is why four rounds of market-side fixes changed
  nothing: the cycling drains every limit group, the 429s make each cycle
  slower, and slower cycles make the expiry staler. The market-order
  budget could never refill because the app was never idle -- including
  during the 15 minutes of "leave it closed" I kept recommending, if the
  app was open.

  Both failure paths had the same shape (a 30-second backoff measured
  from the start of a cycle that had already taken minutes).

  LESSON, recorded because I got this wrong four times: the error text
  names the endpoint that happened to be refused, not the thing doing the
  refusing. Four rounds went into the market scan because the market
  scan is what the message said. The timestamps in the log said
  otherwise from the start.

- **Ranking a store no longer costs you the next market scan**
  (`lp_store.LIVE_PRICING_OFFER_BUDGET`, `market_browser`) -- the maintainer,
  2026-12-17: `Cache warm failed: 429 ... /markets/10000032/orders/`.
  Making every offer rankable turned a 57-offer store into ~100 live
  calls against the one endpoint ESI rate-limits, and the module comment
  blessing the live fallback still said the count was "bounded by the
  offers whose runs are recorded, which is a handful". Three parts:

  * a budget of 25 OFFERS per cold ranking, consulted at BOTH pricing
    sites (resale and blueprint); the remainder is listed with the fix in
    the reason. Inert on a warm snapshot, which makes no calls at all.
  * `market_browser._get_with_rate_limit_backoff` -- the per-item path
    was a bare `requests.get` with no 429 handling while the async
    fetcher has honoured `Retry-After` since February. Same constants,
    imported, not restated. A persistent refusal now raises
    `RateLimited`, and `_product_sell_price` reports it as a volume
    problem instead of "couldn't fetch a price for this item".
  * a 60s per-(region, type) cache on `fetch_region_order_book`, because
    25 offers sharing one turn-in item made 26 identical calls for it.
    Only a COMPLETE page walk is cached: a truncated book reads as a thin
    market, which is a claim about the item rather than the fetch.

  Watch for: a test that reuses one (region, type_id) across cases now
  gets the cache on the second ask. `test_market_browser_pagination`
  needed `mb._ORDER_BOOK_CACHE.clear()` between its two.

- **My Orders rows stopped reshuffling** (`undercut_check.get_order_statuses`)
  -- it fanned its per-order lookups across a thread pool and collected
  them with `as_completed`, so rows arrived in whatever sequence finished
  first and the only later sort (by `under_breakeven`) is stable, which
  preserved the shuffle. The page moved under you on every refresh.
  Collected in submission order now, with an explicit `ORDER BY
  co.order_id` behind it. `test_breakeven_visibility` already asserted
  that sort was stable for exactly this reason, but against a FIXED list,
  so it could never see the list itself arriving shuffled -- case 6 now
  makes the second order's lookup finish first.

- **A loyalty store names the items it has never held**
  (`lp_store._name_unnamed_items`) -- every other name in the app arrives
  as a side effect of owning something, so a brand-new event store
  ranked fine and rendered `type_id 98247` for most of its rows. Only the
  missing ids are fetched, once. Also added
  `test_support.block_item_names`, because that change immediately put
  `test_lp_store` on the network and it still passed: a failed names call
  is swallowed on purpose, which is the same way the
  `fetch_market_prices` call hid.

- **A loyalty store can be added by corporation id** (`db.add_lp_corporation`,
  `/production/lp_corporations/add`) -- Fuzzwork's list does not carry
  event stores, and both the picker and `--lp` matched against that list,
  so Nexus FreeNet (1000513) was unreachable from either even though
  `evaluate_offers` only ever needed the id. `--lp <id>` now ranks an
  explicit id whether or not it is listed; a name query still has to
  match.

  `lp_corporations` gained a `source` column because the list is
  REPLACED WHOLESALE on every refresh: without it a hand-added store
  worked right up until someone pressed Refresh, which is the worst kind
  of working. The delete is scoped to fetched rows, a NULL source (every
  row on an upgraded database) counts as fetched, and a manual row whose
  id the publisher later lists is reclaimed by the refresh -- the
  published name is then the authority and the store stays selectable,
  which is all it was added for.

- **Stores that cost no loyalty points** (`lp_store._price_required_items`,
  `_lp_cost_unit`) -- Nexus FreeNet, the Winter Nexus 2026 event store
  (corporation **1000513**), charges 0 LP and is paid in ISK and Cryonic
  Components. Every one of its offers used to land in unrankable saying
  "ISK per LP is meaningless", which was true and useless. Offers are now
  ranked per unit of whatever they actually spend: the denominator is
  NAMED on the row (`cost_unit`), rows are GROUPED by it so two
  resources never interleave in one ordering, and `isk_per_lp` is None
  rather than quietly holding ISK-per-component. The bar an item-paid
  offer has to clear is what the item itself would fetch net of the sell
  fee -- better founded than the LP benchmark, which is a figure the maintainer
  sets by hand.

  Two traps, both of which produce plausible numbers: charging the
  denominator as a cost as well as dividing by it, and filling in
  `isk_per_lp` anyway. Both are revert-tested.

  The event ends **7 Jan 2027**. A store ranks from its corporation id
  alone -- `/production?activity=lp_store&lp_corporation_id=1000513&rank=1`
  works whether or not the picker lists it, since nothing validates that
  id against the stored list.

- **Token freshness** (`auth.TOKEN_REFRESH_MARGIN_SECONDS`,
  `character_data._token_at_use`) -- `get_token` now refreshes 60s before
  expiry instead of after it, and every sync step fetches its own token
  at the point of use rather than carrying one from the top of the cycle.
  Together these removed five 401s per refresh cycle from the maintainer's
  2026-12-12 log. A corp 401 and a corp 403 also no longer read alike
  (`_why_unreadable`): 401 is a rejected token, 403 a missing in-game
  role, and the candidate rotation around them was built for the latter.

  **NOT done, deliberately:** a central refresh-and-retry-on-401 inside
  `esi_client`. It is the more general fix and it would also cover a
  single pagination walk outrunning the margin, but it touches every
  authenticated call in the app, and the two changes above remove the
  cause rather than catching the symptom. Revisit if 401s reappear in a
  log -- the evidence will be there now.

- **No console window; a log file instead** (`app_log.py`) --
  `app_log.install()` is the first thing `app.py` does, and it tees
  `sys.stdout` / `sys.stderr` to `%APPDATA%\EveTrader\eve_trader.log`
  (1 MB, two older files kept). In a checkout output still reaches the
  terminal as well, and only the file copy is timestamped. Ask a tester
  for that file rather than a screenshot of a console.

  **The lesson worth carrying: build it, then RUN it.** The first real
  frozen run exposed a bug no checkout can reach -- Click writes Flask's
  startup banner as bytes on Windows, `_Tee.write()` did `str(text)`,
  and a bytes repr escapes its own newline, so the log got `b"..."`
  literals with three messages concatenated onto one line. A packaged
  build that has been compiled but never launched is untested.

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

0. ~~**One unexplained suite failure, 2026-12-12.**~~ **SOLVED
   2026-12-16: `test_corp_hangar_blueprints.py` was calling ESI.** Its
   `get_build_vs_buy` reaches `estimate_install_cost` ->
   `get_adjusted_prices` -> `esi_client.fetch_market_prices`, and the
   file never called `test_support.block_market_prices`. Fixed by adding
   it.

   WHY IT TOOK THREE TRIES TO NAME, because the same trap is still set
   for the next test: that lookup CACHES TO DISK, so on any machine that
   has run the app the cache is warm and no request goes out. It fails
   only on a cold cache -- a new tester, a CI box, or a sandbox with no
   egress. `block_market_prices`' own docstring warned about exactly this
   and the file had simply been missed.

   AND THE DETECTOR WAS USELESS, which is the part worth remembering: a
   sitecustomize that records or blocks non-loopback connections catches
   nothing here, because the agent proxy listens on LOOPBACK -- every
   outbound call looks local. Blocking at the fetcher, which is what
   `test_support` does, is the only check that works. A clean "no
   external connections" scan proves nothing on its own.

1. **Do the two new hubs actually command a premium?** My Orders -> Where to
   sell answers it for what he builds, once their sales figures are in
   (2026-12-25). At Jita he got 3.3% of what trades in his first 11 orders, against
   the 10.4% the app assumes of a new place (2026-12-30): it may be three times too
   hopeful about Amarr and Rens too, where he has never sold and his plan has four
   lines for. For everything else the measurement is Production ->
   Opportunities with the hub set to one of the new ones. Three
   outcomes: rows appear; empty (the scanners' order-count and ISK-depth
   floors are rejecting the hub, and want to be per-hub); or a cold
   market cache (press "Get new prices" first). Note the
   order-count/depth floors no longer remove rows from EITHER Production
   scanner as of 2026-12-11, so an empty table now means the hub itself
   has no order book rather than that demand was screened out.
2. ~~The Manufacturing tab's install-cost override is still
   reload-only.~~ Done 2026-12-25.
3. **Unknown whether the public contract scan ever finished.** One run
   of `--contracts-scan` will say.
4. **0.6.2 went to GitHub on 2026-12-28.** 0.6.3 was never put out: 0.6.4 has it
   all. The steps and the notes to paste are in `Claude outputs/Release 0.6.4.md`.
   The maintainer does the publishing.
5. Older deferred items: the repair overstatement line; unmatched sales with no cost
   basis on record; pairing buy and sell for round-trip margin;
   scheduling the digest; refactoring the three older Production tabs
   onto `_production_context_defaults()`; moving the newest tests onto
   `test_support.new_scratch_db()`.
6. Housekeeping: rename the GitHub clone folder, remove the old publish
   folder, recreate the virtualenv, add a LICENSE, decide on read-only
   tester access, and the `.github` files are not in the repo.
   `publish.py` also over-reports changed files -- line-ending churn.

## Things deliberately NOT done

Recorded so they are not re-proposed.

- **Fuzzwork's own ISK/LP figures.** They assume a different hub basis
  and a fixed ME. The app knows the real hub, ME and fee rates;
  importing theirs would put two answers to one question on screen.
- **Historical correction of blueprint copies already consumed.** Not
  worth the work for a handful of items; the fix is forward-only.
