# Catalogue plan — where the shared product catalogue is going

This is the working plan for the catalogue: what is finished, what is in progress, what is
next, and what a person has to see to believe each step was done. It exists because the plan
had otherwise only lived in chat, and chat gets dropped.

Read `audit_catalog_duplicates --coverage` before arguing about any number in here. It is the
measurement this plan was built from, it is read-only, and it is the only command that says how
full each vertical is.

## The problem in one paragraph

Merchants stock goods by tapping a row from a shared catalogue instead of typing a product by
hand, which keeps prices, codes and stock counts comparable across shops and lets a supplier see
who carries what. The catalogue only works if it is filled and if one product means one row.
Today a few verticals are full and most are empty, and both the duplicates that already got in
and the ones a second writer can still create have to be stopped in the table rather than by
good intentions.

## What is finished

**Rows, verticals and shelf words (WP0–WP4).** Merchants can tap a catalogue row into their shop
in bulk; every row belongs to a vertical with English and Swahili labels; a shelf word is a real
row (`CatalogCategory`) with both names required before it can be listed, and a catalogue row is
linked to its word so renaming the word moves the shelf instead of forking it. A curator's row
list filters by shelf word and counts each word's rows.

**One product per row (part of WP5).** A row's identity — brand plus name, folded — is a column
(`identity_key`), and the table refuses two live rows with the same identity while a rejected
twin sits outside the rule so a curator can keep a refusal without a write failing. Every product
code a row states, the family's own and each size's and colour's, is claimed in a code index, so
scanning a box opens one product and a second row is refused with the name of the row that owns
the code.

**Sizes and colours on the row (part of WP5).** A row can carry size and colour options, each
with its own code. One tap means one size, so a shop that sells a bucket in 20L and 30L holds two
shelves instead of one shelf whose price was overwritten twice. A size nobody filed still reaches
the shelf at once and the lead hears about it exactly once, as an ask against the row it belongs
to, and an ask does not spend a typist's daily writes.

**A shelf's variant as a key (WP5, committed as `ccd6e75`).** `Product.size_key` and
`Product.colour_key` hold the folded form of the merchant's own spelling, written by the row's
`save()` and backfilled by a migration. A tap matches on the columns, so "20L", "20 Litres" and
"lita 20" restock one shelf instead of starting twins, and a bulk tap stops walking every shelf of
a family per line.

## Finished — the rest of WP5

One shop, one live line per catalogue row and variant, held by the table
(`uniq_shelf_line_per_shop_row_and_variant`). The tap aimed at the right line already; aiming is
not promising, and two reps tapping the same bucket a second apart used to both find nothing and
both write. The rule covers shelves with no size and no colour too — every chip-less electronics
row is that shape, and a family carried twice is the same mistake with nothing named. Retired
lines and a shop's hand-typed rows (no catalogue row behind them) stay outside it, because
re-tapping after a soft delete is meant to start a fresh shelf and a merchant's own product has
nothing to be a twin of.

Before the rule, the migration counts any shop already holding one bucket twice and stops, naming
the shop, the row and the variant. A constraint added over rows that collide fails inside
`migrate` with the containers half started and the database's own message — four column names and
no product — so a deploy that has to be held is held with an instruction in it.

Both doors that can hit the rule say it in words. The tap and the shop's product form each answer
with the line they already hold — `"Ndoo 20L" is already one line on this shelf. Restock that line
instead of adding a second one, or retire it first` — rather than a 500.

What proves it: 592 tests pass; the migration applies and reverses on a copy of the dev database,
with the index present after and absent before; a raw insert of a live twin is refused by the
table and a retired twin is allowed; the gate stops and names the bucket on a table built with the
index off; and the audit's shelf section counts splits on the words a merchant reads, not the keys
the rule trusts, so it keeps telling the truth once the rule makes the obvious split impossible.

## Hazards on the shelf rule (WP5)

- **The deploy order matters.** Run `audit_catalog_duplicates --coverage` on production first. If
  it reports splits, they have to be merged or retired before `migrate`, or the deploy stops.
  Stopping is the designed behaviour; the message lists the pairs and the command that lists them.
- **A stale key hides a split.** The rule reads `size_key`/`colour_key`. Anything that wrote
  around `save()` — an `update()`, a restore, a raw write — can leave a key behind its words, and
  then the tap restocks by luck and the rule protects a spelling nobody can see. The audit prints
  that count; the keys backfill (`0034`) mends it.
- **The rule is only as good as the fold.** `variant_key_part` is the single folding used by the
  keys, the tap, and the audit's shelf section. A second folding anywhere would let one tool see a
  twin another tool does not.

## In progress — WP7, the desk's scoreboard

The desk today opens on one vertical's row list. What a lead actually needs on Monday is the tree:
which verticals are behind, which filed words no row has taken, and which shops are asking for a size
nobody filed. That is a number problem before it is a screen, and the number problem has two halves.

**Done — one builder for the numbers (step 2).** `apps/products.selectors.catalog_coverage()` counts
each vertical's rows, live rows, pending filings, tapped rows, shops carrying them, coded rows, rows
carrying sizes, words filed, words still without a row, and open asks — four queries total, whatever
the size of the catalogue. `audit_catalog_duplicates --coverage` prints from it, and the desk will be
served from it, so a lead arguing from the report and a curator reading the panel are arguing about the
same figures. The command keeps what genuinely needs Python: the duplicate scan, the shelf-word drift,
the code index's ownership.

The numbers moved, and the move is the point:

- Rows group by the vertical a merchant reaches them from — the row's link, else its lane text — which
  is the rule `catalog_policy.row_section_key` already uses for who may file what. The old table
  grouped by the link alone, so it could print `Nyumba` as empty while its lane held a row.
- `wordsUnused` now reads the WP4 link instead of a row's spelling of the word's text. A row that only
  *names* a word keeps its own spelling through a rename, which is the fork WP4 closed; the command
  still prints those text-only rows on their own line, so both readings are visible.

One hazard in the builder cannot be closed by a test, because the test database is not the database
that will run it: SQLite and Postgres can answer "is this JSON column empty" and "how long is this
barcode after trimming" differently. So the report asks both questions twice — once through the
builder, once by walking the rows the old way — and prints the comparison. On the dev file it reads
`SQL and Python agree on codes and sizes here: 1 coded row, 54 carrying options`. The same line on
production, run by hand before the desk is trusted, is what says the numbers hold there too; if the
two ever disagree the line turns red and names the figures, because a desk served a count its own
database contradicts is worse than no desk.

On the dev database, after this change: `Elektroniki na Teknolojia` 223 rows (222 linked plus one
unlinked 2026-12-16 row whose lane text says electronics — a row the electronics picker really does
show), `Gari na Usafiri` 51, `Chakula na Vyakula` 4, `Nyumba` 1 (retired, 0 live), the other seven
zero; 279 of 279 rows land in a filed vertical.

What proves it: 607 tests pass, 15 of them new; six mutation checks each break exactly one test — a
`tapped` count without `distinct` (two shops reading as two taps of one row), `sized` asking only
whether the column is null (every row filed before variants stored `[]`, so the whole catalogue reads
as sized), `sized` losing its colour half (a bucket in three colours reading as unsized), `coded`
ignoring spaces (a barcode of `'   '` counted as a code), grouping by the link alone (the lane-text row
vanishing from its vertical), and the word count ignoring the link (every filed word reading as empty).
The report's printed line is asserted equal to the dict the desk will be given, and the query count is
pinned at four so a thirteenth vertical cannot turn a panel open into a scan per lane.

**Done — the panel is served those numbers (step 3).** `GET /api/v1/catalog/sections/` now answers
each vertical with `rows`, `tapped`, `shops`, `coded`, `sized`, `wordsFiled`, `wordsUnused` and
`asksOpen` beside the `live`/`pending`/`canWrite` it already carried, from the same builder the report
prints. Its per-lane pending query is gone: twelve lanes used to cost 14 round trips, and fifteen cost
27 — the screen got slower as the taxonomy grew. It is now 8 queries whatever the number of lanes, and
7 ms warm on the dev file (176 ms on a cold process, which is the app starting rather than the count).
Those are the figures WP8 is gated on: if a panel is not slow, no index goes in.

The response also carries `unfiled` — the rows no filed vertical can hold, with the lane texts they sit
on — because a per-vertical table drops them and a curator never learns they exist. Dev holds none, so
the panel shows nothing for it today; the count exists so the day one appears, it appears on the screen
rather than only in a report nobody runs. What is still missing is the drill-down: the picker can list
a stray lane by its text (`?niches=marine`) but not a row whose lane is blank, so the panel can count
those and not yet open them. That belongs with step 5, when the screen knows what it needs.

What proves it: 611 tests pass, 4 of them on this endpoint — the served figures compared field for
field against `catalog_coverage()` for every vertical, the query count held flat while three more lanes
are filed, and the remainder named for both a stray lane text and a row with no lane at all. Three
mutation checks, each breaking only what it should: putting a query back per lane fails the flat-count
test alone; dropping the remainder fails the two unfiled tests; overriding one served figure with a
number the builder did not count fails the field-for-field test alone.

**Done — a shop's ask has a state (step 4).** `CatalogEdit` carries `status`, `resolved_by`,
`resolved_at` and `resolution_note`, and migration `0036` marks every request already in the ledger
`open` — the column that says so did not exist when they were filed, and reading a blank as closed
would retire a question no lead ever answered. A curator's edit row stays blank, so the queue holds
questions and not typing.

Two doors sit on it. `GET /api/v1/catalog/asks/` answers one line per size to file — the row, the kind,
the value, how many shops want it and which ones, the ask ids behind it, and the state — with
`?status=open|answered|refused|all` and `?row=`. `POST /api/v1/catalog/asks/resolve/` takes
`{askIds, decision, note}` and closes the line. Three refusals in it are the whole point: an *answered*
line whose size the catalogue still does not offer is refused ("File the size on the row first, then
close the ask"), because marking a question answered tells every shop that asked a thing that is not
true and they find out at the till; a *refused* line without a reason is refused, because "no" with no
explanation sends the rep stocking the same size forever; and a lead who does not lead that vertical
gets 403 — the same rule that lets a lead retire a bad row but not retype a teammate's, since the
answer is what every asking shop is then told.

The ask keeps its own words. Answering writes a state beside the request rather than over it, so the
row that asked "lita 60" still reads "lita 60" after the size is filed as 60L — that snapshot is the
only record of what merchants wanted and how they spelled it, which is what the next filing decision
is made from. Asking is also deduped on the fold now: the same shop restocking the same bucket spells
it three ways and files one ask, and once a lead has decided, the shop's next tap files nothing new —
it returns the decision instead.

Which is where the refusal travels: the tap reply's `summary.requested[]` entries carry `state`, and a
decided one carries the lead's note, the who and the when. The rep restocking a size the platform said
no to is the only person left who can be told, and a tap that stays silent reads as "nobody has got to
it yet". A second shop asking the same thing gets its own line rather than inheriting the first shop's
"no", which is why the state is part of the grouping key and not just a filter.

`asksOpen` changed meaning, deliberately: it counts lines to file (row + kind + folded value), not
shouts, so the number printed on a lane is the length of the queue behind it. Two shops wanting the
same unfiled 20L read as one.

What proves it: 627 tests pass, 16 of them new — the merged spellings, two sizes being two lines, the
panel and the queue counted from the same partition, the answered line leaving the open list while the
`refused` list grows, the shop's spelling surviving its own answer, the refusal arriving at the next
tap, the two unfilled guards, the other-vertical lead, the state showing in the ledger feed. Eight
mutation checks break exactly one test each: dropping the queue's state from its grouping key, the
tap's dedupe, the writer's `answered means the row offers it` guard, the refusal's reason, the
vertical rule, the resolved ask coming back, and the ledger's two decision fields. Two break more, and
both breakages are the claim: removing the fold from the queue's key fails three tests, all of which
assert one size is one line; removing the ask's state from the writer fails fourteen, because every
door in this step reads through it — which is exactly why it belongs to the writer and not to callers.
The migration applies and reverses on a copy of the dev database: dev's one `requested` row arrives
`open`, its 108 curator rows stay blank, reversing drops all four columns, and re-applying works. Both
`0035` and `0036` are applied to the dev file now, which is where step 5 was clicked; production still
takes them in one deploy.

One thing the hand test proved by accident: a blank `status` is not an open ask. Closing one requires
`status == 'open'`, so a row that predates the column and was never backfilled reads as open on the desk
and cannot be answered — the refusal says "somebody answered them first", which is the wrong sentence for
it. `0036`'s backfill is what keeps that state unreachable in practice, and the dev row landed in it only
because it was reset by hand.

**Done — the desk answers a shop's ask (step 5).** `CatalogAskDesk` sits above the row table on the
curator desk and is the first place a shop's question can be *answered* rather than only read. It is a
lead's door: a typist's call to it answers 403, so the panel renders nothing for them at all, and it
renders nothing when the ledger is empty in every state. It reads `?status=all` once and splits the
list by hand, because a desk that fetched per pill hid the answers a lead had already given the moment
the open queue emptied — which is exactly when they want to check what they said. The three pills carry
their own counts, so the history is visible before it is tapped.

One line is one thing to file, not one shout: the row, the kind, the folded value and the state it was
served in. The shop's own spelling survives onto the card — "Camon 40" stays "Camon 40" after the size
is filed — because that spelling is the evidence the next filing is made from. The actions sit at the
end of the same line, not under it: open the product, refuse, mark answered. Refusing opens a box whose
send button stays dead until a reason is typed, and the reason is what the asking shops are shown.

The two guards that fire are the server's, and the desk prints them without paraphrase: marking a line
answered while the catalogue still has no such size, and a refusal with no reason. Each lands on the
line it is about rather than in a toast the lead has already scrolled past. "Open the product" hands the
row to the existing editor, where sizes are already filed, so the desk does not grow a second variant
editor that could disagree with the first.

`CatalogCoveragePanel` is the same page's scoreboard: the step-2 figures the endpoint served in step 3
and the frontend had been dropping — rows, stocked, shops, codes, sizes, words filed with the unused
ones in brackets, asks waiting — one row per vertical, collapsed until opened, and standing on a
vertical's name switches the desk to it. `unfiled` is counted and its lane texts named, but it is not
clickable: the picker can list a stray lane (`?niches=`) and cannot list a row with no lane, so the
panel says what it knows and does not pretend to drill.

The picker's half got honest at the same time. `summary.requested[]` carries `state`, `note`,
`resolvedBy` and `resolvedAt`, and the tap reply now separates a question still waiting from one already
decided — before this a rep who stocked a size the platform had refused was told "a lead was told" every
single week, forever.

What proves it: 188 frontend tests pass across 17 files, 27 of them new — 12 on the desk (a typist never
fetches, an empty ledger renders nothing, the shop's spelling and its count, one shop not "1 shops", the
row drill, a refusal needing its reason, a server refusal keeping its line and its sentence, a decided
line moving under its own pill, a skipped line forcing a re-read, 403 removing the panel, 500 saying so),
7 on the scoreboard (folded until asked, figures in the columns they belong to, one tap switching
verticals, the waiting count in the header, the rows no vertical holds, and one vertical not "1 verticals")
and 8 on the bridge (the served coverage figures, blank keys dropped, the filter names, the shop's own
value and ask ids surviving the parse, and the resolve body). `tsc` and eslint are clean on the touched files.

Then it was clicked. On the dev file, with `0035`/`0036` applied and a scratch lead granted two verticals:
the queue printed the one ask a shop had filed weeks earlier; marking it answered before the size existed
returned the server's own sentence on the line and left the line waiting; the refuse box opened with send
dead until a reason was typed; a refusal moved the line to its pill with the lead's words and email under
it and dropped the scoreboard's waiting count in the same breath; opening the product landed on the row's
own sizes field; filing `Camon 40` there and marking the line answered then closed it for real. Both
languages and 390 px were walked, and the browser caught three things the tests could not: `1 shops`, a
Swahili header that read `…kwa kila sehemu  sehemu 12`, and the third action button clipped off a phone.
All three are fixed — singular copy picked by its own key in both languages, the count carried inside the
copy so each language puts it where that language puts it, and the actions wrapping inside the card instead
of past its edge. The dev database was then put back as it was found: the size removed, the ask open
again, the scratch lead and its ledger rows deleted.

**Done — the shop hears the answer without asking again (step 6).** `GET /api/v1/catalog/asks/mine/`
answers one caller: whoever is signed in, about every shop their live membership reaches. There is no
`shop` parameter to forge, so a rep cannot read a rival duka's refusals, and a stranger gets a 401. It
returns the same grouped lines the lead's desk reads — `catalog_asks()` with a `shop_ids` filter rather
than a second grouping, because two ways of folding six spellings of one size into one line is how the
desk and the shelf start telling different stories about the same ask.

The line now carries `spellings` and `shopIds` for that screen. `spellings` is every spelling that folded
onto the line, because the desk serves the first one and the chip on this shelf may carry a later one;
matching on the served value alone would leave the refused size sitting unmarked. Folding again in the
browser was the alternative, and it is the second definition this table exists to avoid. `shopIds` lets
the picker keep only the duka it is stocking.

On the shop's side the answer arrives where the question was asked: the size chip itself. A declined size
carries a struck circle and its sentence the moment the sheet opens, not after another restock tap, and
choosing it prints the lead's own words unchanged. A question still waiting is marked differently, an
answered one is left plain — a filed size is stock, not a debt — and the wording exists in both languages.

What proves it: 631 backend tests pass on SQLite and again on Postgres, with four new ones on the door (a
refusal read back verbatim including the reason; a shop seeing its own lines and not a rival's; one shop
spelling one size twice still being one line carrying both spellings; and an empty list for a shop that
never asked, 401 for a stranger). 200 frontend tests pass across 18 files — 7 on the sheet's marking, 3 on
the bridge, 2 on the picker keeping another duka's news off this shelf — and `tsc -p tsconfig.app.json` is
clean.

Not yet clicked. The browser pass on this one is blocked on a dev sign-in, not on the code: the hand-test
needs a rep and a lead logged in against the dev file, and setting a scratch password there needed approval
that has not been given. Until it is walked, the chip's sentence is known from tests and from the served
JSON, not from a screen.

**Next in WP7.** One known gap. Answering does not file the size: the desk sends the lead to the row where
sizes are filed, which is the right division of labour, but it is still two steps. Field-shape authoring —
WP7's other half — is what collapses them.

## Hazards on the scoreboard (WP7)

- **Proved on the wrong database.** The suite runs on SQLite because it needs no server; production
  runs Postgres. `0035`'s pre-check picked a line to name with `Min('pk')`, and a shelf's pk is a UUID —
  SQLite has `min(uuid)`, Postgres does not. So 627 tests passed, CI's own test job passed, and the deploy
  died at `Applying products.0035`, with the old containers still serving. Running the same suite against
  a real Postgres turned up two of the same class: `carried_variants` read an unordered table, which made
  the database — not the merchant — decide which spelling of one size the picker's chip shows, and a test
  rebuilt the index with `WHERE "is_active" = 1`, a comparison only SQLite understands. Every migration
  step is rehearsed on Postgres before it is called done: `initdb` a scratch cluster in `/tmp`, start
  it on a spare port, point a throwaway settings module at it, then `migrate`, `migrate products 0033`,
  `migrate products` — apply, reverse, re-apply, on the engine that actually ships. A migration that has
  only ever met SQLite is untested code.
- **The rehearsal depended on remembering to run it.** Since 2026-12-22 the CI workflow carries a
  `test-postgres` job beside the SQLite one: a `postgres:16-alpine` service matching production,
  `migrate --noinput` against an empty database the way the deploy's one-off container runs it, then the
  whole suite with `POSTGRES_DB` set. `build-and-push` needs both jobs, so an engine-only break stops the
  image instead of stopping the deploy. That the job bites was proved rather than assumed: a scratch
  migration doing `Min('pk')` on a shelf's UUID applied fine on SQLite — `scratch picked None`, 19 tests
  green — and the same file on Postgres aborted with `function min(uuid) does not exist`, the sentence
  that killed the `0035` release. The file was deleted and the scratch cluster, which listened on
  `127.0.0.1:55432` only, was stopped and removed; the dev database still reads `0036` as its head.
  Reversing a migration remains a hand step — CI guarantees the forward path on the shipping engine, not
  the rollback, because most historical migrations were never written to reverse.
- **Two definitions of a row's vertical.** The report groups one way and the desk's queue another is
  how a panel says a lane is empty while a lead's queue holds three of its rows. Both have to read
  `vertical_key()`; the row belonging to no vertical is the case that has to stay visible rather than
  vanish from a facet list.
- **A pending count fetched per vertical.** Twelve lanes, thirteen queries, and the desk opens slower
  as the catalogue grows. Step 3 collapsed it and pinned the query count, so the hazard now is a later
  field added back into the loop — the count test is what catches it, and it has to stay.
- **An answered ask that rewrites history.** Filling a size onto a row must not edit the shop's ask out
  of existence — the ledger is the only record of why the row says what it says. Step 4 closes this by
  writing a state on the ask instead of a new story: `after` keeps the shop's own spelling, and the
  filing is its own `edited` entry made through the row's door. The hazard left is a future door that
  "helpfully" overwrites the request payload with the answer.
- **A refused ask that dies silently.** The rep who asked needs "no", or they keep tapping a size the
  platform will never file. Closed in step 6 from both ends: the answer still returns on the next tap of
  that chip, and the chip is marked with it before the tap. What remains is reach, not timing — a rep who
  never opens the picker again reads nothing, because there is no channel to their shelf except the picker.
- **An ask filed with no state is invisible.** `log_catalog_edit` derives `open` from the action, so a
  caller cannot file a question that never reaches the queue. The remaining hole is a write that bypasses
  it — an `update()`, a raw insert, a restore of a deleted row — which lands a blank status the desk
  reads as "not an ask". `0036`'s backfill is the repair for rows already in that shape.
- **A dedupe that only recognises asks filed after it was written.** `_report_shop_variant` matches an
  earlier ask on `after__key`, the fold, and that key only exists on rows filed from now on. An ask from
  before `0036` carries the shop's own value but no key, so the same chip tapped again files a second row
  instead of merging. The desk still shows one line — `catalog_asks` groups on the folded value — and
  answering closes both rows, so only the ledger carries the duplicate. Writing the key into old snapshots
  would edit an audit record, which the "answered ask that rewrites history" hazard above refuses.
- **`wordsUnused` counted as "no row mentions this word".** Rows filed under a word before it was
  renamed would keep the old word looking used. The count is on the link, and the text-only rows are
  reported separately so the disagreement is visible.
- **`sized` tested as "the column is filled".** The default is an empty list, not null, on every row
  filed before variants existed.

## Next

**WP6 — fill the ten empty verticals, starting with `Gari na Usafiri` (Vehicles & Transport).**
The catalogue's coverage scan reports rows per vertical, which filed shelf words no row uses, and
how much is never tapped. A blank vertical and a full one both answer "how many rows" with a
number, so the split is the only honest measure. That vertical first: its twelve shelf words are
already filed, and it is what a merchant in a town along the northern corridor asks for. This is
data work with the rules already in place, not new code, which is the point of doing the rules
first.

Done on 2026-12-21, on the dev database: `catalog_sheets/vehicles.csv` carries 51 rows through
`import_catalog`, all accepted, filed by a curator and published by a second account. The coverage
scan's `Gari na Usafiri` line went from no rows to 51 live ones, and its unused words from twelve to
two — the two left empty are `Magari` and `Lori na Mavazi`, vehicle listings rather than shelf stock.
A hand test then ran the merchant's own doors: browse the vertical, tap two rows with a size chip,
tap one chip again and watch it restock one line instead of starting a twin, see the picker mark that
chip added, sell two, and read six left on that single line. Codes stay blank in the sheet until
somebody reads them off boxes, and the same sheet has to be run against production once the rule is
deployed there.

**WP7's other half — field-shape authoring.** A curator able to author the shape of a row (which
sizes and colours it offers, which codes belong to each) rather than only its text. The scoreboard
above is what tells them which row needs it; the asks in step 4 are the input.

**WP8 — indexes and trigram search, only when measured.** No index goes in because it looks
obvious. The scan says which lookups are being done and how often; if a search is slow it gets an
index, and nothing before that.

## Frontend backlog

Carried here so it is not lost with the app's own context:

- The picker has to show which chips are already added per row, from `addedSizes` /
  `addedColours` on the catalogue list, and mark them before a rep taps a second time.
- A refused tap has to read the refusal in the place the tap happened, not as a toast that
  disappears; the API answers 400 with the sentence.
- The product form has to mark the field a refusal was about (`size` or `color`), which the API
  now keys its error by.
- The off-catalogue size ask needs a confirmation that the lead was told, and needs to not claim
  the row was changed — an ask changes nothing. Done in step 5: `summary.requested[]`'s `state`
  (`open`, `answered`, `refused`) decides which words the tap prints, a decided ask shows the lead's own
  `note`, and only an open one still says a lead was told.
- The desk needs the ask queue on screen: `GET /api/v1/catalog/asks/` for the lines, and
  `POST /api/v1/catalog/asks/resolve/` with `{askIds, decision, note}` to close one. The refusals this
  door returns are sentences for a human (`Nothing in the catalogue offers "60L" on Ndoo litro 20…`), so
  the screen has to show them rather than turn them into a generic failure. Done in step 5
  (`CatalogAskDesk`), and the sentences are printed verbatim on the line they belong to.
- The desk's work list has to read the coverage fields the panel is now served (`rows`, `tapped`,
  `shops`, `coded`, `sized`, `wordsFiled`, `wordsUnused`, `asksOpen`) instead of the two it shows
  today, and say what a lane's shape problem is: 223 rows with 2 tapped is a filing problem, 0 rows
  with 12 words filed is a typing problem, and the merchant's own shelf count is what tells them apart.
  Done in step 5 as `CatalogCoveragePanel`, folded until opened so it cannot push the filing table off a
  phone.
- `unfiled` has to appear as its own node rather than being left out of the tree, and until the picker
  can list a row with no lane, that node can only count them — it has to say so instead of looking
  like an empty folder. Half done: the scoreboard counts them and prints the lane texts, and the drill
  still waits on a `master-products` filter for a blank lane (`?niches=` covers a stray text, nothing
  covers no text). Dev and production hold zero today, so it cannot be clicked either.
- The desk's refusals are the server's English sentences, printed unchanged because paraphrasing them
  would be describing a door the screen does not own. Translating them belongs to the API, not to the
  panel.

## How to re-measure

```
python manage.py audit_catalog_duplicates            # duplicates by identity and by code
python manage.py audit_catalog_duplicates --coverage # plus verticals, words, and shop shelves
python manage.py audit_shelf_drift                   # tap share, shop shelves, and shop detail answers
```

Readings from the dev database on 2026-12-21, which holds the seeded catalogue plus local hand
testing rather than production's traffic:

- 279 rows. `Elektroniki na Teknolojia` 222, `Gari na Usafiri` 51 (filed the same day, below),
  `Chakula na Vyakula` 4 (2 live, 2 pending), the other nine verticals zero — every one of them
  already has its twelve shelf words filed, so they are empty of rows, not of shape. These are the
  link-only readings; from WP7 step 2 the same table groups a row into the vertical its lane text
  reaches, which moves one live electronics row and one retired home row into the open (223 and 1).
- 0 identity clashes, 1 code clash: `6100111222333` printed both on a 25L plastic basin and on an
  iPhone case size, so one of the two cannot be sold by scan until a lead edits it. 278 of the 279
  rows carry no code at all — every vehicle row among them — because inventing a code is worse than
  filing none, and a till that cannot scan a box says so on its own.
- 2 rows linked to no vertical, 1 naming a shelf with text instead of a link. Both are dev rows
  dated 2026-12-16, before the linking rule existed, and nothing writes that shape any more — the
  importer files a row against a word object, and the curation serializer makes `section` and
  `category_name` read-only. So the lines are history on this database, and a count to read once on
  production rather than a repair to script.
- Shelves holding one bucket twice: 0. Shelves whose key disagrees with their own words: 0. Both
  print at zero on purpose: a report that disappears when the table is clean cannot be told apart
  from a server still running the old code.
- 109 ledger entries: 54 filings, 52 publishes, 1 edit, 1 retirement, and one shop's ask. That single
  ask is dev's whole backlog, and `0036` arrives with it marked `open` — 108 curator rows stay blank.
  Production's backlog is the number still to read, and it is read after the migration, not before:
  until the column exists there is nothing to count.

Production was read on 2026-12-20 (222 rows, 2 linked shop products, 0 duplicates). Re-run both
before WP6 is scheduled, and re-run the production one immediately before this rule is deployed.

### The drift reading, production, 2026-12-29

`audit_shelf_drift` (commit `8b6ab74`) run against production, and the same scan on the dev file for
comparison. Production is the authority; dev differs by a few field shapes because it carries
hand-testing words the server does not.

- **562 questions across the filed words, and 0 words carrying their own list.** Every question a
  typist is served therefore comes from `defaults_for()` in code, not from a lead's authoring — the
  desk's question editor has been open since the shapes shipped and nobody has filled a list into it.
  Any claim about what typists are asked is a claim about this file, not about data.
- **22 of 562 questions (4%) can be tapped.** The mix: text 514, measure 16, choice 15, number 10,
  date 4, yesno 2, unit 1. Most of that 514 is legitimately typed — a capacity is a number and a
  model code is a name — but the count says the shapes were only ever written for the verticals that
  were filled early, so a typist in a later vertical gets boxes for everything.
- **0 choice questions with an empty option list, and 0 words with no questions at all.** Both read
  zero today because almost nothing is declared as a choice yet; the moment shapes are authored for a
  vertical this is the figure to re-read, since an empty picker is the one shape that looks like a tap
  and is silently a text box.
- **The shop side has barely begun: 2 shop shelves across 1 of 3 shops**, 0 naming a word no filed
  word matches, 0 shops holding one word twice, 0 rows with an answer their word never asked for, 0
  rows whose answers fell behind the master row. Every drift line prints zero.

That last point is the whole argument for ordering, and it is time-sensitive in one direction only:
a shop's shelf is created from the master row's name *text* with no link to the word, so the repair
that costs two rows today costs every shop that taps in from now on. Same for tightening what a
merchant may write into `attributes` — free now because nothing has been written, disruptive later
because rows would have to be rewritten or excused. The question shapes, by contrast, are code and
carry no data debt at all; they wait for whoever is next in a vertical.
