# Caskly

Vineyard and winery operations from the command line: blocks and
plantings, pest and disease scouting, spray records with withholding
periods, harvest picks and bins, crush and fermentation, barrel
ageing, blending, bottling, cellar stock, customers and invoicing,
tastings and wine-club shipments, compliance reporting, equipment
maintenance and staff tasks — one SQLite database, no dependencies
beyond Python 3.10+.

## Quick start

```sh
pip install .
caskly --db estate.db init
caskly --db estate.db --actor marwan variety add "Cabernet Sauvignon" \
    --color red --typical-brix 24.5
caskly --db estate.db --actor marwan block add NORTH \
    --name "North Slope" --area-ha 2.5 --soil "gravelly loam"
caskly --db estate.db --actor marwan planting add --block NORTH \
    --variety "Cabernet Sauvignon" --clone 337 --rootstock 101-14 \
    --row-start 1 --row-end 20 --vines 4000 --planted-on 2015-04-10
caskly --db estate.db block show NORTH
caskly --db estate.db --json vineyard
```

`--db` defaults to `$CASKLY_DB` or `caskly.db`; `--actor` defaults to
`$CASKLY_ACTOR` and is required for every mutation. Every mutation is
audited in the same transaction that applies it. `--log-level`
(`DEBUG`/`INFO`/`WARNING`/`ERROR`, env `$CASKLY_LOG_LEVEL`) controls
operational logging on stderr; it never touches the JSON payload.
See [.env.example](.env.example) for the three variables,
[SECURITY.md](SECURITY.md) for the threat model (the actor is
self-asserted; filesystem access to the database is full access),
and [CONTRIBUTING.md](CONTRIBUTING.md) for the conventions. A
[Dockerfile](Dockerfile) builds a stdlib-only image with the
database on a `/data` volume.

## Conventions

- **Exit codes:** `0` answered, `1` a negative answer about valid
  input (conflict, illegal transition, withholding period in force),
  `2` unusable input or environment.
- **Exact quantities:** money is integer USD cents; weights, volumes
  and lab readings are scaled integers (grams, millilitres,
  Brix ×10, pH ×100). The CLI takes human decimals and converts
  exactly — never through binary floats.
- **JSON everywhere:** every command accepts the global `--json`
  flag and emits the same structure the text renderer prints.
- **Private by default:** the database file is created `0600`.
- **Append-only schema:** databases from any earlier release upgrade
  in place; migrations are never edited after shipping.

## Features

### Vineyard structure

Grape varieties (colour, origin, typical harvest Brix), blocks
(area, soil, aspect, elevation, active/fallow/retired lifecycle) and
plantings (clone, rootstock, row runs, vine counts, spacing,
young/producing/grafted/removed lifecycle). Live row runs in a block
cannot overlap, a fallow or retired block takes no new planting, and
a block cannot go fallow or retired while vines are still producing.
`caskly vineyard` summarises area, live vines, density and the
variety mix.

### Scouting and sprays

Scouts record pest, disease, nutrition and weather observations per
block or planting with a 0-5 severity scale (severity 4-5 requires
notes), incidence percentage and growth stage; `scout summary` rolls
severity up by block and subject. Sprays are planned, applied or
cancelled, with product, active ingredient, target, rate and a
withholding period (pre-harvest interval). `spray check --block NORTH
--on 2026-09-01` answers whether the block may be picked that day —
exit 1 with the earliest clearance date while a withholding period
is in force — and `spray restrictions` reports every block at once.

### Harvest

Picks record weight, Brix/pH/TA ripeness readings, method and crew
per block or planting. A pick inside a spray withholding period is
refused (exit 1, with the clearance date), and only producing
plantings can be picked. Bins subdivide a pick for transport and may
never total more than the pick weight; rejected picks freeze their
bins. `harvest yield --season 2026` reports tonnes per hectare, kg
per vine and weight-averaged Brix by block and variety.

### Cellar vessels, lots and crush

Vessels (tank/barrel/cask/amphora/bin, capacity, location) hold at
most one wine lot and never more than their capacity; `in_use` is
derived from occupancy, never set by hand. Wine lots move through
must/fermenting/ageing/ready/bottled/archived, transfer between
vessels, split with exact volume conservation, and record measured
volume adjustments with a reason. `crush add` draws down accepted
harvest picks into a must or fermenting lot — cumulative kilograms
may never exceed the pick, vintage and variety must match, and the
juice yield must sit in a plausible 300-900 ml/kg window. `caskly
cellar` summarises capacity, wine volume and utilisation.

### Fermentation and lab

`lab add` records Brix, pH, TA, volatile acidity, free/total SO2,
alcohol and temperature per lot, warning on high VA, high total SO2,
out-of-range pH and free-over-total SO2. `ferment` judges each live
lot active, sluggish, stuck or dry from its Brix curve, estimates
alcohol from the sugar drop, and computes molecular SO2 from free
SO2 and pH against the 0.5 mg/L protection target; `lab so2` gives
the potassium-metabisulfite dose to reach a free-SO2 target.
Cellar additions accept a total amount or a g/hL dose rate converted
against lot volume, and malolactic fermentation is tracked per lot
(not started / in progress / blocked / complete, with strain).

### Ageing operations

Racking moves a lot to a new vessel with a declared lees loss and
frees the source; topping moves wine from a source lot into a barrel
lot conserving total volume (styles must match, vintage/variety
mismatches warn). Lees stirring, oak work and sampling are recorded
as cellar operations with before/after volumes, so losses are
accounted. Barrels carry toast, oak origin and fill number.
`ageing report` lists live lots with ullage and flags barrels
overdue for topping against a configurable interval.

### Blending

`blend add` drafts a plan drawing measured shares of existing lots
into a destination — an existing lot to credit (`--dest-lot`) or a
new lot created on execution (`--new-lot`, with vintage, style and
vessel). Components carry percentages that must sum to 100 within
0.5 points before approval; draws are normalised to the target
volume so millilitres conserve exactly, and no component may draw
more than its source holds — checked at approval and again at
execution, because the cellar moves in between. Execution
decrements the sources, credits or creates the destination, frees
emptied vessels and records a volume-weighted lab estimate on the
destination from each source's latest reading (pH combined through
hydrogen-ion concentration, not averaged). `blend trial --volume-l
100` scales a recipe to a bench volume and flags shortfalls without
touching the cellar. Executed and cancelled plans are immutable.

### Bottling and finished stock

`bottling add` plans a run from a `ready` lot: bottle size, closure
type, label lot, planned bottles, bottles per case and run cost.
Planned volume may never exceed the lot — checked at plan, start
and completion, where the draw is actual bottles plus declared fill
loss, reported as fill-loss and variance percentages. QC checks
recorded while the run is in progress (mean fill volume, dissolved
oxygen, defects) are judged against fixed thresholds (fill within
2% of nominal, DO at most 1.00 mg/L, no defects), and a run cannot
complete until its latest check passes. Completion packs full cases
into finished stock with loose bottles tracked separately and
traceability to run, source lot and label lot; cost per bottle and
per case come from the run cost. A lot emptied by bottling becomes
`bottled` and frees its vessel. `stock list` shows cases on hand,
reserved and available.

### Customers, orders and invoicing

Customers are trade, retail or wine-club accounts, optionally with
a credit limit; suspended customers cannot confirm orders. An order
is drafted with case lines priced per case and an optional discount
percentage, then confirmed — which reserves finished stock so the
same cases cannot be promised twice and checks the customer's
exposure (unpaid invoice balances plus confirmed/shipped uninvoiced
totals) against their credit limit. Shipping draws the reserved
cases out of stock; cancelling a confirmed order releases the
reservation. Invoices are raised once an order has shipped (one per
order), freezing subtotal and discount and adding tax on the
discounted amount, all in integer cents. Payments cannot exceed the
balance; status moves issued, partially paid, paid, and overdue is
derived from the due date. `caskly sales` summarises orders,
invoiced/collected/outstanding amounts, overdue invoices and case
stock.

### Weather, phenology and frost

`weather add` records a day per block (min/max temperature, rain,
humidity, wind); `weather summary --season` derives growing degree
days (base 10 C), rainfall, frost days and heat days. `phenology
add` tracks when a planting reaches each growth stage in a season,
rejecting duplicate stages and records whose dates contradict the
stage order; `phenology board` shows the latest stage per planting.
`frost add` raises an alert from a forecast minimum at or below
2 C with watch/frost/severe severity and the mitigation planned;
alerts move open, acknowledged, resolved, recording the actual
minimum and any damage.

### Equipment, maintenance and tasks

`equipment add` registers tractors, sprayers, presses and the rest
with an optional service interval and meter hours; the next service
due date is derived from the last service, with overdue and
due-soon (14 days) flags. `equipment maintenance` records services,
repairs and inspections with cost in cents -- only services and
inspections reset the service clock, and meter readings cannot go
backwards. `task add` creates prioritised staff tasks linked to a
block and/or equipment (maintenance tasks must name their machine),
moving open, in progress, done or cancelled; completing a task with
`--record-service` also writes the service record. Equipment with
open tasks cannot be retired, and retired equipment refuses new
tasks and maintenance. `caskly ops` reports overdue servicing,
machines in maintenance and open/overdue tasks.

### Wine club and tastings

`club join` starts a membership for a club customer at a tier with
a fixed member discount (classic 10%, reserve 15%, collector 20%);
memberships pause, resume and cancel, and a packed shipment blocks
cancellation. `club shipment` plans a member shipment with priced
case lines; `club pack` reserves finished stock exactly like a
confirmed order (overselling refused, paused memberships frozen),
`club ship` draws the reserved cases out, and cancelling a packed
shipment releases the reservation. `tasting add` schedules a
cellar-door tasting with seat capacity and per-seat fee; bookings
for customers or named guests hold seats so the room cannot be
oversold, cancelling frees seats, and completing turns unmarked
bookings into no-shows. `tasting pour` opens bottles from finished
stock -- loose bottles first, then breaking unreserved cases --
and a tasting that has opened bottles cannot be cancelled.

### Compliance returns

`compliance add` opens a monthly, quarterly, annual or custom return
for a period; `compliance compute` snapshots the period from the
books themselves — completed bottling runs and their losses, trade
orders and club shipments dispatched, bottles opened for tastings —
so the declaration cannot drift from the cellar records. Declared
volumes can be recorded per category and filing is blocked when they
differ from the books by more than 5% unless the variance is
explicitly acknowledged. Live returns may not overlap, so a litre
cannot be declared twice; returns move draft, filed, accepted or
rejected (a rejected return can reopen unless a replacement covers
the period), duty is estimated on dispatched volume at the return's
rate per litre, and `compliance summary` totals filed volumes.

### Field work and irrigation

`work add` records a canopy or soil pass — pruning, shoot thinning,
leaf removal, hedging, tying, suckering, cover-crop work,
fertilising — against a block and optionally a planting, whose row
run bounds the rows worked; crew hours and cost are kept with cost
per hectare derived. Irrigation passes carry water volume and method
(drip by default), derive the depth in millimetres over the worked
area, and keep soil-moisture readings before and after, warning when
moisture did not rise. An identical pass is refused as a duplicate,
retired blocks and removed plantings take no work, and a mistaken
record is voided with a reason rather than deleted. `work summary`
rolls passes, hours, cost and irrigation water up by kind and block
for a season, with days since the last irrigation.

### Backup, export and import

`backup create estate-2026.db` takes a consistent snapshot through
SQLite's online backup API, written `0600` and refusing to overwrite
without `--force`; `backup verify` re-opens a snapshot read-only and
reports integrity, foreign-key violations, schema version, table
counts and the file's SHA-256. `export` dumps every table (or a
chosen `--table` subset) to one JSON document with format, schema
and count metadata. `import` loads such a document back preserving
ids, but only into an empty database unless `--replace` is given —
merging two estates' books by accident is exactly what it refuses.
Format, schema version, table and column names and foreign keys are
validated inside one transaction, so a bad file changes nothing, and
the importing database keeps its own audit trail.

### Crop estimation

`caskly estimate add EST-1 --block NORTH --planting 1 --season 2026 --on 2026-08-01 --vines-sampled 120 --bunches-per-vine 18.5 --bunch-weight-g 140` forecasts yield from a field sample: kg per vine, tonnes, tonnes per hectare, a confidence band from the sampled share of vines, and an optional target-yield comparison. `estimate confirm` makes it the live forecast (superseding the previous one for that scope and season); `estimate report --season 2026` puts confirmed forecasts beside actual harvested weight with variance, and names blocks still missing a forecast.

### Soil analysis and nutrition

`caskly soil add SOIL-1 --block NORTH --on 2026-02-01 --ph 5.2 --organic-matter 1.1 --nitrogen-ppm 6 --phosphorus-ppm 9 --potassium-ppm 60` records a lab result and rates each nutrient low/adequate/high with a deficiency list and acidity, salinity and organic-matter warnings. `soil plan --block NORTH` derives indicative lime (t/ha toward pH 6.5) and phosphorus/potassium (kg/ha to target, depth-scaled) figures from the latest analysis. `soil report --as-of 2029-01-01` shows the latest sample per block, deficiencies, stale samples and blocks never sampled.

### Spray programmes

`caskly programme add PROG-26 --block NORTH --season 2026 --expected-harvest 2026-09-20` starts a draft; `programme step PROG-26 --on 2026-04-10 --stage budburst --product SulfurFlow --active-ingredient sulfur --withholding-days 7` adds dated steps. A step whose withholding period cannot clear the expected harvest is refused, and repeating an active ingredient consecutively warns about resistance rotation. `programme activate PROG-26` creates the planned sprays (once only, rolling back on duplicates) for the existing spray machinery to apply and enforce. `programme report --season 2026` shows progress and blocks without an active programme.

### Dry-goods supplies

`supply add/receive/issue/return/adjust/quarantine/release/report` tracks bottles, closures, labels, yeast and cellar chemicals as dated lots. Issuing is first-expiry-first-out and refuses expired or quarantined stock; the report flags reorder levels and expiring lots and values what is on hand at lot cost.

### Grape supply contracts

`grower add/list` and `contract add/activate/deliver/accept/reject/report` manage bought-in fruit: a contract fixes target weight, price per kilogram and a Brix spec with a below-spec discount; deliveries are weighed gross/tare, priced on acceptance, capped at target plus tolerance, and the season report shows fulfilment, shortfalls and money owed per grower.

### Vine census and replanting

`census add/list/report` counts healthy, weak, diseased, dead and missing vines per planting against the number expected in the counted rows, tracks survival as a trend between censuses, and `replant add/establish/fail` records new vines capped by the gaps the latest census found.

### Blind sensory panels

`sensory add/sample/open/score/close/reveal/list/show/report` runs blind tastings of wine lots and benchmark wines: 100-point score cards with a fixed fault vocabulary, identity masked until reveal, consensus recommendations that fault majorities can override, taster calibration and lot score history.

### Harvest crews and piece-rate pay

`crew add/member/leave/shift/entry/close/pay/cancel/shifts/report` manages picking crews and what the work cost: piece, hourly or mixed (greater-of) pay, entries capped by the linked pick weight, below-floor effective-rate flags, and season productivity and cost-per-kilogram reporting.

### Certification and audits

`cert add/audit/start/finding/progress/resolve/verify/complete/issue/suspend/reinstate/report` tracks organic, biodynamic, sustainable, appellation and food-safety claims: audit outcomes derived from findings, severity-derived corrective-action due dates, evidence-based resolution with independent verification, and issuing blocked by stale audits or open critical/major findings.

### Nursery propagation

`nursery add|calluse|plant|grow|grade|dispatch|fail|close|list|show|report` tracks propagation batches from scion collection to dispatch. Counts only shrink: struck cannot exceed started, graded plus culled cannot exceed struck, and dispatched cannot exceed graded. Take and grade-out percentages are reported with low-take warnings.

### Water sources and allocations

`water source-add|source-list|source-show|source-status|allocate|use|uses|report` tracks where irrigation water comes from and how much of each season's allocation is left. Use beyond allocated plus carryover kilolitres is refused unless explicitly allowed, restricted sources refuse amenity use, and cumulative meter readings are cross-checked against logged use.

### Export consignments

`consignment add|list|show|line|unline|document|require-doc|ready|dispatch|arrive|cancel|report` runs export shipments. Case lines reserve finished stock immediately, the standard document checklist must be fully issued before a consignment can be marked ready or dispatched, and cancelling releases every reservation.

### Sparkling programme

`sparkling add|age|riddle|pressure|loss|disgorge|finish|cancel|list|show|report` runs traditional-method production. Tirage bottles an ageing or ready base lot and deducts its volume at once; riddling and disgorging are gated on the batch's minimum lees age (an explicit override reason is recorded and audited), dosage derives the sweetness category from brut nature to doux, and breakage is tracked per stage so remaining bottles on lees are always exact. Cancelling before disgorging writes the bottles off rather than restoring lot volume.

### Customer returns and credit notes

`return add|line|receive|inspect|release|credit|reject|cancel|list|show|report` handles wine coming back against shipped or delivered orders. Lines are capped at ordered cases minus live returns' claims, inspection restocks resaleable cases, destroys damaged/faulty ones and holds quarantine cases until a release decision, and credit notes (whole or partial, never double-crediting) reverse the order discount and invoice tax exactly, applying against the invoice balance still owed or becoming refund due / account credit without mutating invoice totals.

### Barrel programme

`barrel add|fill|empty|sanitise|repair|repair-done|retire|list|show|report` tracks individual oak barrels as assets (cooperage, origin, toast, capacity, cost). Fills link a live lot without deducting lot volume, warning when active fills exceed it; emptying annualises evaporation as the angel's share; refilling after emptying is gated on a sanitation record dated on or after the emptying. Fill count drives the oak-impact category (new oak to neutral), repairs return barrels dirty, retirement records salvage, and the report carries straight-line book value, overdue sanitation and total evaporation.

### Wine shows and competitions

`show add|enter|pay|waive|ship|withdraw|judge|close|cancel|list|show|report` runs competition entries against finished stock. Entering is gated on the deadline, sample bottles ship only after the fee is paid or waived (loose bottles first, then breaking unreserved cases), and medals are derived from the score against each show's own gold/silver/bronze thresholds, with trophies reserved for gold.

### Safety, chemicals and incidents

`chemical add|list|show|sds|archive`, `incident add|list|show|investigate|action|action-done|action-verify|close` and `safety report` cover the hazardous-chemical register and incident management. SDS review dates are derived and flagged when stale, incompatible hazard classes cannot share a storage location without a recorded override, spills must name the chemical, serious incidents must be investigated before closing, and corrective actions need evidence plus independent verification.

### Pricing, tiers and promotions

`price list-add|lists|show|line|unline|activate|archive|promo-add|promo-cancel|promos|quote|report` prices finished stock per sales channel. Draft lists take quantity-tier lines (a higher tier may never price above a lower one), activation makes a list immutable and forbids overlapping active lists on a channel, promotions refuse to overlap where both could apply, and `price quote` resolves list, tier and promotion into gross/discount/net with a below-cost warning where bottling cost is known.

### Gift cards and vouchers

`giftcard issue|show|list|redeem|topup|refund|freeze|unfreeze|void|replace|extend|expire-sweep|report` runs stored-value cards as a liability ledger. Redemption is partial-friendly but capped at the balance and refused on frozen, voided or expired cards; refunds can never exceed what was put on the card; a lost card is frozen then replaced with its exact balance moved to a new code; voiding and expiry write unspent value off as breakage, which the report totals beside outstanding liability and redemption rate.

### En primeur futures

`futures campaign-add|open|close|cancel-campaign|show|campaigns|offer|accept|decline|pay|cancel|fulfil|allocations|report` sells a vintage before bottling. A campaign's case cap is bounded by what the lot volume could physically fill, offers reserve cases against that cap, partial acceptance releases the remainder, payments are capped at the balance, cancellations refund in the ledger, and fulfilment draws paid cases from finished stock of the same lot once delivery opens.

### Crop insurance

`insurance policy-add|cover|activate|cancel|expire-sweep|show|list|claim-file|claim-assess|claim-approve|claim-deny|claim-withdraw|claim-pay|claim-show|claims|report` insures blocks against named perils. Insured values sum to no more than the aggregate limit, activation refuses double insurance on a block, claims are checked against term, cover and filing window, and approval applies the deductible before capping at the remaining limit, with tranche payments and a loss-ratio report.

### Product recalls

`recall open|contain|notify|acknowledge|recover|writeoff|dispose|cost|close|cancel|show|list|report` runs traceability incidents over finished stock. Opening traces shipped customers through order lines, containment quarantines unreserved cases out of saleable stock, recoveries and write-offs are capped per customer at what they were shipped, and closure requires full notification, accounting and disposition, with a cost ledger and recovery report.

### Effluent and discharge permits

`caskly effluent permit-add|activate|suspend|reinstate|expire-sweep|show|list|discharge|discharges|sample|breaches|breach-ack|breach-resolve|report` runs treated-wastewater discharge under permit. Volume is preventive: a discharge past the daily cap, or while the permit is draft, suspended, expired or outside its term, is refused. Quality is detective: each lab sample outside its BOD, TSS or pH limit raises a severity-graded breach, three open breaches auto-suspend the permit, and reinstatement waits until every breach is resolved with its corrective action.

### Excise and bonded warehouses

`caskly excise warehouse-add|warehouse-suspend|warehouse-reinstate|warehouse-close|warehouse-show|warehouses|movement-add|dispatch|receive|cancel|duty-pay|movement-show|movements|report` runs wine held under duty suspension. Receipts credit bond, transfers debit at dispatch and credit what actually arrives (shortages beyond a 0.5% transit allowance are charged duty), and domestic removals charge duty per litre of pure alcohol while export and supervised-destruction removals are duty-free against a reference. Unpaid duty plus potential duty on wine in transit may never exceed the warehouse guarantee, and a warehouse closes only empty with no duty outstanding.

### Instrument calibration

`caskly calibration instrument-add|instrument-retire|instrument-show|instruments|calibrate|calibrations|check|checks|overdue|report` keeps the lab instrument register. A calibration's result is derived from its as-found and as-left error against tolerance: pass, adjusted, or fail-and-quarantine, with the next due date one interval out. Verification checks between calibrations quarantine immediately on an out-of-tolerance deviation, cannot substitute for a missing or expired calibration, and only a passing calibration returns a quarantined instrument to service.

### Staff training and competency

`caskly training staff-add|staff-leave|staff-show|staff|qualification-add|qualifications|record-add|record-verify|record-revoke|records|check|expiring|report` keeps the people register and the tickets gated work depends on -- spray operator, forklift, confined space, first aid. A qualification type carries its validity (or is a lifetime award) and warning window; recording a completion derives expiry and supersedes the previous current record so exactly one record per person and type is live. Verification happens once and never by the holder, revoking does not revive superseded evidence, and the competency check answers plainly whether a named person may do gated work on a named date. The report flags every active person missing a qualification their role requires.

### Waste and compost

`caskly compost batch-add|input-add|activate|log|cure|mature|reject|batch-show|batches|apply|applications|waste-add|waste|report` tracks what leaves the site and what returns to the soil. Waste loads are recorded by stream and destination so the diversion rate is measured, and hazardous loads cannot leave without a licensed contractor and docket. Compost batches are built from weighed inputs whose C:N ratios combine into a weighted recipe; activation refuses a pile too small, single-material, or outside the C:N band that heats. Temperature and turning logs evidence the thermophilic phase, maturity is earned with age, hot days and a cooled pile, and finished compost is spread on blocks capped at the finished mass with the rate per hectare derived from block area.

### Cellar-door tours and visitor bookings

`caskly tours product-add|product-retire|products|session-add|session-confirm|session-cancel|session-complete|session-show|sessions|booking-add|booking-pay|booking-cancel|check-in|bookings|report` runs the visitor programme. A product sets capacity, minimum viable party, duration, ticket price and deposit percent; sessions are scheduled against it with a guide. Bookings can never oversell a session -- held and confirmed places together are capped at capacity and waitlisted parties are promoted in order when places free up. Money is tracked per booking: deposit due at booking, balance before the session, cancellation refunds scaled by notice given, a cancelled session refunds everyone in full, and no-shows are not refunded. A session cannot run below its minimum party without an explicit override, check-in is per booking on the day, and the report separates gross takings, refunds and net with occupancy and no-show rates.

### DTC shipping compliance

`caskly shipping permit-add|permit-suspend|permit-reinstate|permit-revoke|permit-renew|permits|dry-add|dry-remove|dry|check|ship-add|ship-dispatch|ship-deliver|ship-refuse|ship-return|ship-cancel|ship-show|shipments|report` keeps each destination state's rules next to the shipments they govern. A permit carries its channel, expiry, per-recipient annual cap, optional whole-state cap, tax rate and fee, and two live permits cannot cover the same state and channel over overlapping dates. A shipment may only be planned under an active, unexpired permit, into that permit's state, outside every dry-area ZIP prefix, with adult age verification recorded; planned volume reserves cap headroom, dispatch re-checks the permit on the actual dispatch date, and refused or returned shipments free the cap again. Tax is computed from the permit rate and frozen on the shipment. The check command answers eligibility with every reason and the headroom left, and the report totals volume, value and tax by state and year with the renewal diary of permits expiring within sixty days.

### Vineyard land leases

`caskly leases add|activate|schedule|pay|review|renew|terminate|complete|show|list|report` keeps the long promise of leased land and its arithmetic in one place. A lease records landlord, parcel, optional block, area, term, fixed or per-hectare rent, annual escalation, payment frequency, notice days and renewal options. Activation generates the rent schedule -- every instalment priced from the annual rent, escalated at each anniversary and split by frequency -- and refuses a second active lease on the same parcel over overlapping dates. Payments are a ledger against instalments: partial payments leave a balance, overpayment is refused, and overdue arrears are derived from due dates. A market rent review reprices future unpaid instalments and leaves paid history untouched; renewal consumes an option, enforces the notice deadline unless an override reason is recorded, and schedules the new years at the continuing escalation. Early termination cancels future instalments, keeps arrears on the books and can add a termination fee, and completion requires expiry with a clean ledger. The report totals leased area, annual rent commitment, rent per hectare, dues in the next twelve months, arrears and upcoming notice deadlines.

### Vineyard netting

`caskly netting net-add|deploy|retrieve|repair|retire|net-show|nets|report` tracks bird and hail netting as the capital asset it is. A net records type, material, area covered and cost; deployment onto a block is capped by the area the net can cover and a block cannot be double-covered beyond its area, retrieval returns it to store, and repairs log damage kind, severity and cost against the net. Retirement writes off the remaining book value, which depreciates over the net's expected life, and the report totals deployed coverage, repair spend and book value by type.

### Machinery fleet

`caskly machinery add|meter|service|fuel|breakdown|repair|retire|show|list|report` keeps the tractor and implement fleet honest. The hour meter only moves forward, service falls due by hours since the last service against the machine's interval, and fuel fills record litres, cost and the meter reading so consumption per hour is derived, not guessed. Breakdowns open and close with repair cost and downtime days, retirement records salvage value, and the report carries fleet book value, machines due or overdue for service, fuel burn and downtime.

### Client cellarage

`caskly cellarage add|deposit|withdraw|bill|pay|close|show|list|report` stores customers' wine for a monthly fee per case. A deposit whose declared value per case exceeds the account's insured cap is refused until cover is raised, withdrawals are capped at cases on hand, and fees accrue by whole calendar months on cases still stored -- billing is idempotent, so running it twice in a month charges once. Arrears past the grace period block withdrawals unless an override reason is recorded, closing requires no cases and no balance, and the report carries insured value stored, fee income billed and collected, arrears and the oldest wine.

### Cellar-door till

`caskly till open|sale|refund|payout|payin|close|show|list|report|day` runs the cellar-door drawer. A session opens at one location with a counted float and only one session per location may be open, because two drawers sharing a float can never be reconciled. Every movement is a ledger entry by tender -- cash, card, gift card -- and a gift-card sale really redeems the card (a refund credits it back) under the same rules as the giftcard commands. Sales may carry itemised lines that must sum exactly to the amount. Cash refunds and payouts can never exceed the cash physically in the drawer, card and gift-card refunds are capped by that tender's sales in the session, and closing counts the drawer against the ledger-derived expected cash: a variance beyond tolerance needs a written explanation before the session may close. The day report aggregates one date's takings across locations by tender, with items sold.

### Wine auctions

`caskly auction add|lot-add|open|lot-withdraw|bid|hammer|pass|pay|close|cancel|show|lot-show|list|report` runs the library-vintage sale. Lots are catalogued while the auction is in draft -- reserve, estimates, seller -- and the catalogue freezes when bidding opens; an auction cannot open empty. A bid must beat the current high bid by at least the minimum increment, though the first bid may open below reserve because reserve gates the hammer, not the bidding. A lot hammers only when the high bid meets reserve, a reserve-met lot cannot be passed, a lot under bid cannot be withdrawn, and the buyer owes hammer plus the buyer premium frozen on the auction. Settlement payments are a ledger capped at that total, lots still owing past the settlement window flag overdue, the auction closes only when every lot is sold, unsold or withdrawn, and the report carries sell-through, hammer and premium totals, collected versus outstanding and the top lot.

### Wedding and event venue hire

`caskly wedding space-add|space-retire|spaces|book|extra|pay|confirm|cancel|refund|complete|show|list|report` keeps the hire book for the barrel hall and the lawn. A space carries seated and standing capacities, a hire fee and the deposit percent that secures a date. A booking starts as an enquiry -- guests must fit the space -- with priced extras on top of the hire fee. Confirming requires the deposit paid and the date free: two confirmed bookings can never hold the same space on the same day, however many enquiries were chasing it. Payments are a ledger capped at the outstanding balance, cancellation refunds scale with notice from a full refund at six months down to nothing inside a fortnight (recorded as a refund owed and paid out through the same ledger), completion requires the day to have arrived with the balance settled, and a space with future confirmed bookings cannot retire under them. The report carries booked revenue, collected and outstanding, refunds owed, upcoming events and cancellations.

### Winery restaurant

`caskly restaurant table-add|table-retire|tables|dish-add|dish-reprice|dish-retire|menu|book|pay|tip|refund|seat|order|fire|serve|void|cancel|no-show|complete|show|list|report` runs the terrace restaurant. Tables carry area and seats, dishes carry course, price and plate cost so food-cost percent is known live, and repricing never rewrites lines already ordered. A reservation holds one table for one lunch or dinner slot, with a per-person deposit that caps payments before seating and gates seating itself. Lines move ordered to fired to served (voided only before firing), the bill adds a frozen service percent with tips ledgered separately, cancellation refunds the deposit on a notice ladder, a no-show forfeits it, and the report carries covers, revenue, average spend, food cost and no-show rate.

### Guest accommodation

`caskly stay room-add|room-retire|rooms|rate-add|rates|book|pay|refund|check-in|extra|extend|check-out|cancel|no-show|task-add|task-done|tasks|show|list|report` runs the rooms above the barrel hall and the vineyard cottages. Seasonal rate windows override the base rate and may never overlap; a booking prices every night at booking time and freezes the total, with the first night as deposit. Two live stays can never overlap in one room, payments before arrival are capped at the deposit, a pending housekeeping task blocks check-in, checkout settles the balance and queues the next clean, extending reprices only the added nights, and the report carries room nights, average daily rate, 30-day occupancy, arrivals and dirty rooms.

### Vineyard research trials

`caskly trial add|treatment-add|plot-add|start|measure|cost|analysis|complete|abandon|show|list|report` runs the estate's small-plot experiments before a block is committed. A trial states its question, primary metric and minimum replicates; exactly one treatment is the control (enforced in the schema too), every treatment needs its replicate plots before the trial can start, and the design freezes once running. Measurements are per plot against a ranged metric catalogue -- Brix, yield per vine, pruning weight, clusters, disease incidence, berry weight -- stored scaled so means are exact. Costs ledger against the trial, completion requires the minimum measured replicates on the primary metric plus a written conclusion, abandoning requires a reason, and analysis reports per-treatment means, spread and delta against the control.

### Carbon accounting and apiary

`caskly carbon` keeps the estate footprint: entries name a factor
from the scope 1/2/3 catalogue, an inventory year freezes when
closed with its bottles produced (kg CO2e per bottle), offset
credits retire once against a closed year and never below net
zero, and reduction targets compare gross footprints so offsets
cannot masquerade as cuts. `caskly apiary` keeps the hive book:
inspections flag queenless hives and varroa counts over the
3-per-100 threshold, treatments carry honey withholding that
blocks harvest, and the report is the winter picture -- losses,
overdue inspections and alerts.

### Distillery

Pomace and lees are distilled rather than wasted. `distillery still-add` registers pot and column stills; `marc-add` records weighed lots; `run-start` charges a still out of one lot (never more than it holds, never while the still is in maintenance or already running) and `run-complete` records the heads, hearts and tails cuts with a yield sanity cap. Hearts become exactly one spirit lot (`spirit-create`); `spirit-dilute` proofs it down with the new strength derived from alcohol conservation, `spirit-draw` records samples, losses and bulk sales, and `spirit-bottle` enforces the legal minimum strength for the kind (grappa and marc spirit 37.5% ABV, brandy 36%). `distillery report` speaks excise: litres of pure alcohol on hand by kind, hearts yield per 100 kg, and lots below bottling strength.

### Biosecurity

The estate is divided into risk zones (`biosecurity zone-add`, `zone-assign`); a block sits in exactly one. `entry-log` books every person, vehicle and machine entering a zone and enforces the gate: high-risk and quarantined zones refuse entry without hygiene, and off-estate machinery must show a washdown anywhere. Hygiene stations (`station-add`, `station-service`) go overdue on their service interval. Pest `inspect` records vines checked and positives with result arithmetic checked; a confirmed phylloxera finding quarantines the zone immediately, and `zone-lift` needs a clear inspection dated after the quarantine began. Incoming plant material (`material-add`) needs a phytosanitary certificate reference and serves its quarantine before `material-release`, which also demands a clear inspection. `biosecurity report` shows quarantined zones, overdue stations, hygiene compliance and open incidents.

### Smoke taint

When smoke reaches the estate, `smoke event-add` opens the event and `reading-add` books daily PM2.5 and exposure hours per block inside the event window; the exposure index (PM2.5-hours) is derived. Grape `sample-add` records guaiacol and 4-methylguaiacol markers and derives risk from estate thresholds. `smoke decide` records the per-block call -- accept, monitor, divert or reject -- refusing decisions without a sample, acceptance of high-risk fruit without a written override, and divert/reject without a reason. `event-assess` stays blocked until every sampled block is decided, and `mitigation-add` costs the response (washing, carbon fining, reverse osmosis, blending, early picking) for the `smoke report`.

### Solera fractional blending

A solera is never emptied: `solera saca` draws bottling wine from level 0 under a maximum-draw fraction and a minimum rest between draws (either gate needs a written reason to override), `rocio` replenishes each scale from exactly one level above, and `sobretabla` feeds new wine into the top criadera. Scales are contiguous, carry age-weighted volume, and age exactly between dated operations, so average age is derived from the mixing arithmetic rather than asserted. `merma` books evaporation and other losses, `check-add` records alcohol, volatile acidity and flor coverage with derived verdict flags, and `solera report` derives turnover, the steady-state average age the draw rate implies, and whether the solera scale still meets its target age.

### Keg fleet

Wine on tap runs on a keg cycle, and `keg` enforces it as a state machine: a keg starts dirty, `keg clean` only marks it cleaned when the method reaches its minimum temperature and the ATP swab passes (a failed swab is booked and the keg stays dirty), and `keg fill` needs a current annual pressure test and an ageing or ready lot, deducting the fill volume from that lot. `keg dispatch` charges the deposit to an active customer; `keg return` refunds it less any damage fee and sends damaged kegs to maintenance rather than the wash queue. Lost kegs forfeit their deposit until found, repaired kegs re-enter through cleaning, and `keg report` derives deposit liability, average days out, clean failure rate, overdue kegs, filled kegs past best-before and pressure tests falling due.

### Custom crush

Third-party clients bring fruit and the estate crushes, ferments and bottles it for a fee, without the wine ever becoming the estate's. Contracts carry contracted tonnes, a crush rate and a tolerance band; intakes book against an active contract only and cannot pass the tolerance ceiling, crush is billed on accepted tonnes after rejections, and finished wine is released only against a settled balance unless an override reason is recorded. The report derives yield in litres per tonne, fulfilment, outstanding balances and client wine still held.

### Cellar sanitation

Cleaning-in-place runs on plans, not memory: each plan for an equipment type carries ordered steps with minimum concentration, contact minutes and temperature, plus a cleaning frequency. Assets bind to a plan and their due date derives from the last *passed* clean, so a failed attempt is recorded with its reasons and still consumes chemical without resetting the clock. ATP and micro swabs verify a passed clean against plan thresholds; a failed or pending swab, a later failed attempt, or an overdue date flags the asset not cleared for use until a re-clean passes both parameters and swab. Chemical stock is drawn per received batch, expired or insufficient batches are refused, and usage is costed pro-rata.

### Wine faults

A fault case has to earn its status and then earn its way out. The catalogue names each fault, its category and the primary marker that decides it, with suspect, confirm and resolve thresholds. A case opens against a lot as suspected; confirmation needs one lab reading past the confirm threshold or two independent observers at suspect level or worse. Remediation is an ordered plan against a confirmed case: dosed treatments compute grams from mg/L and volume, legal caps refuse outright (copper at most 0.50 mg/L, one SO2 addition at most 50 mg/L), required steps cannot be skipped, and downgrade or destroy close the case as such, never as resolved. A re-test resolves only inside the resolve threshold; still over, severity escalates and the next treatment may run. Unresolved confirmed faults block bottling clearance while suspected cases only warn.

### Pomace valorisation

What leaves the press is stock, not waste, until the clock says otherwise. Byproduct streams carry an expected yield per tonne crushed and a storage limit; batches received against a crush reference track received against expected, and spoilage is derived from the limit, blocking processing once past it. Processing runs obey strict mass balance -- output plus loss never exceeds input, the residual is derived -- and produce seed oil, compost, tartrate, spirit or feed with yield percentages and costs, while batch status syncs from quantities. Sales draw processed stock FIFO, skipping spoiled perishable runs, under contract-enforced price, minimum lot and coverage dates, with a payment ledger that refuses overpayment and derives overdue. Disposal of raw or processed material is costed with its compliance note, and the report derives stock, spoilage risk, yield against expected and margin.

### Fortified wine

Port and sherry styles carry their rules with them: alcohol and sugar ranges, minimum ageing, allowed vessel, and whether flor must be kept alive. Spirit lots are drawn down by actual additions and insufficient stock is refused. A fortification run computes the addition by Pearson square, records the sugar at arrest, flags actual against planned beyond tolerance, and needs an override reason when the resulting sugar sits outside the style range. Ageing gaugings derive the angel's share, fino lots take flor checks and younger-wine feedings that re-weight volume, alcohol, sugar and average age, and blending claims a 10/20/30/40-year indication only when the volume-weighted average age earns it. Release is gated on minimum age, a recent passing lab check, alcohol and sugar in range and healthy flor; clearance lists the gates and release enforces them.

### Trade and press samples

`sample recipient` registers distributors, retailers, press, influencers and partners with an optional annual bottle cap; `sample request` runs each sample through requested/approved/dispatched with a 90-day same-wine duplicate guard, cap checks at approval and dispatch, stock drawn loose-first without touching sales-reserved cases, frozen bottle and shipping cost, a follow-up date, and a recorded outcome (listing, order, scored review, rejection or silence). `sample report` shows channel conversion, cost per conversion, overdue follow-ups and cap usage.

### Wildlife damage and deterrents

`wildlife observe` records transect counts per block and species -- animals seen, clusters sampled and damaged -- deriving incidence, severity and estimated yield loss. `wildlife deterrent` registers gas cannons, acoustic units, fencing, falconry and other deterrents with service intervals; `wildlife deploy` places one unit on one block at a time, and observations know whether cover was in place. `wildlife action` records control work, refusing lethal kinds without a permit reference. `wildlife report` lists alerts, species totals, covered-vs-uncovered incidence, unprotected high-damage blocks and overdue service.

### Trellis infrastructure

`trellis system add/list/show/retire` registers each trellis installation on a block (VSP, GDC, lyre, pergola, bush, Scott Henry, Smart-Dyson) with rows, row length, posts and wires per row; total wire kilometres, posts per row, age and replacement-due date are derived, never typed. `trellis inspect add/void/list` records posts/wires/anchors checked and failed and derives failure rates and a sound/fair/poor/critical condition. `trellis repair plan/done/cancel/list` plans costed work that may cite the inspection that found it (same system only, never a void one) and tracks budget against actual. `trellis report` lists poor/critical systems, overdue replacements, stale inspections, outstanding failures and planned versus spent repair money.

### Soil erosion and drainage

`erosion feature add/status/list/show` records gullies, rills, sheet wash, bank slips, track wash, blocked drains and sediment per block, with derived channel volume and an open/monitored/remediated/closed lifecycle. `erosion assess add/void/list` is a RUSLE estimate (A = R x K x LS x C x P) with factors range-checked to their published domains, giving tonnes per hectare per year, a tolerable/moderate/high/severe risk band and annual soil loss over the affected area. `erosion work plan/done/cancel/list` tracks cover crops, check dams, drain cutting, riprap and other remediation. Closing a feature requires a completed work and a tolerable latest assessment, or an explicit override reason kept on the record. `erosion report` lists unaddressed high-risk features, unassessed features, overdue works and spend.

### Tissue analysis

`tissue sample add/void/list/show` records petiole and leaf-blade collections per block (optionally per planting, which must sit on that block) at flowering, veraison, pre-harvest or dormant cane; a collection under fifty petioles or thirty blades is flagged inadequate rather than trusted. `tissue result add` records one lab result per nutrient in its own unit -- percent for N/P/K/Ca/Mg/S, ppm for the micros -- with plausibility caps, and a second result for the same nutrient conflicts instead of overwriting. Each result rates deficient, marginal, adequate, high or excessive against sufficiency bands keyed by tissue and stage (stages without published bands rate unrated, never borrowed), short nutrients carry a plain recommendation, and the sample view shows the trend against the previous sample of the same block, tissue and stage. `tissue report` takes the latest sample per block and lists deficiencies, inadequate and stale samples and unsampled blocks.

### Top-working

`topwork project add/status/list/show` converts an established planting to a different variety (converting to the variety already there is refused) by chip bud, T-bud, cleft graft or whip-and-tongue; live projects on one planting may not between them target more vines than it holds, and abandoning a project needs a reason and frees its vines. `topwork op plan/done/cancel/list` carries cutback, grafting, sucker removal, training, re-grafting and guard removal -- completing grafting stamps the project grafted and accumulates vines up to the target, and post-graft work refuses to run before grafting. `topwork assess add/void/list` counts takes, weak unions and dead grafts inside the vines checked, deriving take rate, projected established vines, the re-graft shortfall and cost per established vine. Retraining requires a seventy percent take and producing requires the retraining season to have passed, with overrides recorded; expected yield ramps at 0/40/80/100 percent of the mature per-vine yield. `topwork report` lists projects needing re-grafting, unassessed grafts, overdue operations and spend.

### Trunk disease

`trunk survey add/void/list` counts mild, severe, dead and (on a follow-up) recovered vines inside the vines inspected on one planting, for esca, eutypa, botryosphaeria, phomopsis, black foot, mixed or unknown disease, deriving incidence, mortality, a 1/2/3-weighted severity index, a risk rating banded on incidence (low under 2%, moderate under 5%, high under 10%, else severe) and symptomatic vines projected across the whole planting. A baseline cannot claim recovered vines; a follow-up requires a treatment completed before it and may not recover more vines than the previous survey found symptomatic. `trunk treat plan/done/cancel/list` carries curettage, trunk renewal, sucker retraining and vine removal -- remedial work capped at the latest survey's symptomatic count and refused with no survey at all -- plus wound protection, biocontrol and other preventive work up to the whole planting, with cost per treated vine. `trunk planting` summarises one planting: latest survey and risk, incidence trend against the previous survey, treatments by status, vines removed, spend and cost per recovered vine. `trunk report` ranks plantings by risk, counts projected symptomatic vines still untreated since the latest survey, and lists overdue treatments and spend.

### Maturity sampling

Berry maturity sampling turns the pick decision into numbers with a
trail. `maturity target set --planting ID` sets one planting's
ripeness goal for a season (Brix, defaulting to the variety's typical
picking Brix, optional pH and picking window); moving a target that
already stands needs `--replace`, so it is never shifted quietly
under samples taken against it. `maturity sample add CODE --planting
ID --berries N --brix B` records a berry draw with optional pH,
titratable acidity and mean berry weight; a draw under 100 berries is
flagged undersized and kept out of every rate. Samples derive
potential alcohol (Brix x 0.55) and the sugar-acid ratio.
`maturity show --planting ID` reports the latest sample, the sugar
loading and acid decline rates over the last 21 days of adequately
sized samples, the predicted date the target Brix is reached, the
status band (below / approaching / at target / overripe), a
dehydration flag when berries shrink while Brix jumps, and a stale
flag when the latest sample is over a week old inside the picking
window. `maturity report` rolls every sampled or targeted planting
of the season into status counts with approaching, at-target,
overripe and stale lists. Mistaken samples are voided with a reason,
never deleted.

### Tartrate stability

`tartrate test add CODE --lot LOT --method conductivity --before-us 1250
--after-us 1180` records a mini-contact test: the conductivity drop is
computed, never typed in, and judged stable under 3%, borderline from 3%
to 5%, unstable over 5%. Cold tests (`--method cold_test --temp-c -2
--duration-hours 72 --crystals` / `--no-crystals`) must run at or below
0 °C for at least 24 hours, freeze tests at −4 °C or colder; each method
refuses the other methods' evidence fields, and a conductivity rise is
refused as a misreading. Mistaken tests are voided with `--reason`
(`tartrate test void`), which re-derives the lot's state from the
previous recorded test. `tartrate treat plan CODE --lot LOT --kind KIND`
plans stabilisation — cold stabilisation and contact process carry a
holding temperature (−8 to 2 °C), CMC / metatartaric / mannoprotein a
dose capped at 0.1 / 0.1 / 0.3 g/L, electrodialysis and ion exchange a
treated volume no larger than the lot holds — optionally anchored to the
`--test` that condemned the lot, which must belong to it. Completing a
treatment (`tartrate treat done`, actual cost defaulting to budget) moves
the lot to `treated_unverified` until a later recorded test proves it;
cancelling needs a reason. Bottled and archived lots can be neither
tested nor treated. `tartrate lot --lot LOT` shows the derived state,
latest test, treatments, spend and cost per litre treated, and
`tartrate report [--as-of DATE]` counts ageing/ready lots and volume by
stability state, lists unstable, borderline, treated-unverified and
untested lots, overdue planned treatments, and total spend.

### Winter pruning

`pruning programme add PR27-CAB --planting 1 --system cane --target-buds 24 --season 2027 --budget 9000` plans one planting's dormant-season prune: training system (spur, cane, minimal, mechanical, mixed), buds to retain per vine, target vines (the whole planting by default) and a budget; one programme per planting per season, and a removed planting cannot be pruned. `pruning pass add` records the work — pre-prune, final prune, cane selection, tying down, wound protection, sucker removal — inside the dormant window (1 September before the season to 31 May of the season year), with crew size, hours and actual cost giving vines per crew-hour and cost per vine; the first recorded pass moves the programme to in progress, final-prune vines accumulate against the target and may not pass it, tying down is refused on non-cane systems, and wound protection needs a recorded cutting pass first. `pruning sample add` weighs sample vines (pruning weight and buds retained per vine, cane count, previous harvest yield) and derives buds against target, buds per gram, the Ravaz index with its balance rating (under 4 over-vigorous, 4–10 balanced, over 10 over-cropped), a pruning-weight rating (under 0.30 kg weak, 0.30–0.80 kg balanced, over 0.80 kg vigorous) and an undersized flag under ten vines. A programme completes only when final-pruned vines reach the target (or with a recorded override), abandoning needs a reason, and passes and samples can be voided with a reason. `pruning report [--season 2027] [--as-of DATE]` totals completion, vines remaining and spend, counts the latest samples' balance ratings, and lists programmes behind — in progress under 50% final-pruned after 1 February of the season year.

### Protein stability

`protein test add PT1 --lot L26-CHA --method heat_test --before-ntu 1.0 --after-ntu 6.1 --heat-temp-c 80 --duration-hours 2` records the evidence a white will not throw a protein haze in a warm shop window: a heat test (held at 70 C or hotter for at least an hour) is judged by the turbidity rise — under 2 NTU stable, 2–5 borderline, over 5 unstable — and a TCA test by whether precipitate forms; verdicts are computed, never typed, and mistaken tests void with a reason. `protein trial add` builds the bentonite dose ladder one bench fining at a time, each heat-tested afterwards, and derives the minimum effective dose — the lowest dose that came back stable — as the recommendation, since bentonite strips aroma along with protein. `protein treat plan` fines the lot (bentonite, bentonite-silica, casein, gelatin, isinglass, pea protein) under house dose caps; a bentonite dose below the proven minimum, or bentonite on a red lot, is refused without a recorded override, and finishing derives total agent from lot volume and flags stripping risk above 1 g/L. A lot's state is derived — latest verdict, `treated_unverified` when a finished fining postdates the last test, or `untested` — and `protein report` totals states and volumes across ageing/ready lots, lists lots trialled without a stable dose, overdue finings, average bentonite dose and spend.

### Dissolved oxygen

`oxygen reading add OR1 --lot L26-CHA --context tank --do-mg-l 2.80 --temp-c 15` records a dissolved-oxygen measurement and judges it from the number: at most 0.50 mg/L protected, up to the 1.00 mg/L bottling ceiling watch, up to 2.50 elevated, above that excessive; with a sample temperature it also reports percent saturation. `oxygen event add` records a wine movement — racking, transfer, filtration, pumping, barrel topping, bottling — optionally bracketed by before/after readings that must belong to the lot and bracket the date, deriving the oxygen pickup (minimal up to 0.20 mg/L, moderate to 0.50, severe above); a protected operation names its inert gas and an unprotected one cannot claim one, and oxygen falling across a movement is refused, since that is a treatment. `oxygen treat plan` schedules the deliberate removals — sparging, blanketing, headspace flush, vacuum degas, membrane contact — with gas rules, per-kind duration caps, and an override gate when the lot already measures protected; completion may cite the verifying reading, deriving reduction and whether the target was met. A lot's state is derived — latest verdict, `treated_unverified` when a finished treatment postdates the last reading, or `unmeasured` — and `oxygen report` totals states and volumes across ageing/ready lots, lists excessive and unmeasured lots, overdue treatments, pickup totals and average latest DO.

### Sulfur dioxide

`sulfur reading add SR1 --lot L26-CHA --context tank --method aeration_oxidation --free-mg-l 30 --total-mg-l 90 --ph 3.40` records free and total SO2 with the sample pH and judges the wine by its molecular SO2 -- `free / (1 + 10^(pH - 1.81))`, the only fraction that protects -- unprotected under 0.35 mg/L, marginal to 0.5, protected to 0.8, excessive above; bound SO2, the free SO2 that would reach 0.5 molecular at that pH, and headroom to the style's total-SO2 ceiling (200 mg/L red/fortified, 250 white/rose/sparkling, 300 dessert) are derived, total below free is refused as a bench error, and mistaken readings void with a reason. `sulfur addition plan` doses potassium metabisulfite (57.6% SO2), SO2 gas (100%), liquid solution (10% w/v, dosed in ml) or effervescent tablets (whole 2 g tablets, rounded up) from a stated free-SO2 increase or target free SO2 and the lot's volume, refusing -- without a recorded override -- to dose an already excessive lot or to project total SO2 past the style ceiling; completion may cite the verifying reading, deriving the actual free increase, the binding loss and whether the target was met. A lot's state is derived -- latest verdict, `treated_unverified` when a finished addition postdates the last reading, or `unmeasured` -- and `sulfur report` totals states and volumes across ageing/ready lots, lists unprotected, marginal, excessive, over-ceiling and unmeasured lots, overdue additions, average latest free/molecular SO2, SO2 added and average binding loss.

### Wine acidity

`acidity reading add AR1 --lot L26-CHA --context ageing --method titration --ta-g-l 6.5 --ph 3.25` records titratable acidity and pH (malic acid, volatile acidity and residual sugar when the lab ran them) and judges the wine balanced, flat, sharp or conflicting against its style's TA/pH band -- the same TA at pH 3.7 is flat and exposed, because potassium has neutralised acid the titration still counts. Volatile acidity is judged sound/watch/elevated/over_limit against the legal ceiling (1.08 g/L white/rose/sparkling, 1.20 red/fortified/dessert) and an over-limit lot is flagged blend-blocked; pH carries a microbial-stability risk (stable to 3.60, watch to 3.80, unstable above); malic acid whose tartaric equivalent exceeds the measured TA is refused as a bench error, and mistaken readings void with a reason. `acidity adjustment plan` doses seven agents -- tartaric, malic, citric and lactic acidulants, calcium carbonate, potassium bicarbonate and potassium tartrate deacidifiers -- by equivalent-weight effectiveness from a stated TA delta or target TA and the lot's volume, under per-agent caps (citric hardest at 0.50 g/L), a bench-trial gate for adjustments over 1.00 g/L, and recorded overrides for out-of-window projections, extreme pH or VA-blocked lots; large adjustments must be approved by someone other than their planner, and completion may cite the verifying re-reading, deriving the achieved delta and a buffering variance flag. A lot's acid state is derived -- latest assessment, `adjusted_unverified` when a finished adjustment postdates the last reading, or `unmeasured` -- and `acidity report` totals states and volumes, lists flat, sharp, conflicting, blend-blocked and unmeasured lots, overdue adjustments, average TA/pH/VA and adjustment spend.

### Phenolics and colour

`phenolics reading add PR1 --lot L26-CAB --context ageing --method spectrophotometry --a420 1.2 --a520 2.4 --a620 0.6` records the three-wavelength colour picture (anthocyanins, total phenolics, tannin and polymeric pigment when the lab ran them) and derives colour intensity, hue, component shares and a pale/balanced/deep assessment against the style's band -- the same intensity that is balanced in a rose is invisible in a red and alarming in a white. Tannin is judged soft/balanced/harsh where structure is the point, browning and oxidation-suspect flags separate age from air, and internal contradictions (tannin mass past total phenolics, serious anthocyanins with no A520) are refused as bench errors; mistaken readings void with a reason. `phenolics treatment plan` fines with eight agents -- PVPP and casein for browning, gelatin and egg white for harsh tannin, isinglass to clarify, activated carbon, oenological tannin to add structure back, gum arabic to stabilise -- each limited to its real purposes, dosed in g/hL from the lot's volume under per-agent caps, with recorded overrides for carbon, tannin into white or sparkling wine, gelatin on red, stripping a pale lot or adding to a harsh one, an allergen-declaration gate for egg and casein finings, and a bench-trial plus second-approver gate on large doses; completion may cite the verifying re-reading, deriving achieved intensity and tannin deltas and a wrong-way variance flag. A lot's phenolic state is derived -- latest assessment, `treated_unverified` when a finished treatment postdates the last reading, or `unmeasured` -- and `phenolics report` totals states and volumes, lists pale, deep, browning, oxidation-suspect and unmeasured lots, overdue treatments, average intensity/hue/tannin and treatment spend.

### Microbial stability

`microbial test add MT1 --lot L26-CAB --organism brettanomyces --method culture_plate --cfu-per-ml 450` records a lab result (volatile phenols, acetic acid and residual sugar when the lab ran them) and derives the verdict -- not_detected, low, established or spoilage_risk -- from per-organism count bands: Brettanomyces is established past 100 cfu/mL and a spoilage risk past 1000, Oenococcus bands sit two orders higher because it is the malolactic worker, fermenting Saccharomyces is capped at low however large the count, and any Zygosaccharomyces detection is established. Count and qualitative flag must agree, ATP swabs report qualitatively only, and three escalations move the verdict with the reasoning recorded: residual sugar with a refermentation yeast, combined volatile phenols at the 400 ug/L sensory threshold flagging phenolic taint even when the plate is clean, and acetic acid alongside detected Acetobacter. Bottled lots may only be tested as a bottled check, archived lots not at all, and mistaken tests void with a reason. `microbial treatment plan` treats with seven kinds under their own rules -- sterile filtration pore-size lines, chitosan, DMDC hard-capped and ready-lots-only, lysozyme, SO2 shock judged by derived molecular SO2, heat flash and UV windows -- with a blind-treatment override gate and a second approver when the baseline is spoilage risk; completion may cite the verifying retest, deriving log10 reduction and cleared-or-not. A lot's microbial state is the worst organism state, treated-unverified ranking above watch and below established, and `microbial report` lists spoilage-risk, established, treated-unverified and unmeasured lots, overdue treatments and spend.

### Frost protection

`frostguard asset add WM1 --kind wind_machine --block NORTH --coverage-ha 4.5 --rated-lift-c 2.5` registers protection plant against a block -- wind machines, heaters, sprinklers, candles, foggers, helicopter service -- under per-kind rules: coverage cannot exceed the block, a wind machine under 2.00 ha is refused as not worthwhile, sprinklers must state an application rate (and other kinds refuse one), fuel is whitelisted per kind, and service intervals derive ok/due_soon/overdue status. `frostguard event add FE1 --block NORTH --on 2026-04-14 --stage budburst --forecast-min-c -3.0` records the night; severity is derived from the actual minimum against the stage's critical temperature (budburst -2.2 C, flowering -1.1 C), so the same -2 C is severe at budburst and mild while dormant. `frostguard run add FR1 --asset WM1 --event FE1 --start 01:30 --end 06:45` ties plant to night with the physics enforced: wind machines and helicopters need a recorded inversion of at least 0.5 C or an override, sprinkler rate must meet the table for the night's minimum and stopping at or below 0 C needs an override, overlapping runs of one asset and retired assets are refused, sprinkler water is derived from rate, duration and coverage, and measured lift derives effectiveness against rating. `frostguard damage add FD1 --event FE1 --buds-sampled 200 --buds-damaged 46` derives damage percentage and band, yield loss may not exceed damage, and re-assessment supersedes with history. `frostguard report` flags unprotected severe events, totals cost per protected hectare-event, effectiveness by kind, and protected-versus-unprotected average damage.

### Precision viticulture

`vigor scan add VS1 --block NORTH --source drone --index ndvi --stage veraison --mean 0.62 --min 0.31 --max 0.84 --cv-pct 24.5 --resolution-cm 5 --cloud-cover-pct 5` records one block, one date, one vegetation index -- NDVI, NDRE, EVI or leaf area index -- with mean inside its own min..max, a uniformity band derived from the coefficient of variation and a vigor class derived against per-index thresholds (0.45 is a strong NDRE and a weak NDVI). Satellite and drone scans state cloud cover and a satellite scene over 30% cloud is refused without a recorded override; dormant scans are refused outright. `vigor zone add VZ1 --scan VS1 --class low --share-pct 30 --mean 0.42` carves the scan into low, medium and high ground whose means must sit inside the scan's range and in order against each other, shares capped at 100% and fully zoned only at exactly 100%. `vigor prescription plan VP1 --scan VS1 --input nitrogen --rate-low 40 --rate-medium 25 --rate-high 10` turns a fully zoned scan into per-zone rates with the agronomy enforced: compensatory inputs feed weak ground more, leaf removal runs the other way, equal rates everywhere are refused, large planned totals need an approver other than the planner, and applying derives variance against plan flagged beyond 15%. `vigor harvest-plan VS1` ranks zones low-vigor first as the suggested pick order with expected tonnes, and `vigor report` flags blocks never scanned or still highly variable and unzoned.

### Canopy management

`canopy assessment add CA1 --block NORTH --stage fruit_set --method point_quadrat --vines-sampled 20 --shoots-per-vine 18 --leaf-layers 2.1 --interior-leaves-pct 35 --interior-clusters-pct 45 --fruit-exposure-pct 30 --gaps-pct 10 --canopy-height-cm 160 --canopy-width-cm 60` measures one block's canopy -- distinct from fieldwork's log of who worked where and vigor's spatial index maps. Each method carries a minimum vine sample, dormant assessments are refused, exposed plus interior clusters cannot pass 100%, and density band, exposure band, a 0-100 balance score, sunburn risk, shoots per metre of row and canopy surface per hectare all derive from the measurements and the planting's spacing. `canopy pass plan CP1 --block NORTH --kind leaf_removal --planned-on 2026-06-20 --planned-stage fruit_set --method hand --side east --target-exposure-pct 55 --area-ha 2.5 --crew-size 6 --est-hours 40 --labour-rate 18 --basis-assessment CA1` plans the intervention inside its phenology window with its own target metric; west-side leaf removal at veraison needs an override against sunburn, crop thinning is hand work, a basis assessment must be same-block, live, within 45 days and actually improved on, and estimated cost past $2,500 needs an approver other than the planner. Passes run planned -> approved -> in_progress -> completed: starting states the actual stage (outside the window needs an override), completing states actual hours and may link a post-pass assessment, from which attainment derives met, missed or honestly unverified. `canopy report` flags blocks dense, overgrown or shaded with no live pass, overdue passes, and cost per hectare with attainment by kind.

### Yeast and fermentation nutrition

`yeast strain add EC1118 --name EC-1118 --species saccharomyces_cerevisiae --form active_dry --temp-min-c 10 --temp-max-c 30 --alcohol-tolerance-pct 18 --nitrogen-demand low --so2-tolerance-mg-l 50 --killer-factor killer --dose-min-g-hl 20 --dose-max-g-hl 30 --flocculation high` catalogues the organism -- distinct from the fermentation module's Brix and SO2 readings. The catalogue enforces biology: a Torulaspora claiming 16% alcohol tolerance is refused, because that error strands ferments. `yeast inoculation plan YI1 --lot L26-CAB --kind cultured --role primary --planned-on 2026-09-20 --strain EC1118 --dose-g-hl 25 --must-temp-c 22 --must-brix 24 --must-so2-mg-l 30` ties strain to lot with total grams derived from lot volume; wild ferments state no strain or dose, and sequential inoculation enforces the co-ferment pattern (non-Saccharomyces first, Saccharomyces to finish). Rehydration records its physics -- water 35-42 C, 10-30 minutes, protectant required into a cold must -- pitching checks must temperature and SO2 against the strain, and establishment requires Brix actually falling. `yeast yan add YA1 --lot L26-CAB --yan-mg-l 120 --brix 24` derives required YAN from sugar and demand class with a deficient-to-excess verdict; `yeast nutrient add YN1 --lot L26-CAB --product dap --dose-g-hl 25 --timing one_third_depletion` derives the YAN contribution, caps cumulative inorganic salts at the 96 g/hL legal limit, and refuses late inorganic nitrogen yeast cannot take up. Stuck ferments run diagnosed -> treating -> restarted -> resolved: toxic ferments need a yeast-hull detox, restart strains must clear current alcohol by two points with a 5-10% pied de cuve, and resolving past 4 g/L residual sugar needs an override admitting the wine stays sweet. `yeast report` flags fermenting lots with no inoculation record and overfed lots.

### Sur-lie ageing and batonnage

`lees programme plan LP1 --lot L26-CHA --lees-kind fine --style sur_lie_white --planned-on 2026-01-05` ties a lot to a lees regime: each style carries its stirring interval and minimum/target months (barrel-fermented weekly for at least six months, sparkling base monthly towards long autolysis), gross lees held past three months needs an override, and one live programme per lot is enforced. `lees programme start LP1 --lees-volume-l 80 --free-so2-mg-l 25` snapshots the lot volume and flags SO2 high enough to slow autolysis. `lees stirring add LS1 --programme LP1 --method batonnage_rod --minutes 15 --aroma yeasty` records batonnage with method/vessel compatibility (no barrel rolling in a tank), duration windows and a required note for reductive aroma; the next due date and overdue days derive from the interval. `lees assessment add LA1 --programme LP1 --free-so2-mg-l 8 --reductive-score 3` derives months on lees, autolysis stage and a reductive-risk verdict from days unstirred, SO2, temperature and score. `lees programme complete LR1 --programme LP1 --recovered-l 1900 --lees-loss-l 45 --destination-vessel T2` racks off with recovered/loss accounting, minimum-months enforcement and the lot volume and vessel following the move. `lees report` lists overdue stirrings, the reductive risk list, months-on-lees distribution and total lees loss.

### Winery energy book

`energy asset add BAT1 --name 'Cellar Battery' --kind battery --capacity-kw 50 --capacity-kwh 200 --max-charge-kw 40 --max-discharge-kw 45` catalogues plant with kind-true capacities: a solar array claiming storage or a generator without fuel is refused. `energy tariff add TAR1 --name 'Estate Tariff' --effective-from 2026-01-01 --base-rate-cents-per-kwh 20 --tier-threshold-kwh 1000 --tier-rate-cents-per-kwh 30 --export-rate-cents-per-kwh 8 --demand-rate-cents-per-kw 500` prices the grid with a tier split and demand charge in exact deci-cent arithmetic. `energy reading add ER1 --tariff TAR1 --period-start 2026-09-01 --period-end 2026-09-30 --generated-kwh 6000 --consumed-kwh 8000 --exported-kwh 1000 --imported-kwh 3500 --battery-charged-kwh 800 --battery-discharged-kwh 700 --peak-demand-kw 90` enforces the physics -- export cannot pass generation plus discharge, supply must meet demand within a tenth or carry an override, live periods may not overlap -- and derives self-sufficiency, self-consumption, net cost and saving against buying everything from the grid. `energy load add EL1 --reading ER1 --category refrigeration --kwh 3200` allocates consumption to real winery draws, capped by what the reading consumed. `energy cycle add EC1 --asset BAT1 --charged-kwh 160 --discharged-kwh 140 --soc-start-pct 20 --soc-end-pct 30` derives round-trip efficiency and checks state-of-charge movement against capacity. `energy run add EG1 --asset GEN1 --reason outage --hours 4 --fuel-l 120 --generated-kwh 320` derives kWh per litre under the nameplate. `energy report` totals generation, cost, saving, load mix with refrigeration share, battery efficiency and generator fuel.

### Wholesale distribution

`distribution distributor add DIST1 --name 'North Coast Wines' --territory 'North Coast' --country US` catalogues the counterparty. `distribution agreement add AGR1 --distributor DIST1 --exclusive --starts-on 2026-01-01 --ends-on 2026-12-31 --margin-pct 30 --discount-pct 15 --min-annual-cases 50 --rebate-tier1-cases 40 --rebate-tier1-pct 2 --rebate-tier2-cases 80 --rebate-tier2-pct 4` drafts the contract: margin plus discount past sixty percent, exclusivity without a minimum, and rebate tiers that do not ascend are all refused. `distribution agreement activate AGR1` enforces exclusivity against overlapping active agreements in the same territory, however the territory is cased or spaced. `distribution shipment plan SH1 --agreement AGR1 --stock BOT1 --cases 50 --planned-on 2026-02-01 --list-price-per-case 240.00` reserves finished cases exactly as a sales order does and prices the shipment net of the agreement discount; shipping draws the cases down, cancelling releases them, and a suspended agreement takes no shipments. `distribution depletion add DEP1 --agreement AGR1 --period-start 2026-02-01 --period-end 2026-02-28 --cases-depleted 30` reports sell-through, capped by cases actually delivered, so stock sitting at the distributor is stated plainly. `distribution rebate earn REB1 --agreement AGR1 --year 2026` earns the year's tier rebate once only, then approve and pay with a reference. `distribution report` totals shipped against depleted against at-distributor, minimum attainment, expiring agreements and rebate liability.

### Clarification and filtration

`caskly filtration` catalogues filter media by kind, records
filterability tests whose plugging ratio derives a verdict and a
recommended prefiltration step, and runs filtration with turbidity,
differential pressure, flux and clarity derived from the evidence.
Sterile completion requires a passed integrity test, and the
recorded loss leaves the lot so cellar volume always agrees.

### Irrigation scheduling

`caskly irrigation` registers method-true irrigation zones per
block, records soil and plant water-status readings with stress
bands, and plans events by target depth or duration. Purpose rules
gate frost, fertigation, deficit and establishment watering, and
metered completion is checked against the hydraulic expectation.

### Fining and cellar additions

`caskly additions` catalogues fining and cellar agents by
category with allergen and purpose compatibility, runs bench
trials as dose ladders that derive the recommended dose, and
plans, applies and racks additions under dose-cap and
bench-deviation gates. One un-racked fining per lot, powder
finings need a preparation note and settling days, and each
lot's labelling allergens are derived from what went into it.

### Appassimento grape drying

`caskly appassimento` dries grapes for passito and straw
wines: rooms with capacity and ventilation rules, lots laid
down per target style inside its day and weight-loss window,
and weighings that derive loss, predicted Brix by sugar
conservation and mould bands. Pressing is gated on days, loss,
mould and weighing evidence, and yields are judged against
prediction.

### Vermouth and aromatised wine

`caskly vermouth` catalogues botanicals by role with dose
caps and thujone estimates, states recipes that are refused
without Artemisia, and macerates batches in a base wine lot.
Fortification derives the spirit volume to target ABV,
sweetening derives finished sugar against the style band, base
wine must stay at least 75% of the volume, and bottling is
gated on the batch earning the vermouth name.

### Wine vinegar

`caskly vinegar` acetifies wine under control: acetators by
kind with aeration rules, mother cultures with generation
limits, and batches whose target acidity must sit between the
4 g/100mL vinegar floor and the theoretical ceiling from the
starting ABV. Readings derive conversion efficiency and
over-oxidation risk, infusions wait until ageing, and bottling
dilution is derived with the floor enforced.

### Carbonic maceration

`caskly carbonic` seals whole bunches under CO2: tanks by
kind with CO2-inlet honesty, method-true whole-bunch bands,
occupancy derived from fruit weight, and sealed-phase
readings that refuse integrity or Brix rebounds and flag
stalling, cooking and a leaking blanket. Pressing is gated
on sealed days and the anaerobic blanket with a physical
yield ceiling, and finishing derives malic degradation
against potential alcohol.

### Icewine

`caskly icewine` leaves fruit hanging for the freeze:
lots registered netted or not with a target Brix refused
below the 35 floor, readings deriving freeze-thaw cycles
and bird-loss risk, and picking gated on fruit frozen at
or below -8 C with no override. Pressing stays frozen
under a physical yield ceiling, and finishing closes the
sugar-consumed fermentation arithmetic.

### Shared helpers and batched reads

Small helpers shared by domain modules -- scalar sums, code
lookups, ranged integer and deci-percent fields, keyword
inserts -- live once in `common.py` with identifier validation
before any interpolation. List reads that used to query per
row (`vessel list` occupants, `harvest yield` vine counts,
`invoice list` payments) now batch into one query each and
return exactly the per-row views.

### Skin-contact and orange wine

`caskly skin-contact` ferments white grapes on their skins
like a red: white-only lots in a vessel the crushed fruit
physically fits, style bands for contact days, colour and
tannin declared up front, cap work tracked against dry-cap
risk, and pressing and finishing gated on the declared style
-- including a natural claim checked against the SO2 actually
added.

### Petillant naturel

`caskly petnat` bottles wine mid-ferment and lets the
remaining sugar make the bubbles: style pressure bands and a
bottle rating declared up front, bottling gated on residual
sugar (4 g/L makes a bar; past the bottle rating has no
override), aphrometer checks that flag leaking closures,
optional disgorging without dosage, and a finish that closes
the sugar-to-alcohol arithmetic.

### Biological ageing under flor

`caskly flor` ages white wine under a living yeast veil: barrels deliberately left with headspace, style calendars (fino and manzanilla two years, vin jaune seventy-five months untouched), veil coverage and cellar readings, topping rules that differ by style, and a finish judged on acetaldehyde, volatile acidity and evaporation.

### Botrytis and late-harvest sweet wine

`caskly botrytis` hangs white fruit for late harvest, noble rot or a selection of noble grains: infection readings that tell noble rot from grey, selective picking passes with coverage floors, press yield ceilings for shrivelled fruit, and a finish that closes the sugar account.

### Mistelle

`caskly mistelle` mutes fresh must with spirit before it can ferment: pineau with cognac, floc with armagnac, ratafia with marc. The blend arithmetic -- predicted alcohol, residual sugar and spirit share -- is checked at mutage, ageing follows each style calendar, and finishing is judged against the day-one prediction.

### Piquette

`caskly piquette` rehydrates pressed pomace for the cellar's second drink: colour follows the fruit, the water ratio is banded, predicted alcohol from the rehydration Brix must land in the low band that makes piquette piquette, and finishing is judged against the maceration calendar, drift from the day-one prediction and the liquid water plus pomace could ever yield.

### Verjus

`caskly verjus` presses grapes picked deliberately unripe: a Brix ceiling instead of a floor, fierce acidity, press yield banded per tonne, a settling calendar, then pasteurisation in its temperature band before finishing judges the acid that remains.

### Saba

`caskly saba` cooks must down to syrup: sugar is conserved, so the final volume is predicted on day one, readings watch the simmer for scorch, and finishing judges Brix, volume and volatile acidity against that prediction.

### Vin santo

`caskly vinsanto` dries grapes on mats, presses them onto the madre in a small sealed caratello, and judges the opening years later against the calendar, the bands and the evaporation a sealed barrel should show.

### Amaro

`caskly amaro` macerates botanicals in base spirit under a style contract -- aperitivo, digestivo, fernet or alpino -- sweetens once with the dilution arithmetic checked against the band, and finishes after the rest.

### Madeira

`caskly madeira` ferments must to a style residual-sugar contract, fortifies with grape spirit under the dilution and sugar-consumed arithmetic, then heats by estufagem or ages as canteiro for two years before finishing.

### Cold soak

`caskly coldsoak` holds crushed must cold for colour, aroma or texture, bands the molecular SO2 that free SO2 and pH actually give, watches anthocyanin gain and temperature creep, then warms and inoculates.

### Mead

`caskly mead` pitches honey musts whose sugar, potential alcohol and nitrogen target are derived from the weighed honey and water, schedules nutrient in the first third of depletion, and backsweetens only a stabilised lot, once.

### Cider

`caskly cider` presses apple and perry juice against its fruit-class tannin and acid contract, keeves or chaptalises within caps, converts malic acid, backsweetens a stabilised lot once, and carbonates by priming-sugar arithmetic.

### Sake

`caskly sake` brews polished-rice lots against their grade contract, builds the moromi in three additions, presses to a predicted kasu yield and dilutes genshu to drinking strength by warimizu arithmetic.

### Dealcoholisation

`caskly dealcohol` strips finished wine to a declared low- or no-alcohol claim, pass by pass, with method ceilings on removal and loss and a label held to the achieved alcohol.

### Kombucha

`caskly kombucha` pitches a SCOBY into sweet tea under a soft or hard claim, watches acidification readings for reversals, flavours by blending arithmetic, and seals second ferment by priming-sugar pressure arithmetic against the package cap.

### Grants

`caskly grants` runs funding applications under each programme's rate cap, ceiling and eligible cost categories, records spend inside the approval window against budgeted lines, and draws claims at the intervention rate on eligible spend not yet claimed, with retention and clawback tracked after closing.

### Cold chain

Shipments carry a logger under a class contract (band, freeze floor, heat ceiling, degree-hour excursion budget). Readings integrate against the clock, gaps are capped, mean kinetic temperature is reported, and disposition -- accept, quarantine for sensory recheck, or reject -- gates the carrier claim.

### Deposit return

Per-market deposit schemes track containers placed and returned, the deposit liability, the return rate against target on matured placements, and operator settlements that must match the ledger exactly -- handling fees, admin fees and surrendered unredeemed deposits.

### Pallet hire

`caskly pallet` runs pool hire contracts: issues and returns are counted against the on-site balance, hire accrues FIFO by the pallet-day after each pallet's free days, loss and damage carry their charges, and settlement with the pool must match the ledger exactly.

### Cooperage work orders

`caskly cooperage` sends empty barrels to a cooper under a quoted work order -- re-toasting, re-coopering, head/hoop replacement, leak repair, shaving -- with an approved ceiling over the quote, turnaround and warranty counted, the barrel's status and toast moving with the order, and payment ledgered against the actual charge.

### Library wine

`caskly library` holds the estate's aged bottles back on purpose: holdings laid down per wine, vintage and format, condition inspections whose ullage and seepage verdicts set the next inspection date, releases gated by the release-not-before date and a floor under the estimate, and revaluation with reasons so appreciation is arithmetic, not memory.

### Label approvals

`caskly labels` keeps one lawful label per wine, vintage and market: drafts carry declared versus measured alcohol, net contents, allergens and SO2, submission enforces each market's alcohol tolerance, nominal quantities, sulfite threshold and required elements (EU ingredients, nutrition and e-label QR; US government warning), revisions supersede only on approval, and printed labels are drawn for bottling or wasted against exact stock.

### Scarce-wine allocation

`caskly allocation` divides a short vintage on the record: offers carry bottles, price, per-member cap and request and claim windows, active customers request once each at a tier (collector, reserve, classic), and allocation shares bottles by tier weight with caps and largest-remainder rounding. Claims are paid in full before fulfilment; expired or declined bottles return to the pool for the waitlist.

### Residue testing

`caskly residue` keeps the evidence chain behind spray withholding: dated market MRLs per analyte and commodity, lab samples tied to a block or wine, per-analyte results with detection and quantification limits, and per-market assessment where not-detected only passes when the lab could have seen a breach.

### Bottle provenance

`caskly provenance` vouches for one bottle at a time: a serial issued at bottling, custody that only moves from the recorded holder, storage attestations, and per-feature authenticity checks. A failed feature disputes and freezes the bottle; three passed features verify it; a counterfeit verdict retires the serial forever.

### Block renewal

`caskly renewal` plans a block's renewal as economics: grub, fallow, plant and crop years in order with a real fallow, capital ledgered by stage, and a renew-versus-keep appraisal that names the payback year -- or says it never pays back, in which case approval needs an override reason on the record.

### Packaging and EPR

Packaging specs bill each component in grams per bottle-equivalent by material and recycled content. Market/year/material EPR rates carry bonus/malus modulation by recycled share, declarations snapshot per-material kilograms and fees for a period (overlaps refused), and same-format specs compare side by side so lightweighting shows its fee saving. `caskly packaging spec-add|component|spec-status|rate|declare|declaration-status|compare|list|show|kinds|report`.

### Harvest receival

Receival days carry pad capacity and an hourly clear rate; bookings name block, slot and expected tonnes and cannot overbook the day or the slot. Loads move booked, arrived, weighed, tipped with timestamps for queue delay, and the weighbridge records gross, tare and MOG dockage so payable tonnes are exact. `caskly receival day-add|book|advance|list|show|kinds|report`.

### Lab proficiency

`caskly proficiency` judges the lab blind: rounds hide the assigned value until the lab reports, then exact z-scores classify satisfactory, warning or action, En scores test the claimed uncertainty, and warning/action rounds open corrective actions that block the next round of the same analyte until closed. The report tracks per-analyte bias, so a lab always high on volatile acidity shows as a method problem, not noise.

### Enrichment

`caskly enrichment` plans chaptalisation under the zone cap: sucrose, concentrated must or rectified concentrated must for a must or fermenting lot, sugar computed exactly at 17 g/L per percent of potential alcohol, cumulative lift per lot held to the cap at planning, approval and addition, and verification against the measured potential alcohol.

### Must settling

`caskly settling` clarifies must before fermentation: static, flotation or centrifuge runs inside per-method temperature bands, enzyme dosed per hectolitre under a cap, minimum hours before racking, final turbidity judged against the 50-250 NTU clear band, and the lot volume reduced to the clear must left behind.

### Cellar CO2 safety

`caskly co2` watches the gas fermentation exhales into low cellar corners: monitored zones with calibrated sensors, readings driving a normal/warning/alarm/lockout state machine against the 5,000 ppm TWA, 30,000 ppm STEL and 40,000 ppm IDLH limits, latched alarms that clear only after a recorded ventilation run plus three sustained low readings, and entry permits refused in alarm or lockout, on overdue calibration, or into an unmonitored zone.

### Estate brewery

`caskly beer` runs the estate brewery beside the winery on arithmetic: grist bills with malt/adjunct ceilings, mash temperature setting the expected attenuation band, IBU computed per kettle addition from alpha-acid and boil utilisation, original gravity cross-checked against extract and efficiency, pitching rates by style, a lager diacetyl rest, priming and force carbonation both computed with a non-waivable package cap, and ABV derived from the gravity drop that the label must match.

### Cap management

`caskly capwork` records the daily work that decides extraction: a plan binds a must or fermenting lot to a technique (punchdown, pumpover, rack-and-return, delestage, submerged cap), a rounds-per-day cadence, target days on skins and a cap-temperature ceiling, with skin-work refused for white lots. Rounds are dated slots that cannot repeat or pass the cadence, hot caps flag against the ceiling, adherence is recorded against owed rounds, and completing early or under half adherence needs a recorded reason.

### Re-corking clinics

`caskly recork` runs re-corking clinics for library bottles: booking requires a latest inspection verdict of re-cork due, certification accounts for every bottle as passed or condemned, topping wine must be the same or a younger vintage at no more than 60 ml a passed bottle, and actual cost beyond 125% of the quote needs a recorded override. Returning writes a fresh sound inspection from the clinic evidence so releases unblock exactly when the work is done, and a clinic closes only when the bottles are back and the balance is zero.

### Oak alternatives

`caskly oakalt` doses oak alternatives -- powder, chips, cubes, spirals and staves -- into tank wine that will not see a new barrel: products register form, toast, origin, a recommended rate inside the band their form allows, price per kilogram and grams on hand, while dose plans bind a product to a wine lot with exact integer grams from the lot's volume, cost in cents, and a contact window per form (powder extracts in days, staves in months). Dosing draws stock down and refuses a dose the shelf cannot cover; removal records actual contact days against the plan, flagging early pulls and over-extraction past the form's maximum. Each dose adds a new-oak-equivalent exposure estimate, so `oakalt exposure` judges a lot's cumulative oak against a 100% cap and `oakalt report` flags overdue removals, lots over the cap and stock-short products.

### Climate indices

`caskly climate` turns a weather station's daily series into the indices a site or vintage is classified by: stations carry a hemisphere and latitude (both change the arithmetic — a southern season runs October to April of the harvest year, and the Huglin day-length coefficient `k` comes from the latitude band), daily observations record minimum/maximum temperature, rainfall and optional humidity and wind with one observation per station per date, and every index is computed on read in exact deci-degree integer arithmetic. A station-season reports Winkler growing degree-days (base 10 °C, regions I–V), the Huglin heliothermal index, the cool night index over the ripening month (September north, March south), growing-season mean temperature, rainfall by phenological period, frost and heat-spike days, and mean diurnal range — each with its coverage of the season window, flagged `incomplete` and marked unreliable below 90% so a half-recorded season is never quoted as a classification. `compare` puts seasons and stations side by side with year-on-year GDD deltas, and `report` summarises every station's latest (or chosen) season with its coverage flags.

### Mildew forecasting

`caskly mildew` turns daily block weather (`mildew weather-add`: minimum/maximum temperature, rain, leaf-wetness hours, relative humidity, and hours between 21 and 30 °C) into downy and powdery mildew infection events. Downy primary infection follows the weather half of the classic 10:10:24 rule — minimum temperature at least 10 °C and at least 10 mm of rain — once per season; after that, secondary periods need leaf wetness long enough for the day's mean temperature (6 hours at 16–20.9 °C, more when colder). Powdery mildew is tracked with a Gubler–Thomas style risk index: three consecutive days with 6+ warm hours trigger it at 20, further warm days add 20 up to 100, quiet days decay it by 10, and any day over 35 °C resets it to zero. `mildew assess --block NORTH --from … --to …` replays the recorded weather, raising events (a powdery event when the index first reaches the high band, 60) and advancing open ones through incubation — degree-days above 10 °C, 100 for downy and 70 for powdery — from `forecast` to `incubating` to `symptoms-due`; a scout then closes each event with `event-confirm` or `event-refute`, and one left unscouted fourteen days past due expires. `mildew index` shows a block's current powdery index and band, and `mildew report` flags blocks with incubating or symptoms-due events or a high powdery index, with a season summary by disease and status.

### Headspace blanketing

`caskly blanketing` manages the inert gas over part-full vessels — distinct from `oxygen`, which measures dissolved oxygen in the wine itself: `blanketing gas add N2 --kind nitrogen --stock-l 2000 --cylinder-l 5000 --pressure-bar 200 --price-per-l 0.05` registers a cylinder bank (argon, CO2 and blends too), `gas restock` refills it, and `blanket --vessel T1 --gas N2 --seal standard` derives the headspace from vessel capacity minus the wine in it, computes the gas from exact dilution physics (argon stratifies and needs 1.9 exchanges to reach a white's 1.0% headspace-oxygen target where nitrogen's mixing needs 3.1; default targets run 1.0% for white/sparkling to 3.0% for fortified), draws the stock and pressure down together, refuses a blanket the stock cannot cover whole, and fixes a due date from the gas's protection span scaled by seal quality. `verify --vessel T1 --o2-pct 0.8` records a headspace reading against the target — a failure shortens protection to two days past the reading, a later pass restores the original due date — while `status T1` derives protected/due/overdue/never for any date with an estimated dissolved-oxygen pickup for the unprotected days, and `report` lists overdue vessels by style-sensitivity risk tier (a white escalates after 3 days of grace, a fortified wine after 14), never-blanketed vessels, and low-stock gases.

### Reporting and audit

`caskly doctor` checks schema version, SQLite integrity and foreign
keys and counts every table. `caskly audit` lists recent mutations
with actor, action and details.

## Development

```sh
pip install -e ".[dev]"
ruff check src tests
ruff format src tests
mypy src
python -m pytest -q --cov=src/caskly --cov-fail-under=90
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the design,
[CONTRIBUTING.md](CONTRIBUTING.md) for the conventions every module
follows, and [CHANGELOG.md](CHANGELOG.md) for release history.

## License

MIT — see [LICENSE](LICENSE).
