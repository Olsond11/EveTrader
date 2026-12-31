# How it works

Read this before answering a question about the app or changing it. It is
the short version: what each page's figures rest on, the traps, and what
the maintainer has already decided. `SESSION_HANDOVER.md` is the history and the
details. When this page and the code disagree, the code is right: fix this
page in the same change.

No account data in here. It gets published.

## The traps

Each of these has produced a wrong answer more than once.

1. **A corp blueprint's `location_id` is its OFFICE, not a station.** So is
   the location of anything else in a corp hangar. Call
   `report.station_of(location_id)` before comparing, naming or pricing by
   it. "Structure #... (no access)" on a corp item means somebody forgot,
   not that the place is secret.
2. **Nothing missing is ever zero or free.** No price, no volume, no
   history: say so. What a hub can't supply is counted at the dearest order
   and the row is tagged "short".
3. **A figure has one implementation.** Before writing arithmetic, find the
   function that does it already (they are listed below).
4. **Fees depend on the station.** Pass the station to
   `get_effective_fee_components` or `get_sell_fee_rate`. With none it is
   only what the skills say.
5. **"His stock" means the selected character's and, with the toggle on, his
   corp's.** `character_id=None` pools every character. Something in a
   ship, in asset safety or at another station can't be used in a job, nor
   can a character's own stock inside a container.
6. **ESI resets an order's `issued` when it is repriced.** It is not the age
   of the order. It is to the second the time of the broker fee, which is
   how fees are tied to items.
7. **ESI's wallet goes back 30 days**, and its copy of his orders is up to
   20 minutes old. Nothing the app does makes that faster. Both are only the
   PRIMARY character's: what another one has on the market is not known.
8. **Look at his data before explaining his numbers.** Compare with what EVE
   really charged: the wallet has every fee and the job tables every job's
   cost.
9. **A stored answer may have been written by an older version** and lack
   what this one put in it. Give it a default where it is read back.

## Where a price comes from

- **Market prices** are orders at the hub's own trade station, never
  region-wide (`_sell_orders_at_hub_station`). The hubs are in
  `market_universe.TRADE_HUB_IDS`, one place for all of them.
- **A material** (`industry_calculator.price_materials`), in this order:
  what he holds at what he PAID; what he holds with no purchase on record
  (loot, mined) at the going price; the rest bought off the sell orders,
  cheapest first. When nobody is selling any, at what people have lately paid
  (`usual_unit_cost` on the line), and every page marks it.
- **What something he makes sells for** (`pricing.sale_price`): the lowest
  sell order at the hub, unless that asks over 10% more than people have been
  paying. Then it is the middle one of the daily highs of the last five days
  it traded (`market_history.usual_price`), and the row says "overpriced".
  That figure is within 10% of what he really got four times in five.
  Buying is always at what they ask.
- **Sales figures** (`market_history`) are looked up again for everything he
  could build once they are two days old, 40 at a time after a data refresh
  (`standing_orders.top_up_buildable_history`). What is left of the 40 goes to
  what he has now, at every hub he sells at. A page never asks for them.
- **What a finished batch cost him** (`manufactured_lots.py`) is worked out
  once, when the job is delivered, and stays: the Overview's profit rests on
  it. A material without a price makes it wait for the next refresh. A part
  he made himself (the T1 item in a T2 one, a R.A.M.) counts at what it cost
  him, out of the ledger, the oldest first (`parts_he_made`). Both since
  2026-12-25. Before, the first counted as free and the second at the market
  price; `corrected_cost` puts the old batches right.
- **What a build costs**: materials, the install cost, the invention of the
  copy if it was invented, what a bought copy cost if he typed it in. The T1
  item in it is built when that is cheaper: see under the table of pages.
- **Install cost** (`estimate_install_cost`): EVE's own value of the
  materials x (the cost index of the system the blueprint is IN + facility
  tax + SCC). The system he sells in is only a fallback.
- **Copying and inventing** cost 2% of a job's worth of materials times the
  same three rates, each with the system's own index for it.
- **How long a job takes** (`industry_calculator/job_time.py`): EVE's time for
  a run x runs x the blueprint's TE x the skills of who runs it. Exact for an
  NPC station, checked on a thousand of his own jobs; a player structure can
  only be quicker. A blueprint EVE's time isn't here for has no time, which
  is not a quick one.
- **Fees**: sales tax from Accounting. Broker fee, in this order: typed in
  Settings, what EVE last charged at that station, the rate in a player
  structure's name, his skills (`get_broker_fee_rate_for`). In a structure
  the owner's rate and the SCC's 0.5% are two wallet entries.
- **Repricing** (`standing_orders.reprice_drag`): how often his own orders had
  been moved by the time they were up that long, times EVE's relist fee. In the
  profit on every page that prices something to build (`repricing_each`, for a
  week of stock), on My Orders and on Station Trading.
- **"Price is high"** (`market_history.normal_price_if_high`): today's price is
  30% or more above the middle of the last three months. A warning, with what
  the normal price would make of it. Nothing is counted differently. What nobody
  has looked up for 45 days has no normal price (`out_of_date`).
- **How long something takes to sell** (`market_share.days_to_sell`): the
  region's daily volume x the share of it his own orders get, and a few hours
  for the first buyer. The share is the middle one of his orders of the last
  three months in that region, moved a little by the item's own orders. Where
  he has had fewer than ten, careful ones (0.4 of what is usual for him) make
  up the number, and the page says it is a careful guess. Right in the middle,
  and rough: only half of them take between a third of it and twice it. It is
  from when the order is UP: a batch
  takes longer, because it waits to be listed and behind what he had already.
- **A day of waiting** costs about 1% of the price: that is how fast his own
  orders have come down while they were up (`where_to_sell.WAITING_COSTS`).
- **"Sells / not checked / no recorded sales"** (`standing_orders.sellability`)
  is about recorded sales in the region in 30 days, not about the order book.
  "Hardly sells" is only for a blueprint he doesn't have: sold on fewer than 15
  days of the last 90, so nobody can say what it usually brings.

## Page by page

| Page | What it answers | Main functions |
|---|---|---|
| Overview | What he earned. Sales matched to purchases first in, first out, less fees. Fees on stock with no purchase on record are kept out of "Net after fees". | `matching.run_matching`, `report.get_profit_by_item`, `get_profit_timeseries` |
| Overview, Loot and finds | What he sold and never bought or built, after its own fees. Beside the net and never in it: what it cost him isn't known. | `report.get_found_sales` |
| Overview, Holdings | What he has left at what it cost, and the price that breaks even. Used-up stock leaves by itself. | `report.get_holdings_with_cost_basis`, `used_up_stock.py` |
| My Orders | Undercut or not, by the best price at the order's OWN station, and what repricing costs. | `undercut_check.get_order_statuses`, `standing_orders.order_economics` |
| Station Trading | Buy and sell at one station. Loads that station's hub, and for Quick haul what is within the jumps. | `station_trading.py`, `standing_orders.find_standing_candidates` |
| Arbitrage | What to buy at one hub and sell at the ones picked: one way, unless "and back" is ticked. Only those hubs are loaded, scanned and asked about, and only orders at their own trade stations count. How much sells in a day is the region's: that is all EVE tells. | `arbitrage_calculator.scan_hub_against_all` |
| Trends | One item's price, big movers, best weekdays. | `market_volatility.py`, `trade_timing.py` |
| My Orders, Not listed | What he built or usually sells, loose in a hangar, no order up. "Keep" is the Overview's "Not for sale". | `unlisted.find` |
| My Orders, Where to sell | What he has listed (a line for each station) and what he built that is loose in a hangar, less what the Build Plan will use, at each hub he sells at: what one leaves him after that station's fees, and how long all of them take. Held against where it is now; the default hub for a hangar. Another hub is better when it leaves a tenth and a million more with the wait counted. A hub whose sales nobody has looked up is never picked. | `where_to_sell.compare` |
| Where to sell, Haul list | One trip to one hub: what to pick up at which station, as much as the ship holds, the most ISK for each m3 first. What is a tenth better there but wouldn't be worth a trip comes along "by the way". To his default hub it is what sits in hangars elsewhere. Stations he unticks stay unticked. | `where_to_sell.load` |
| Jobs | Every character's slots, one login at a time: what to collect, what the Build Plan has for the free slots and who starts it, what is running. A job is finished when its end has passed. Here alone, the slot of a finished job counts as free. | `my_jobs.by_character`, `build_plan.hand_out` |
| Jobs, How they turned out | What each batch was expected to earn, per unit sold, against what the ledger says it did. Expected is written down when the job is first seen (`batch_forecasts`); for one from before, worked out from the daily prices of the days before it and the fees of that month, and starred. | `turned_out.note_batches`, `turned_out.by_item` |
| Production, What to start | Everything worth making, a week of stock of each. What the free manufacturing slots of ALL his characters are for is ticked, picked by what each JOB HE STARTS earns in that week (ten hours of it is one job); the rest is under it. Each item is made for the hub it earns the most at (Sell at), of the ones ticked on Where to sell; materials stay at the picked hub's prices. The Build Plan's jobs have their slots first. | `what_to_start.choose`, `at_best_hub` |
| Production, What to start, Invent | The same for the science slots: which T2 blueprints, how many attempts, and whether the T1 one is copied first. Attempts and copying are the Build Plan's own steps. | `what_to_invent.choose`, `build_plan.expand_steps` |
| Production, What to start, Parts | What his own builds use that he could make himself: components, R.A.M.s, T1 items. For as many weeks as he picks, at the rate his jobs of the last 90 days used them, less what he has that the Build Plan doesn't need, when building saves 10% on buying (a price far above normal counts for two thirds of the rise). Names the one skill a character is short of. | `parts_to_make.choose` |
| Production, What to start, Parts, Blueprints to buy | For the parts he uses and has no blueprint for: what one at ME 10 would save him a month, at the normal prices of three months and at this week's, for the part and its materials alike. "Worth it" saves 10% at both and is paid back in 90 days. The price is the cheapest original in the hubs' regions; EVE's own stations sell most. | `parts_to_make.blueprints_to_buy` |
| Production, Opportunities | Every blueprint he has, at ONE run, ranked by what sells first. | `scan_manufacturing_opportunities`, `cost_build_from_type` |
| Production, Opportunities and Manufacture, "All blueprints" or "Not mine" | The ones nobody of his has an original of, when they usually make money and an original is for sale in a hub's region. BY THREE MONTHS OF PRICES and not today's, for the item and for all it is made of: the middle one of them, or of the last month when that leaves him less (`_usual_rows`: the same scan as for his own, at those prices). How many sell in a day is over the three months too, a bulk day for no more than four ordinary ones. What hardly trades goes by today's. The tag "loses today" and the tip on the margin have today's; Manufacture works the job out at today's, with "Usual margin" beside it. As researched to ME 10, materials at what they sell for whatever he holds. A Tech 2 item is invented: its price is the Tech 1 original's, and what he can invent already is left to Potential inventions. "Paid back in" is the price and the research over what it earns in a day: what sells and is usually his, or one job at a time if that is less. ISK/day is held to one job too, for an original. Manufacture has every blueprint there is, at any ME. "No Tech 2" and "Only Tech 2" beside it go for his own rows too, and the page says how many they hide. Tech 2 means invented from a blueprint: Tech 3 and the components aren't. | `blueprints_to_get.py`, `of_that_tech` |
| Production, Potential inventions | Every original he could invent from: one success, ALL its runs built. What he ticks goes on a shopping list, which says which decryptor is for which job, or on the Build Plan with it, for as much as that many attempts can be expected to give. | `scan_potential_inventions`, `cost_build_from_type` |
| Production, Buildable now | What he can start with no shopping. | `get_buildable_now` |
| Production, My blueprints | Every blueprint of ALL his characters and the corporation: ME, TE, where, what it is in and what comes out of that, runs left on copies. "To do, not in a job" has what he could research now, the one his building jobs of the last 90 days spent the most time on first. Named at the bottom: those too new for the app's list of what blueprints make, which no other page has. No prices. | `my_blueprints.listing` |
| Production, Manufacture / ME / TE / Invention | One job, worked out in full. | `get_build_vs_buy`, `get_research_job`, `get_invention_job` |
| Build Plan, Running low | Of his top earners that he builds and hasn't planned: what would run out before a batch is ready, and what he has none of for sale (sold in the last 90 days, not in the last 30), if it would pay now. How many he sells a day counts ONLY THE DAYS HE HAD IT UP FOR SALE (`restock.days_for_sale`), out of the last 30, or 90 when it sold fewer than three times; so do the days left on every plan line. No more than his copies have runs for, and nothing he has no blueprint for any more. Each for the hub it earns the most at, picked as What to start does it, with the price at the hub he prices at (`home_price`) beside it; how many is what HE sells in his days of stock, or fewer if fewer go there. | `build_plan.restock_scope`, `_at_their_best_hub`, `restock.how_fast` |
| Build Plan, how long it takes | From starting the first job to collecting the last, at each job's own time for who would run it. Copying, inventing and the item go one after the other; a Tech 1 part he builds goes beside the first two, and the last job waits for both. Running low counts it the same way for a batch that would last his days of stock. | `restock.lead_time_days`, `build_plan._new_batch` |
| Shopping list | What to buy for the ticked builds. "Build parts that save 10%" swaps a part for its ingredients when he has the blueprint at that station. | `get_shopping_list`, `substitution.py` |
| Production, Material buying | Which materials a buy order would save most on. | `material_buying.py` |
| Production, LP store | Which offer is worth the points. | `lp_store.evaluate_offers` |
| Build Plan | What he means to build and how far it is. Its profit is at TODAY'S prices for everything, stock ignored: "is this still worth building". Install costs are those of the line's station, or of where he last built it. | `build_plan.get_plan`, `build_economics.py`, `restock.py` |
| Contracts | What he bought and sold by contract. | `contracts.py` |

Prices for a whole hub are kept 5 minutes; the Production lists accept them
up to an hour old and say how old. Opening a page never fetches the market.
Loading them on any page prices the Build Plan and Running low again too
(`build_plan.work_out_prices`), and those answers are kept in the database.
Past a day old they are shown with their age and decide nothing.

**The T1 item inside a T2 one** is built, not bought, on every page that
prices a build, when he has its blueprint at that station (not in a job)
and it saves 10%, or none is for sale: `substitution.price_with_parts_built`.
Those rows say "T1 built". (Potential inventions counts the original it
would copy from, in a job or not.) **So is any other part of it, a component
mostly**, while "Build parts" is on: "parts built". Every such row has
`built_parts`, the T1 item first.

**What to start costs the whole batch**, not one run times so many
(`opportunities.cost_of_runs`): what he has in the hangar covers the first few,
and the cheap orders are soon gone. It suggests no more runs than there are
materials for. The other lists are about one run.

**A material nobody is selling** counts at what people last paid for it, bought
or already in the hangar, and one he holds otherwise at what it costs him to
make. With neither, the build has no price and is left out (`pricing.unpriced`).
It is never free. The line keeps `market_unavailable`: it is no hub to buy it
at, no reason to build a part out of it, and What to start doesn't start what
needs it (`opportunities.build_together`). What was not looked up, or a hub that
isn't loaded, is not "nobody is selling".

**On the Build Plan that T1 item is a job of its own**, before the T2 one
(`build_plan._attach_materials`): runs, who, how long, what to buy. So is any
other part he could build for 10% less, while "Build parts" is on. What is in a
job already comes off first, less what a plan line for that part is waiting
for. The T2 job counts as startable (Jobs, What to start's kept slots) for as
many runs as there are parts for. With prices over an hour old the T1 item goes
by what the line's profit was last worked out with. A new line is built where he
last built that, or else anything (`usual_location`). What the plan has a claim
on (`committed_materials`) is read off the same steps.

**An unusually high price** (30% over normal, `market_history.
normal_price_if_high`) counts for two thirds of what it is over normal on What
to start (`what_to_start.as_expected`), because that is what was left of such a
rise 5 to 14 days later. The other pages show today's price and say it is high.

**A decryptor** is counted in on What to start (Invent) and Potential
inventions when a unit sold earns at least a tenth more with it:
`decryptors.best_guess` picks, the scan prices it in full. The row then has
its chance, runs and ME. It goes to the shopping list and onto the Build Plan
line (`build_plan_items.decryptor`), whose attempts, materials and profit are
with it. Off under Production's Options. A line he adds himself, from Running
low, the Add box or a shopping list, gets the best one too
(`build_plan.pick_decryptors`, `build_economics.best_decryptor`: the same rules,
at prices of the last hour). Until there are any it says so
(`decryptor_to_pick`), and loading prices picks it. What he chose, none
included, stays.

**The hub an item is made for** (`what_to_start.at_best_hub`, both sides of
What to start, off under Options): the one a week of it earns the most at, by
that hub's price, fees and sales. Another than the picked one only when that is
a tenth and a million more than here, when the batch itself would sell for that
much more there (what Where to sell asks: `worth_the_trip`), and when both hold
at that hub's NORMAL price. Never one whose sales nobody has looked up. What he
has listed elsewhere doesn't count as stock here, as far as that hub will need
it. It goes onto the Build Plan line (`build_plan_items.sell_hub`, "Sell at",
empty is the page's hub), whose profit is then at that hub, and into what How
they turned out expects. Everything that goes by where a row is sold comes from
one place, `opportunities.selling`. Opportunities and Potential inventions stay
at the one hub at the top. What nobody sells at the picked hub has no price
there: What to start and Running low then look only at the others ("none_here"),
and What to start names what isn't worth taking to any of them.

**Who runs a job**: whoever can, has a slot, and is best at it. But building a
T1 item or a component goes to somebody who can't do T2 first, quick or not,
and copying one does among equals. Sharing out slots
(`build_plan.hand_out`) starts with the jobs that fewest characters can run.

**A R.A.M.** comes 100 to a run and an item uses one, so on the same terms it
stays on the materials list at a hundredth of a run, at today's prices, its
blueprint in a job or not. The line says "as built". The same goes for
anything a run makes several of.

**A Build Plan line can be for his own builds** (`own_use`, "Sell at: own
use"): what Parts puts there. It is weighed against buying the thing, with no
fees, what it makes is there for the plan's other lines, and My Orders doesn't
ask why it isn't listed (`made_for_own_use`).

**Backups** (`backups.py`): once a day after a data refresh, the database
without what EVE gives again, zipped, into Documents\EVE Trader backups. The
newest 14, then one a month. Settings has the folder, "Make one now" and "Put
it back". Never the logins. The tests have a folder of their own for it, and
that line in `test_support.py` must stay.

## What the maintainer has decided

Don't ask again, and don't undo.

- **Trading is one character's; building is everybody's.** Every page
  follows the character picked in the menu. (2026-08-29, 09-03)
- **Materials mostly come from the corp hangar**, with a toggle. (10-02)
- **Margins are after fees**, everywhere. "I will need to pay the fees
  regardless." (09-27)
- **Stock counts at what he paid**, and loot at the market rate. (08-21, 08-30)
- **He judges a T1 build by the Manufacture tab's own build cost** against
  the market price, and wants a T2 item to count building its T1 on every
  page. A R.A.M. counts as built too. (12-24)
- **Opportunities: what sells comes first**, then the measure he picks.
  Slow items stay visible, lower down. (12-11)
- **One row per blueprint**, never blended across ME levels. (09-02)
- **A blueprint in a job isn't available.** (10-25)
- **How many he sells a day goes by the days it was listed**: "days to sell
  should only count days it was actually listed to sell". (12-28)
- **Running low** covers only his top earners that he builds himself, with a
  week of cover: two was too long, prices move too much. (10-25, 11-03)
- **The Build Plan flags a loss, he decides.** (10-26)
- **He hauls his own goods**: no courier fee in anything. (12-01)
- **He reprices by hand, and often.** What that costs is always counted. (10-30)
- **1 LP is 1,000 ISK.** Event stores that take items are ranked by the item,
  each item separately. (11-26, 12-17)
- **Names, never type_id numbers.** (12-17)
- **Every setting has a box in Settings.** Nobody edits a file. (09-03)
- **Explanations sit behind the (i)**, not on the page. (10-07)
- **A structure's own word about its fee is believed**, he can type another. (12-23)
- **No reactions**: he can't do them.
- **Simple jobs are for the lower-skilled characters**, components included:
  "I have slots on lower skilled characters that could always be producing
  those". (12-27)
- **No list of the loot in his hangars.** Offered with figures, and he isn't
  interested. (12-29)
- **No phone version.** He was only curious. (12-25)
- **No console window, and no arbitrage alerts**: both were taken out. Alerts
  for undercut orders are still there. (12-12, 12-22)
- **It is a window of its own**, menu on the left, every page fits the
  window, the row he acted on stays marked until the next one. (12-17, 12-22)

- **What to start is for steady sellers**, and he wants to see all of what is
  worth making. "The ones it does pull are mostly ones that are one off high
  markups." (12-25)

## Doing the work

- Test everything, break each change once to see a test fail, run the whole
  suite, then look at the page with real data: with prices loaded, and
  without, as after a restart.
- Every test has its own throwaway data folder, and none touches the network.
- The suite also has to pass on the maintainer's PC: Windows, Python 3.14, pywebview
  installed. publish.py runs it there and stops if it doesn't. There a folder
  with an open file in it can't be deleted, `sys.platform` really is "win32",
  `ctypes.windll` is real, and two files written in the same hundredth of a
  second have the same time.
- Version: `app_identity.APP_VERSION` and `MyAppVersion` in `installer.iss`.
- Installed copies look for a newer release once every 24 hours while they are
  open (up to 0.6.3 only when they start), or from Settings > The app > Check now (0.6.3 on). Only a higher
  number counts, and only a full release in a public project.
- the maintainer runs PyInstaller, publishing and pushing himself.
