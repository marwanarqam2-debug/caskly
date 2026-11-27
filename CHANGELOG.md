# Changelog

All notable changes to Caskly are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions
follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.46.0] - 2023-12-26

### Added

- Blend approval and settling runs now re-read and re-validate inside the write transaction, so a concurrent writer cannot invalidate the guards between validation and commit
- Blend execution lab estimate: latest reading per source lot in one batched query, integer totals divided half-up, pH combined through hydrogen-ion concentration in Decimal -- no binary float on a stored quantity; vessel-accepts guard is cellar's one copy, bound by blend execution
- Recall list/report totals and recovered-by-customer are grouped queries instead of per-row; the 0600 file restriction is store.restrict_file, shared by database, backups and exports

## [1.45.0] - 2023-12-26

### Added

- The identical _check guard copy-pasted into 26 domain modules is now common.check, bound by every caller, so the domain-rule failure contract (validation error, exit 2, module message) lives in one place
- Architecture index formatting normalised to one bullet per module; build caches are gitignored and untracked (verified with git ls-files) and are cleaned from the working tree

## [1.44.0] - 2023-12-26

### Added

- Inert-gas headspace blanketing of part-full vessels (schema v140), distinct from dissolved-oxygen measurement: gas banks register kind, stock, cylinder pressure and price, restock refills them
- Blanketing derives headspace from vessel capacity minus wine, computes gas by exact dilution exchanges per gas (argon stratifies, nitrogen mixes) to a style oxygen target, draws stock and pressure down together and refuses a blanket the stock cannot cover whole, due date from protection span scaled by seal quality
- Verification readings against target shorten or restore protection; status derives protected/due/overdue/never with estimated oxygen pickup, report lists overdue by style-sensitivity tier, never-blanketed vessels and low-stock gases

## [1.43.0] - 2023-12-26

### Added

- Mildew infection-period forecasting (schema v139): daily block weather drives downy primary infection by the 10:10:24 rule once a season and secondary periods by a mean-temperature leaf-wetness table, wet spells coalesced
- Powdery mildew Gubler-Thomas style index: three consecutive warm days trigger, further warm days add to 100, quiet days decay, a day over 35C resets; first crossing into the high band raises an event
- Events incubate on degree-days over 10C (100 downy, 70 powdery) forecast to incubating to symptoms-due, scout confirm/refute closes them, unscouted fourteen days past due expires; assess is idempotent

## [1.42.0] - 2023-12-26

### Added

- Climate indices from station daily series (schema v138): stations carry hemisphere and latitude, one observation per station per date, indices computed on read in exact deci-degree integer arithmetic
- Winkler growing degree-days base 10C regions I-V, Huglin heliothermal index with latitude day-length coefficient, cool night index over the ripening month, growing-season mean temperature, rainfall by phenological period, frost and heat-spike days, diurnal range
- Coverage of the season window always reported, flagged incomplete and unreliable below 90%; compare seasons/stations with year-on-year GDD deltas

## [1.41.0] - 2023-12-26

### Added

- Oak alternatives dosing (schema v137): powder, chips, cubes, spirals and staves register form, toast, origin, a recommended rate inside the band their form allows, price per kilogram and grams on hand
- Dose plans bind a product to a wine lot with exact integer grams from lot volume, cost in cents and a per-form contact window; dosing draws stock down and refuses a dose the shelf cannot cover
- Removal records actual contact days flagging early pulls and over-extraction; cumulative new-oak-equivalent exposure per lot judged against a 100% cap, report flags overdue removals, over-cap lots and stock-short products

## [1.40.0] - 2023-12-26

### Added

- Re-corking clinics for library holdings (schema v136): a clinic books only against a latest inspection verdict of re-cork due, bottles cannot pass what the holding holds, one open clinic per holding
- Certification accounts passed plus condemned for every bottle, topping wine must be the same or a younger vintage and at most 60 ml a passed bottle -- more ullage is condemnation, not topping; actual cost over 125% of quote needs a recorded override
- Returning condemned bottles out of the holding count and writing a fresh sound inspection from the clinic evidence, so releases unblock when the work is done; payment ledger against the actual and close only at zero balance

## [1.39.0] - 2023-12-26

### Added

- Cap management for red ferments (schema v135): one active plan per must/fermenting lot binding technique, rounds-per-day cadence, target days on skins and a cap-temperature ceiling; skin-work techniques refuse a white lot
- Rounds are dated daily slots with cap/juice temperatures and minutes, no slot twice and none past the cadence; cap past the ceiling flags over-ceiling and three degrees past is a hot cap
- Adherence is rounds recorded against rounds owed capped at target days; completing early or under half adherence needs a recorded reason, cadence can be steered mid-ferment with an audited reason

## [1.38.0] - 2023-12-26

### Added

- Estate brewery beside the winery (schema v134): grist bills with base/specialty/adjunct ceilings and wheat-beer wheat floors, strike-water ratio and mash-temperature fermentability bands
- Bitterness computed per kettle addition from weight, alpha-acid and boil-time utilisation; original gravity cross-checked against malt extract and efficiency so a hydrometer far from prediction is refused as measurement error
- Pitching rate by style (lager roughly double), gravity/attenuation readings, lager diacetyl rest, priming vs force carbonation arithmetic with a non-waivable package safety cap, ABV derived from gravity drop and label must match; overrides only for style-band deviations with a recorded reason

## [1.37.0] - 2023-12-26

### Added

- Cellar CO2 safety: monitored zones and calibrated sensors drive a normal/warning/alarm/lockout state machine against the 5000 ppm TWA, 30000 ppm STEL and 40000 ppm IDLH limits (schema v133)
- Latched alarms clear only after a recorded ventilation run started after the alarm plus three consecutive readings below the TWA limit; entry permits are refused in alarm/lockout, on overdue sensor calibration, or into an unmonitored zone, and permits closed after expiry record as expired

## [1.36.0] - 2023-12-26

### Added

- Fixed the float rounding the 1.35 grade verified: energy tariff, distribution discount/margin and bottling cost-per-bottle paths used round() on integer division, routing stored cents through binary floats with banker's rounding (2.5 cents became 2)
- New values.div_half_up is the one exact integer replacement -- halves away from zero, no float intermediate -- with unit tests pinning the half cases and large-value exactness

## [1.35.0] - 2023-12-26

### Added

- Must settling (debourbage) before fermentation: static, flotation and centrifuge runs on must lots only, one active run per lot, each method inside its working temperature band
- Pectolytic enzyme dosed in grams per hectolitre under a cap with the total computed exactly; a centrifuge run takes none
- Racking off gross lees enforces minimum settling hours per method and a real turbidity improvement, judges clear must against the 50-250 NTU band (too-clean strips yeast nutrients, too-dirty is still soup), flags lees past a quarter of the must, and writes the clear volume back to the lot (schema v132)

## [1.34.0] - 2023-12-26

### Added

- Pressing: presses with fruit capacity and service status, loads planned from harvest picks that cannot claim more fruit than the press holds or the pick still has unpressed, overlapping press windows refused
- Pressure cycles with fraction ceilings -- cuvee 1.2, taille 1.8, rebeches 2.2 bar -- pressure never falling and fractions never regressing within a load, total yield capped by extraction physics at 850 ml/kg
- Finishing weighs the press cake and checks juice-plus-cake mass balance against the fruit; report gives yield in litres per tonne, fraction shares and volume-weighted turbidity by press, flagging hard-pressed, taille-heavy and rough-juice loads (schema v131)

## [1.33.0] - 2023-12-26

### Added

- Enrichment (chaptalisation) plans for must/fermenting lots under zone caps -- cool 3.0, temperate 2.0, warm 1.5, hot none -- with cumulative lift per lot enforced at planning, approval and addition
- Exact sugar arithmetic at 17 g/L per percent of potential alcohol; sucrose weighed, concentrated and rectified must measured by stated concentration with added volume checked against the vessel and applied to the lot
- Planned to approved to added to verified, achieved lift derived from what actually went in, off-target and at-cap flags in the report (schema v130)

## [1.32.0] - 2023-12-26

### Added

- Lab proficiency testing: schemes and blind rounds where the assigned value stays hidden until the lab reports its own result
- Exact z-scores classified satisfactory/warning/action at the conventional bands, En scores against claimed uncertainty, warning/action opening corrective actions that block the next round of the same analyte until closed with cause and change
- Report with per-analyte signed bias, satisfactory rate, open actions and overdue results (schema v129)

## [1.31.0] - 2023-12-26

### Added

- Receival days state crush-pad capacity and hourly clear rate before bookings open; a day cannot be booked past capacity and a slot cannot hold more than the line clears, so overbooking is refused at booking time
- Loads move booked to arrived to weighed to tipped (cancellation with reason frees capacity), arrival and tipping timestamped so queue delay is measured per load and long delays flagged
- Weighbridge is gross and tare with net by subtraction and matter-other-than-grapes dockage, so payable tonnes stay distinct from arrived tonnes; expected-versus-actual variance is kept per load
- Season report totals net and payable tonnes, average queue delay, long-delay loads and forecast error by block (schema v128)

## [1.30.0] - 2023-12-26

### Added

- Packaging specs bill every component per bottle-equivalent (bottle, closure, label, capsule, case, divider, tape, pallet wrap) by material, weight and recycled content; components freeze once a spec is active and activation requires a bottle
- EPR fee rates are market/year/material data with recycled-content modulation: bonus at the threshold, malus below a quarter recycled, exact integer fee arithmetic
- Declarations place units on a market for a period with per-material weight and fee lines snapshotted at filing, overlapping declarations for the same spec and market refused, draft to submitted to paid
- Lightweighting comparison prices two same-format specs side by side; report totals kilograms and fees by market and flags active specs a market has no rate for (schema v127)

## [1.29.0] - 2023-12-26

### Added

- Block renewal planning: staged grub/fallow/plant/crop programme with enforced fallow, planned versus actual capital ledger by stage, renew-versus-keep appraisal with yield ramp and payback year, approval gate requiring a ledger and an override reason when renewal never pays back inside the horizon, non-skippable execution stages (schema v126)

## [1.28.0] - 2023-12-26

### Added

- Bottle provenance: serials issued per bottle, custody transfers only from the recorded holder, storage attestations with temperature flags, per-feature authenticity checks (capsule, label, glass, fill, cork, etching) where a fail disputes and freezes the bottle, verification from three passed features, counterfeit resolution retiring the serial forever (schema v125)

## [1.27.0] - 2023-12-26

### Added

- Residue testing against dated market MRLs: limits in force on the sample date, lab samples with lifecycle, per-analyte results with LOD/LOQ, per-market pass/fail/inconclusive verdicts (not-detected only passes when the lab could have seen a breach), failure and uncovered-result reporting (schema v124)
- Fixed two energy test expectations to the documented half-up percent rounding (56.25% reads 56.3)

## [1.26.0] - 2023-12-26

### Added

- Allocation offers divide a short vintage fairly: one wine and vintage in one format, bottles available, price, a per-member cap, a request window and a claim window, moving draft to open to closed to fulfilled
- Requests come from active customers, one live request each, naming a tier -- collector weight three, reserve two, classic one -- and allocation shares the bottles in proportion to weight, capped by request and cap, largest-remainder rounding with request order breaking ties, so every bottle is accounted for
- An allocation is a claim with a deadline: payment in full inside the claim window, then fulfilment; expired or declined bottles return to the pool and a reallocation tops up the waitlist in the same weighted order; schema v123: allocation_offers, allocation_requests and allocation_payments

## [1.25.0] - 2023-12-26

### Added

- Label designs are drafted per wine, vintage and market (EU, UK, US, CA, AU, JP, domestic) with declared and measured alcohol, net contents, allergens, total SO2 and the elements each market demands; drafts may be incomplete, submission may not
- Submission runs the market checklist: declared alcohol inside that market's tolerance of the measured value (the US band widens above 14%), a lawful nominal quantity for the market, sulfites declared whenever total SO2 passes 10 mg/L, and every required element present, e-label QR included for the EU
- Designs move draft to in-review to approved or rejected, the rejection reason kept for the fix; a revision supersedes the approved design only when the new version is itself approved, retiring refuses stranded printed labels, and print runs with use/waste draws keep exact label stock; schema v122: label_designs, label_prints and label_draws

## [1.24.0] - 2023-12-26

### Added

- Library wine holdings keep the estate's aged bottles exact: one wine, vintage and format laid down with a release-not-before date and a per-bottle estimate, the vintage never postdating the laying down
- Inspections set their own calendar -- sound earns twelve months, watch six, re-cork-due none -- from ullage and seepage bands; condemned bottles leave the count at once and a re-cork-due holding cannot be released until a fresh inspection clears it
- Releases before the release date or more than a fifth under the estimate need a recorded override; revaluation and withdrawal carry reasons, appreciation is arithmetic; schema v121: library_holdings, library_inspections and library_releases

## [1.23.0] - 2023-12-26

### Added

- Cooperage work orders send an empty barrel to a cooper under a quote: re-toasting (naming a different toast), re-coopering, head and hoop replacement, leak repair and shaving, with one open order per barrel and filled or retired barrels refused
- Money is staged -- quote, approved ceiling at most 50% over the quote, actual charge on return, an actual over the ceiling needing a recorded override -- and payment is a ledger against the actual, closing only when the barrel is home and the balance is zero
- The barrel record moves with the order: shipping puts it in repair, return brings it back empty_dirty or empty_clean when sanitised, a re-toast rewrites its toast level; promised turnaround, late flags and warranty are counted; schema v120: cooperage_orders and cooperage_payments

## [1.22.0] - 2023-12-26

### Added

- Pallet hire contracts per supplier and pallet type: daily hire rate, issue fee, free days, loss and damage charges, with damage never priced above loss
- Issues, returns, losses and damage are counted movements that can never pass the balance on site; hire accrues FIFO by pallet-day, each return matched against the oldest issue still out, free days allowed per pallet
- Settlement is ledger arithmetic -- chargeable pallet-days at the daily rate plus issue fees and loss/damage charges minus earlier settlements -- and a settlement that does not match is refused; batches held over 90 days flag; schema v119: pallet_contracts, pallet_movements and pallet_settlements

## [1.21.0] - 2023-12-26

### Added

- Customer and order list paths price exposure, totals, lines and invoices in grouped queries instead of per-row loops, with list views proven identical to the one-at-a-time shows
- The duplicated one-decimal, two-decimal and cellar-temperature field parsers live once in common.py (deci_field, centi_field, deci_temp_field) across seventeen modules
- Percentages and harvest yield ratios round half-up in exact integer arithmetic, so the no-binary-floats claim holds for display values too
- A tag-triggered release workflow builds the sdist and wheel, smoke-tests the wheel in a clean venv and attaches both to a GitHub release; the setuptools build backend is pinned exactly

## [1.20.0] - 2023-12-26

### Added

- Deposit-return schemes run per market and material: deposit band, statutory return-rate target, handling fee per return and admin fee per placement; placements and returns are counted, deposits collected stay a liability until refund or surrender, and returns can never pass placements
- The return rate is judged on placements whose 24-month redemption window has closed, with the shortfall in containers; operator settlement is ledger arithmetic -- handling earned minus admin owed minus unredeemed deposits surrendered -- and a settlement that does not match is refused; schema v118: deposit_schemes, deposit_movements and deposit_settlements

## [1.19.0] - 2023-12-26

### Added

- Closure lots arrive into quarantine and are judged by a fixed acceptance-sampling plan keyed to lot size: sample size and critical/major/minor accept numbers, with undersampling refused outright
- Cork kinds answer for releasable TCA against a 1.5 ppt ceiling and moisture inside its band, screwcaps for application torque; only accepted lots feed bottling draws, draws cannot overdraw, and a taint recall freezes the remainder with supplier claims bounded by lot value and a 180-day window; schema v117: closure_lots, closure_inspections and closure_draws

## [1.18.0] - 2023-12-26

### Added

- Cold-chain shipments ship under a wine-class contract: temperature band, freeze floor, heat ceiling and an excursion budget in degree-hours; logger readings are integrated against the clock with gaps credited at most four intervals, coverage measured against the promised readings, and mean kinetic temperature summarising the thermal history
- Disposition is earned: acceptance needs the excursion inside budget, no hard-limit breach and 80% logger coverage or a recorded override; quarantine holds wine for a sensory recheck that releases or rejects it; carrier claims are bounded by declared value and a thirty-day window, settlements by the claim; schema v116: coldchain_shipments and coldchain_readings

## [1.17.0] - 2023-12-26

### Added

- Grant applications run under a programme contract -- restructuring, sustainability, export promotion, innovation or rural development -- each capping the intervention rate and the grant ceiling and naming the cost categories it pays for; ineligible budget lines are refused outright
- Submission is arithmetic: budget lines required, a minimum eligible budget, the amount requested no more than the rate on that budget, and the programme deadline; approval cannot exceed the request and sets the completion deadline
- Spend is eligible only inside the approval window, against a budgeted category, evidenced by an invoice reference used once; claims draw the rate on eligible spend capped per budget line and not yet claimed, bounded by the approved amount; a final claim needs the project delivered and starts the retention clock, payments settle oldest claim first, and clawback is recorded against what was actually paid; schema v115: grant_applications, grant_budget_lines, grant_spend and grant_claims

## [1.16.0] - 2023-12-26

### Added

- Kombucha lots pitch a SCOBY into sweet tea under a soft (<= 0.5%) or hard claim: plain-leaf tea only, starter share and acidity checked so the batch pitches below pH 4.2, headspace for the pellicle, and effective sugar computed after starter dilution
- First-ferment readings are judged against the last one -- pH, acidity, sugar and alcohol reversals need a recorded override; flavouring waits for safe acidity (pH <= 3.5, no override), then blends volume-weighted with the pellicle's fate recorded
- Stabilisation (pasteurisation units, sterile-filter pore, sorbate ceiling) decides what may carbonate: second ferment is priming-sugar arithmetic predicting CO2 and alcohol against package and claim caps, neither waivable; schema v114: kombucha_lots and kombucha_events

## [1.15.0] - 2023-12-25

### Added

- Dealcoholisation runs strip a finished lot by reverse osmosis, vacuum distillation or spinning cone against the claim the bottle will carry: alcohol-free, low-alcohol, reduced-alcohol or partial bands checked at registration
- Each pass records alcohol, volume and the stream taken off; alcohol must fall within the method's per-pass ceiling, volume loss is capped per pass and in total, and the stream must account for the wine that left
- Finishing closes the arithmetic: achieved alcohol within 0.20 points of the last pass and label alcohol within 0.50 of achieved, neither waivable by override; permeate disposition and aroma recovery recorded; schema v113: dealcohol_runs and dealcohol_passes

## [1.14.0] - 2023-12-25

### Added

- Sake lots brew against a polishing-grade contract: seimaibuai must sit in the daiginjo, ginjo, honjozo, junmai or futsu band, junmai forbids added alcohol and aruten grades cap it at a tenth of the rice weight
- The moromi is built by sandan shikomi: moto share, koji ratio and kyusui water ratio checked at start, hatsuzoe, nakazoe and tomezoe additions in order with the odori rest, summing to the declared rice
- Pressing splits sake from kasu at a predicted yield, warimizu dilution conserves alcohol by arithmetic, and finishing checks sake meter value and acidity against the style band; schema v112: sake_lots and sake_events

## [1.13.0] - 2023-12-25

### Added

- Cider and perry lots press juice against a fruit-class contract: measured tannin and acidity must sit in the bittersweet, bittersharp, sharp or sweet band the blend claims, and potential alcohol is derived from Brix
- Keeving starves the yeast on purpose with a declared retained sugar checked against the style band, chaptalisation is capped and its dissolved volume accounted, malolactic conversion lowers acidity at the known exchange rate
- Carbonation is priming-sugar arithmetic against the declared still, petillant or sparkling class, and a sorbate-stabilised cider cannot bottle-condition; schema v111: cider_lots and cider_events

## [1.12.0] - 2023-12-25

### Added

- Mead lots pitch honey and water and derive the must from the two weighed inputs: honey volume from its density, sugar concentration, potential alcohol and the nitrogen target the ferment will need
- Yeast alcohol tolerance decides sweetness before pitching: predicted residual sugar must fit the style band, nutrient additions belong in the first third of sugar depletion, and backsweetening is a stabilised, once-only event checked against the band
- Schema v110: mead_lots and mead_events; WAL synchronous=NORMAL so fresh databases migrate without an fsync per migration

## [1.11.0] - 2023-12-25

### Added

- Cold soak lots hold crushed must in the cold band for a declared purpose (colour, aroma, texture), each with its own soak calendar
- Molecular SO2 derived from free SO2 and pH is banded at crush, anthocyanin gain and warm readings watched, warming into the inoculation band required before pitching
- Schema v109: coldsoak_lots and coldsoak_events; handover requires Brix actually falling

## [1.10.0] - 2023-12-25

### Added

- Madeira lots ferment to a style residual-sugar contract (sercial, verdelho, boal, malvasia) and fortify with grape spirit, the volume-weighted alcohol and the sugar-consumed account checked before the spirit is accepted
- Estufagem heating at 45-50 C for ninety days or canteiro warm-loft ageing, phase temperature readings, two years from fortification, angel's-share evaporation allowance by route and years
- Schema v108: madeira_lots and madeira_events with phase readings

## [1.9.0] - 2023-12-25

### Added

- Amaro, botanicals macerated in spirit and sweetened to style (schema v107): aperitivo, digestivo, fernet and alpino each banding finished alcohol, sugar, maceration calendar and bitterness floor, base spirit required stronger than the style may finish, readings flagging falling bitterness and hot cellars, sweetening once with dilution arithmetic landing in band before acceptance, finishing judged against rest, bands, the dilution prediction and the volume account

## [1.8.0] - 2023-12-25

### Added

- Vin santo, dried grapes sealed in caratelli on the madre (schema v106): style following the fruit (bianco white, occhio di pernice red), caratello size banded, drying weight-loss and harvest Brix bands with dried Brix predicted from conserved sugar, pressing judged against drying calendar, press yield and madre share, readings flagging topped ullage and acetic barrels, finishing judged against sealed years per style, alcohol, residual sugar, volatile acidity and the evaporation model

## [1.7.0] - 2023-12-25

### Added

- Saba, grape must cooked down to syrup (schema v105): starting and target Brix bands, colour following the fruit, reduction predicted from conserved sugar and ratio banded, simmer readings flagging scorch, Brix regressions and volume rises, finishing judged against cook hours, target Brix, predicted volume and a near-zero volatile-acidity ceiling

## [1.6.0] - 2023-12-25

### Added

- Verjus, the acid juice of deliberately unripe grapes (schema v104): harvest Brix ceiling with an acidity floor and pH band, colour following the fruit, press yield banded in litres per tonne, settling calendar, pasteurisation as a temperature-and-hold event refused before settling is earned or twice, readings flagging fading acid, rising pH and hot cellars, finishing judged against calendar, pasteurisation, final acidity, pH and Brix bands, a near-zero volatile-acidity ceiling and the pressed volume

## [1.5.0] - 2023-12-25

### Added

- Piquette, the second drink from rehydrated pomace (schema v103): pomace colour following the fruit (red from red, white from white, rose from either), water-to-pomace ratio banded, predicted alcohol derived from rehydration Brix and held to the low 3.5-9.5% band, maceration calendar with both ends, readings flagging Brix rises, acetic and hot cellars, finishing judged against calendar, band, drift from prediction, dryness and volatile-acidity ceilings and the liquid the water and pomace could ever yield

## [1.4.0] - 2023-12-25

### Added

- Mistelle, must muted with spirit (schema v102): pineau with cognac, floc with armagnac and ratafia with marc or grape spirit, spirit pairing enforced, must Brix and spirit-strength floors, blend arithmetic derived at mutage (predicted alcohol and residual sugar inside style bands, spirit share banded so the must cannot ferment and the spirit cannot dominate), ageing calendars per style, readings flagging acetic and hot cellars, finishing judged against calendar, style bands and drift from the day-one prediction

## [1.3.0] - 2023-12-25

### Added

- Botrytis and late-harvest sweet wine (schema v101): white lots hanging for late harvest, noble rot or selection of noble grains with style Brix floors refused at registration, infection readings telling noble from grey rot with salvage flags and Brix-fall counts, selective picking passes with noble-coverage floors (late harvest the mirror ceiling) and minimum tries per style, pressing gated on press Brix and shrivelled-fruit yield ceilings, finishing closing the sugar account between press Brix, fermented alcohol and residual sugar

## [1.2.0] - 2023-12-25

### Added

- Biological ageing under flor (schema v100): white lots in barrel/cask with style ullage refused brim-full, fino/manzanilla 24-month and vin jaune 75-month calendars, veil readings with broken-veil and acetic flags and manzanilla humidity floor, topping rules that part by style (vin jaune never topped without giving up the name), finishing judged on calendar, acetaldehyde and volatile-acidity bands, alcohol band and evaporation sanity

## [1.1.0] - 2023-12-25

### Added

- Petillant naturel, the ancestral method (schema v99): lots fermenting in a vessel with a declared pressure style (gentle/classic/full) and a bottle rating recorded before filling, readings refusing Brix climbs, bottling gated on residual sugar because sugar is pressure (4 g/L per bar, 17 g/L per percent alcohol) with the bottle rating as a no-override ceiling and filling loss reconciled, aphrometer checks flagging leaks and overpressure, optional disgorging with dosage refused as traditional-method clothes, finishing closing the sugar-alcohol arithmetic with sediment declared on undisgorged wine

## [1.0.0] - 2023-12-25

### Added

- Skin-contact and orange wine (schema v98): white-only lots on a block in a real vessel with must-bulk fit, style contact-day bands (textured/amber/orange/extended) declared up front, cap work with dry-cap risk flags, readings refusing Brix climbs with hot/cold extraction counts, pressing gated on the style band with a 0.78 L/kg yield ceiling, finishing judged on colour and tannin bands, Brix-potential alcohol closure, dry ceiling and a natural claim checked against recorded SO2

## [0.99.0] - 2023-12-25

### Added

- Quality fixes from the 0.98 grade (no schema change): the duplicated private helpers the grade flagged -- int_scalar, by_code, int_field, deci_pct and the keyword insert -- now live once in common.py with identifier validation, imported by fortified, pomace, sanitation, distribution, energy, lees and canopy; faults keeps its own insert because its contract (caller SQL plus typed conflict mapping) genuinely differs
- Batched the three N+1 read paths the grade flagged: vessel list fetches occupants in one query, harvest yield carries producing vine counts as a grouped join, and invoice list/summary fetch payments once and derive paid totals from the listed payments -- behaviour identical, proven by equivalence tests against the single-row views

## [0.98.0] - 2023-12-25

### Added

- Icewine (schema v97): lots registered hanging on a block with netting and a target must Brix refused below the 35 Brix icewine floor, hanging readings refusing Brix falls and deriving freeze-thaw cycles and unnetted bird-loss risk, picking gated on fruit frozen at or below -8 C with no override and hanging loss derived, pressing still frozen at or below -7 C with yield ceiling 0.35 L/kg and sugar-acid ratio derived, finishing checked against the name floor, 8-13% alcohol band, sweet residual floor and sugar-consumed fermentation arithmetic

## [0.97.0] - 2023-12-25

### Added

- Carbonic maceration and whole-cluster work (schema v96): sealed tanks by kind with CO2-inlet honesty for full carbonic, batches stating method-true whole-bunch bands (full 90-100%, semi 50-89% with its crushed bottom layer, whole-cluster with stem share), tank occupancy derived at 1.6 L/kg of whole bunches, sealed-phase readings refusing integrity/Brix rebounds with stall, cooking and oxidation-risk flags, press gated on minimum sealed days and the anaerobic blanket with yield ceiling 0.75 L/kg, finishing judged against Brix potential alcohol, dry-sugar ceiling and malic degradation

## [0.96.0] - 2023-12-25

### Added

- Wine vinegar (schema v95): acetators with kind-true aeration rules and derived occupancy, mother cultures with generation limits and viability, batches whose target acidity is refused past the theoretical ceiling from starting ABV or below the 4 g/100mL vinegar floor, acidity readings refusing falls, conversion efficiency and over-oxidation risk derived, infusions only after acetification, ageing minimums by kind, bottling dilution arithmetic with the floor enforced

## [0.95.0] - 2023-12-25

### Added

- Vermouth and aromatised wine (schema v94): botanical catalogue with roles, dose caps and thujone estimates; recipes refused without Artemisia, style as a sugar band, ABV window 14.5-22%; batches macerating by method with minimum days, fortification spirit volume derived to target ABV accounting for sweetener already in, 75% base-wine share enforced, derived sugar judged against the style band, resting minimums and a bottling gate on earning the vermouth name

## [0.94.0] - 2023-12-25

### Added

- Appassimento grape drying (schema v93): drying rooms with kind-true ventilation rules and derived occupancy, lots laid down per target style with day/loss windows, sugar-conservation Brix prediction refusing unreachable targets, weighings with gain refusal and mould bands, sorted-out kept apart from water loss, turn-due flags, press gates on days/loss/mould/weighings with derived yield and Brix variance

## [0.93.0] - 2023-12-25

### Added

- Fining and cellar additions (schema v92): agent catalogue with category/allergen/purpose compatibility, bench-trial dose ladders deriving the recommended dose, additions planned/applied/racked with dose-cap and bench-deviation override gates, one un-racked fining per lot, powder-fining preparation and settling rules, derived lot labelling allergens and spend
- Fixed rack-off override merging so an empty prior override stays empty

## [0.92.0] - 2023-12-25

### Added

- Irrigation zones with method-true specification: emitter methods state emitter flow and emitters per vine, sprinkler and furrow state application rate, wetted fraction ranges per method, one active zone per block and method, retired zones terminal
- Water-status readings by soil probe and plant measure with documented stress bands; duplicates refused, voids free the slot
- Irrigation events planned by target depth or duration with the other derived from the zone rate; purpose rules for frost coverage, fertigation product, regulated-deficit evidence and establishment vines
- Metered completion checked against hydraulic expectation; variance beyond 20 percent needs a recorded override and stays flagged
- Derived per-block irrigation state and recommendation, season report across blocks with stressed and overdue lists (schema v91)

## [0.91.0] - 2023-12-25

### Added

- Filter media catalogue by kind with pore-size honesty: depth media may not invent a pore size, sheet and membrane media must state theirs, and only sterile-grade (<=0.45 micron) membrane or lenticular media may be planned for sterile bottling or microbial stabilisation
- Filterability tests derive plugging ratio, verdict and recommended prefiltration; a severe wine sent straight at a sterile membrane needs a recorded override
- Filtration runs planned -> running -> completed with turbidity, differential pressure, flux, throughput, clarity band and cost per litre derived; sterile completion requires a passed integrity test and the recorded loss really leaves the lot
- Derived per-lot filtration state: latest clarity, sterile status postdating later handling, or never_filtered; one live run per lot (schema v90)

## [0.90.0] - 2023-12-25

### Added

- Wholesale distribution (`distribution`, distinct from customer sales orders and parcel shipping): distributors with home territory and lifecycle; agreements stating territory, exclusivity, term, margin, discount, minimum annual cases and two ascending rebate tiers, margin plus discount capped at sixty percent and exclusivity without a minimum refused. (schema v89)
- Exclusivity enforced at activation against overlapping active agreements in the same territory (case/whitespace folded); lifecycle draft -> active -> suspended with expired/terminated exits releasing planned shipment reservations.
- Shipments drawing finished stock exactly as sales do -- planning reserves cases, shipping draws them down, cancelling releases -- priced from list price less agreement discount in integer cents inside the agreement term; depletion reports capped by delivered cases deriving sell-through and stock at distributor; rebates earned once per agreement-year at the delivered-case tier, approved then paid with a reference; `distribution report` with expiring agreements, shipped vs depleted vs at-distributor, minimum attainment and rebate liability.

## [0.89.0] - 2023-12-25

### Added

- Winery energy book (`energy`, distinct from carbon accounting and machinery maintenance): generation assets -- solar, battery, generator, grid, wind, hydro -- each stating only the capacities its kind has (battery storage and charge/discharge limits, generator fuel), with maintenance and retirement lifecycle. (schema v88)
- Grid tariffs with base and tier rates in deci-cents per kWh, export rate and demand charge; period meter readings enforcing export <= generation + discharge and supply/demand balance within 10% or an override, no overlapping live periods, deriving self-sufficiency, self-consumption, tier-split import cost, export credit, demand charge, net cost and saving against all-grid.
- Load allocations (refrigeration, fermentation cooling, cellar HVAC, pumps, lighting, office, vineyard) capped by the consumption they explain; battery cycles deriving round-trip efficiency (never over 100%) with state-of-charge movement checked against capacity and equivalent full cycles; generator runs deriving kWh per litre under the nameplate rating; `energy report` with load mix, refrigeration share, battery efficiency and generator fuel by reason.

## [0.88.0] - 2023-12-25

### Added

- Sur-lie ageing and batonnage (`lees`, distinct from ageing programmes and cellar transfers): lees programmes per lot -- fine or gross lees, five style targets each with its own stirring interval and minimum/target months, gross lees past three months and barrel styles in tanks refused, one live programme per lot. (schema v87)
- Stirring (batonnage) events with method/vessel compatibility, duration windows, aroma notes required for reductive findings, schedule derivation with overdue days and late-gap flags; chemistry assessments deriving months on lees, autolysis stage and a reductive-risk verdict from neglect, SO2, temperature, lees kind and score.
- Partial and final rackings with recovered/loss accounting against the lot, minimum-months and unaccounted-volume overrides, destination vessel capacity and occupancy checks, lot volume and vessel status following the move; `lees kinds` and `lees report` with overdue stirrings, reductive risk list, months distribution and total lees loss.

## [0.87.0] - 2023-12-25

### Added

- Yeast and fermentation nutrition (`yeast`, the yeast book, distinct from the fermentation module's vital-sign readings and generic additions): a strain catalogue -- species, form, temperature range, alcohol tolerance, nitrogen demand class, SO2 tolerance, killer factor, dose range, flocculation -- enforcing biology (non-Saccharomyces species top out at 10% alcohol tolerance, ranges must be ranges), with retirement that blocks pitching. (schema v86)
- Inoculations tie strain to lot by kind (cultured, wild, pied de cuve) and role (primary, sequential, restart): wild ferments state no strain or dose, cultured doses sit inside the strain's range or carry an override, total grams derive from lot volume, and the sequential co-ferment pattern is enforced (non-Saccharomyces primary first, Saccharomyces to finish). State machine planned -> rehydrated -> inoculated -> established with failed/cancelled exits; rehydration records its physics (water 35-42 C, 10-30 minutes, protectant required into a cold must) and only active dry yeast takes the step; pitching checks must temperature and SO2 against the strain's limits; establishment requires Brix actually falling.
- YAN assessments measure must nitrogen against its sugar: required YAN derives from Brix and nitrogen demand class (roughly 11 mg/L per degree Brix for medium demand, scaled 0.8/1.0/1.25, capped 400) with deficient/marginal/adequate/excess verdict and deficit, demand defaulting from the lot's live inoculation strain. Nutrient additions derive YAN contribution from each product's nitrogen fraction (DAP about 2.1 mg/L per g/hL, organic products far less, yeast hulls none), cumulative inorganic salts are capped at the 96 g/hL legal limit, inorganic nitrogen pitched late or past two-thirds sugar depletion is refused without an override, and cumulative feeding past 150% of the assessed deficit flags overfeed.
- Stuck-ferment interventions run diagnosed -> treating -> restarted -> resolved (abandonment recorded): a diagnosis needs real residual sugar, treating a toxic ferment requires a yeast-hull detox dose, restarting requires a Saccharomyces strain clearing current alcohol by two points and a pied de cuve of 5-10% of the lot, resolving requires residual sugar at or under 4 g/L or an override admitting the wine stays sweet. `yeast lot` shows one lot's inoculations, assessments, additions and feeding state; `yeast kinds` states species caps, YAN factors and protocols; `yeast report` totals strains, inoculations, fermenting lots with no inoculation record, YAN verdicts and deficit, additions by product, overfed lots, and interventions by cause and outcome with restart success rate.

## [0.86.0] - 2023-12-25

### Added

- Canopy management (`canopy`, the measured canopy book, distinct from fieldwork's work log and vigor's spatial index maps): canopy assessments per block, date and growth stage -- shoots per vine, leaf layer number, interior leaves and clusters, fruit exposure, canopy height and width, gaps, clusters per shoot -- by point quadrat, ceptometer, visual estimate or destructive sampling, each method with a minimum vine sample, dormant assessments refused, exposed plus interior clusters capped at 100%. Density band (sparse/open/balanced/dense/overgrown), exposure band (shaded/partial/good/full), a 0-100 balance score with documented deductions, sunburn-risk flag past 85% exposure from veraison, and shoots per metre of row plus exposed canopy surface per hectare derived from the producing planting's spacing. One live assessment per block and date; voiding frees the slot but never from under a pass that leans on it. (schema v85)
- Canopy passes -- shoot thinning, leaf removal, hedging, crop thinning, shoot positioning -- each with its own phenology window, target metric (shoots per vine, fruit exposure percent, canopy height, clusters per shoot, maximum gaps) and method rules (crop thinning and shoot thinning are hand work). Leaf removal states a side, and stripping the west side at veraison needs a recorded override against sunburn. A pass may lean on a basis assessment (same block, live, within 45 days) and then the target must improve on the assessed value; area is capped by the block, estimated cost derives from crew-hours times labour rate, and past $2,500 the approver must differ from the planner. One live pass per block and kind.
- Pass state machine planned -> approved -> in_progress -> completed (cancellation from any live state): starting states the actual growth stage, which must sit inside the kind's window or carry an override; completing states actual hours, derives actual cost from the rate when not stated, and may link a post-pass assessment from the same block taken no earlier than the start, from which attainment derives met or missed against the target with the signed delta -- or honestly unverified when no post assessment exists.
- `canopy block` shows one block's latest assessment, live passes and whether it needs attention; `canopy kinds` states bands, windows, targets and methods; `canopy report` totals assessments by density and exposure band with average balance score, sunburn-risk assessments, blocks dense, overgrown or shaded with no live pass, passes by kind and status with actual cost and cost per hectare, attainment met/missed/unverified, overdue planned passes and total labour hours.

## [0.85.0] - 2023-12-25

### Added

- Precision viticulture (`vigor`, the spatial book: where in a block the canopy is strong or weak, distinct from crop yield forecasts and from treatment trials): vigor scans per block, date and vegetation index -- NDVI, NDRE and EVI in milli-units, leaf area index in centi-units -- stating mean, minimum and maximum (min <= mean <= max enforced) plus coefficient of variation deriving a uniformity band (uniform under 10%, moderate under 20%, variable under 35%, highly variable beyond) and a vigor class (weak/moderate/strong/excessive) against per-index thresholds, because 0.45 is a strong NDRE and a weak NDVI. Satellite and drone scans state cloud cover, proximal sensors and manual surveys may not, a satellite scene over 30% cloud is refused without a recorded override, dormant scans are refused outright, one live scan per block, date and index, voiding frees the slot. (schema v84)
- Management zones carve a scan into low, medium and high vigor ground: a zone's share of the block and mean index must sit inside the scan's own min..max and in the right order against its siblings, live shares may not exceed 100%, one live zone per class per scan, and a scan is fully zoned only at exactly 100% -- 97% zoned means 3% of the block gets no instruction. Zone area derives from block area times share; an optional estimated yield per hectare lets the harvest plan rank zones.
- Variable-rate prescriptions turn a fully zoned scan (all three classes, shares summing to 100%) into per-zone rates for nitrogen, potassium, irrigation, compost, cover-crop seed or leaf-removal intensity, each with its own unit and cap. Direction is the agronomy: compensatory inputs feed weak ground more (rates non-increasing with vigor), leaf removal is taken hardest where the canopy is densest (non-decreasing), and equal rates everywhere are refused as a flat rate in disguise. The planned total derives from rate times zone area; past a per-kind threshold the approver must differ from the planner, applying records the actual total and derives variance flagged beyond 15%, one live prescription per scan and input kind, applied and cancelled terminal.
- `vigor harvest-plan` ranks a scan's zones by mean index ascending as the suggested pick order -- low-vigor ground ripens first -- with zone area, estimated yield and expected tonnes; `vigor kinds` states index bands, input caps and direction rules; `vigor report` totals scans by source, index, uniformity and vigor class, fully zoned against partial, prescriptions by status and input kind with planned against applied quantities and variance flags, blocks never scanned, blocks whose latest scan is highly variable and still needs zoning, and the latest scan of every block.

## [0.84.0] - 2023-12-25

### Added

- Frost protection management (`frostguard`, distinct from the weather module's frost alerts): protection assets -- wind machines, heaters, sprinklers, candles, foggers and helicopter service -- registered against a block with coverage area capped by the block, per-kind rules (wind machines need at least 2.00 ha to be worthwhile, sprinklers must state an application rate and other kinds refuse one, fuel whitelisted per kind, rated temperature-lift caps), service intervals deriving ok/due_soon/overdue status, servicing records and terminal retirement. (schema v83)
- Frost events per block and night with forecast and actual minima, dew point, inversion strength, minutes below zero and growth stage; severity (none/mild/moderate/severe/critical) is derived against stage critical temperatures (budburst -2.2 C, shoot -1.7 C, flowering -1.1 C, fruit set -0.6 C), one live event per block-night, future events and inconsistent readings refused, closing requires the actuals, void refused once runs or damage exist.
- Protection runs tie an asset to an event on the same block with clock times across midnight, overlap refusal per asset and retired assets refused; wind machines and helicopters require a recorded inversion of at least 0.5 C or an override, sprinkler application rate must meet the table for the night's minimum (2.0-4.5 mm/h) and stopping at or below 0 C needs an override, burning kinds record fuel, sprinkler water is derived from rate, duration and coverage, and measured lift derives effectiveness against the asset's rating.
- Bud-damage assessments after an event derive damage percentage and band from buds sampled and damaged, estimated yield loss may not exceed damage, and a newer assessment supersedes the old with history kept; `frostguard report` totals severity counts, flags unprotected severe and critical events, cost and cost per protected hectare-event, fuel and water use, average effectiveness by asset kind, damage bands, protected-versus-unprotected average damage and service-overdue assets.

## [0.83.0] - 2023-12-25

### Added

- Microbial stability management: lab tests per lot and organism (Brettanomyces, Acetobacter, Lactobacillus, Pediococcus, Oenococcus, Saccharomyces, Zygosaccharomyces) by PCR, culture plate, microscopy or ATP swab, with count/qualitative agreement rules and derived not_detected/low/established/spoilage_risk verdicts from per-organism count bands -- fermenting Saccharomyces capped at low as the workforce, any Zygosaccharomyces detection established. (schema v82)
- Auditable verdict escalations: residual sugar with a refermentation yeast, combined Brett volatile phenols at the 400 ug/L sensory threshold flagging phenolic taint whatever the count says, and acetic acid alongside detected Acetobacter; bottled lots only in bottled_check context, archived lots refused, duplicate refusal and void-with-reason re-derivation.
- Treatments in seven kinds with their own rules: sterile filtration pore-size lines (0.45 um yeast, 0.65 um bacteria), chitosan Brett focus and cap, DMDC hard-capped at 200 mg/L and ready lots only, lysozyme for lactic bacteria only, SO2 shock deriving molecular SO2 against the 0.5 mg/L protective floor, heat flash and UV working windows, blind-treatment override gate and second approver for spoilage-risk baselines.
- Treatment completion may cite the verifying retest, deriving log10 count reduction (to the 1 cfu/mL detection floor) and cleared-or-not, leaving the organism treated-unverified until a retest; `microbial treatments`, `microbial lot` and `microbial report` views give kind rules, worst-organism lot state, and spoilage/established/treated-unverified/unmeasured lots with overdue treatments and spend.

## [0.82.0] - 2023-12-25

### Added

- Phenolics and colour management: readings per lot, stage and method (spectrophotometry, HPLC, Folin-Ciocalteu, MCP tannin) deriving colour intensity (A420+A520+A620), hue, component shares and a pale/balanced/deep assessment against style bands, with tannin soft/balanced/harsh verdicts for red and fortified wines, browning and oxidation-suspect flags, polymeric-pigment colour stability, internal-contradiction refusal (tannin past total phenolics, anthocyanins with no A520), duplicate refusal and void-with-reason re-derivation. (schema v81)
- Fining treatments with eight agents (PVPP, casein, gelatin, egg white, isinglass, activated carbon, oenological tannin, gum arabic) each limited to the purposes it can serve, dosed in g/hL from lot volume under per-agent caps (override past cap, refusal past twice cap), with gates for carbon, tannin into white/sparkling, gelatin on red, stripping a pale lot or adding to a harsh one, allergen declaration for egg/casein, and a bench-trial plus second-approver gate on large doses.
- Treatment completion may cite the verifying re-reading, deriving achieved colour-intensity and tannin deltas against the baseline with a wrong-way variance flag, and leaves the lot treated-unverified until a later reading.
- `phenolics agents`, `phenolics lot` and `phenolics report` views: agent directions, purposes and caps; state, trend and spend per lot; states, volumes, pale/deep/browning/oxidation-suspect/unmeasured lots, overdue treatments and average intensity/hue/tannin across cellar lots.

## [0.81.0] - 2023-12-25

### Added

- Wine acid management: readings per lot, stage and method (titration, FTIR, enzymatic, HPLC, cash still) judged balanced/flat/sharp/conflicting from titratable acidity and pH together against style bands, with volatile-acidity verdicts against the legal ceiling (over-limit lots flagged blend-blocked), pH microbial-stability risk, malic-vs-TA sanity refusal, duplicate refusal and void-with-reason re-derivation. (schema v80)
- Acid adjustments with seven agents (tartaric, malic, citric, lactic; calcium carbonate, potassium bicarbonate, potassium tartrate) dosed by equivalent-weight effectiveness from a stated delta or target TA and lot volume, under per-agent caps, a bench-trial gate over 1.00 g/L, and override gates for out-of-window projections, extreme pH and VA-blocked lots; large adjustments need approval by someone other than the planner.
- Adjustment completion may cite the verifying re-reading, deriving achieved TA delta and a buffering variance flag, and leaves the lot adjusted-unverified until a later reading.
- `acidity agents`, `acidity lot` and `acidity report` views: agent effectiveness and caps; state, trend and spend per lot; states, volumes, flat/sharp/conflicting/blend-blocked/unmeasured lots, overdue adjustments and average TA/pH/VA across cellar lots.

## [0.80.0] - 2023-12-25

### Added

- Sulfur dioxide management: readings per lot, context and method (aeration-oxidation, Ripper, enzymatic, titration) judged unprotected/marginal/protected/excessive by derived molecular SO2 (`free / (1 + 10^(pH - 1.81))`), with bound SO2, free-for-protected and style total-ceiling headroom derived and void-with-reason re-derivation. (schema v79)
- SO2 additions in four forms -- potassium metabisulfite (57.6%), gas (100%), liquid solution (10% w/v, ml), effervescent tablets (whole 2 g, rounded up) -- dosed from a target increase or target free SO2 and lot volume, gated by override on already-excessive lots and on projected total SO2 past the style ceiling (200 red/fortified, 250 white/rose/sparkling, 300 dessert).
- Addition completion may cite the verifying reading, deriving actual free increase, binding loss and target-met, and leaves the lot treated-unverified until a later reading.
- `sulfur lot` and `sulfur report` views: state, trend, SO2 added and spend per lot; states, volumes, unprotected/marginal/excessive/over-ceiling/unmeasured lots, overdue additions and average binding loss across ageing/ready lots.

## [0.79.0] - 2023-12-25

### Added

- Dissolved oxygen management: point readings per lot and context (tank, barrel, racking, transfer, bottling) judged protected/watch/elevated/excessive against the 1.00 mg/L bottling ceiling, with percent saturation from the sample temperature and void-with-reason re-derivation. (schema v78)
- Oxygen pickup events for wine movements (racking, transfer, filtration, pumping, barrel topping, bottling), bracketed by before/after readings that must belong to the lot and actually bracket the date; pickup is derived and judged minimal/moderate/severe, and inert-gas protection must name its gas.
- Oxygen treatments (sparging, blanketing, headspace flush, vacuum degas, membrane contact) with gas rules, per-kind duration caps and a protected-lot override gate; completion may cite a verifying reading, deriving reduction and target-met, and leaves the lot treated-unverified until a later reading.
- `oxygen lot` and `oxygen report` views: state, trend, pickup totals and spend per lot; states, volumes, excessive/unmeasured lots, overdue treatments and average latest DO across ageing/ready lots.

### Changed

- Entity lookup by code-or-id is now one shared helper (`common.resolve_ref`) used by 103 call sites across the domain modules instead of a copy of the same query in each; behaviour is unchanged.

## [0.78.0] - 2023-12-25

### Added

- Protein stability tests: heat tests judged by turbidity rise (under 2 NTU stable, 2–5 borderline, over 5 unstable; sample held at 70 C+ for an hour or more) and TCA precipitation tests, with computed verdicts and void-with-reason re-derivation. (schema v77)
- Bentonite dose-ladder trials deriving the minimum effective dose as the recommendation; duplicate rungs refused, voiding re-derives the minimum.
- Fining treatments under per-agent dose caps, refusing below-minimum bentonite or red-lot bentonite without a recorded override; completion derives total agent and flags stripping risk over 1 g/L, leaving the lot treated-unverified until a retest.
- `protein lot` and `protein report` views: state, ladder and spend per lot; states, volumes, trialled-without-stable-dose lots, overdue finings and average bentonite dose across ageing/ready lots.

## [0.77.0] - 2023-12-25

### Added

- Winter pruning programmes: one plan per planting per season with system, target buds/vines and budget, dormant-window passes that auto-start the programme, cap final-prune vines at the target, and refuse tying down on spur systems or wound protection before any cutting pass.
- Vine-balance samples deriving buds-vs-target, buds per gram, Ravaz index and pruning-weight ratings with undersized-sample flags; completion is gated on final-pruned vines reaching the target unless an override reason is recorded.
- `pruning report` for completion, vines remaining, spend per pruned vine, latest-sample balance ratings and programmes behind after 1 February.

## [0.76.0] - 2023-12-25

### Added

- Tartrate stability: conductivity, cold and freeze tests with computed verdicts (3%/5% drop bands), void-with-reason and state re-derivation. (schema v75)
- Stabilisation treatments (cold, contact, CMC, metatartaric, mannoprotein, electrodialysis, ion exchange) with dose caps, temperature and volume rules; completion leaves the lot treated-unverified until a later test.
- `tartrate lot` and `tartrate report` views: stability by lot and across ageing/ready lots, overdue treatments, spend and cost per litre treated.

## [0.75.0] - 2023-12-25

### Added

- Berry maturity sampling: per-planting season ripeness targets (Brix defaulting to the variety's typical, `--replace` to move one) and berry samples with pH, acidity, berry weight, potential alcohol and sugar-acid ratio. (schema v74)
- Sugar loading and acid decline rates over the last 21 days of adequately sized samples (undersized draws flagged and excluded) predict the harvest date against target, with below/approaching/at-target/overripe status bands.
- Dehydration-suspected and stale-sample flags, plus a season report with status counts and approaching/at-target/overripe/stale lists.

## [0.74.0] - 2023-12-25

### Added

- Trunk disease surveys and remedial surgery (schema v73): baseline and follow-up surveys per planting for esca, eutypa, botryosphaeria, phomopsis, black foot, mixed or unknown disease, with mild/severe/dead/recovered counts held inside the vines inspected
- Incidence, mortality, 1/2/3-weighted severity index, risk rating banded on incidence and symptomatic vines projected across the whole planting; baselines cannot claim recovered vines and follow-ups require a completed treatment and cannot recover more than the previous survey found symptomatic
- Curettage, trunk renewal, sucker retraining and vine removal capped at the latest survey's symptomatic count (refused with no survey), preventive wound protection and biocontrol up to the whole planting; planting summary with incidence trend and cost per recovered vine, report ranking plantings by risk with untreated symptomatic vines and overdue treatments

## [0.73.0] - 2023-12-25

### Added

- Top-working variety conversion (schema v72): projects convert a planting to a different variety by chip bud, T-bud, cleft or whip-and-tongue; live projects may not target more vines than the planting holds
- Grafting operations stamp the project grafted and accumulate vines, capped at the target; sucker removal, training and re-grafting refuse to run before grafting
- Take assessments (takes/weak/dead inside vines checked) derive take rate, projected established vines, re-graft shortfall and cost per established vine
- Retraining gated on a 70% take rate and producing on the retraining season passing, overrides recorded; yield ramp 0/40/80/100% of mature per-vine yield; report lists re-graft projects, unassessed grafts and overdue operations

## [0.72.0] - 2023-12-25

### Added

- Tissue analysis (schema v71): petiole and leaf-blade samples per block and growth stage, with sample-size adequacy judged (50 petioles / 30 blades)
- One result per nutrient per sample in its own unit (percent macros, ppm micros), plausibility-capped so a ppm value typed as percent is refused
- Deficient/marginal/adequate/high/excessive ratings from sufficiency bands keyed by tissue and stage, with a plain recommendation per short nutrient and trend against the previous comparable sample
- Report: latest sample per block, every deficiency with its recommendation, inadequate and stale samples, unsampled blocks

## [0.71.0] - 2023-12-25

### Added

- Inter-row cover crops (schema v70): stands per block by purpose with live-area ceiling against the block, derived seed totals and cost per hectare
- Biomass assessments (ground cover, dry matter, legume and weed shares) deriving a nitrogen credit from legume biomass at 3.5% N, half available
- Establishment gated on 50% ground cover; termination needs method plus a final assessment or recorded override; failed stands reseed through operations
- Operations (mow, roll-crimp, graze, incorporate, spray-out, reseed) move the stand they are done to; report flags poor cover, weedy and unassessed stands, overdue operations and total nitrogen credit

## [0.70.0] - 2023-12-25

### Added

- Erosion features per block with derived channel volume and status lifecycle (schema v69)
- RUSLE assessments (A = R x K x LS x C x P) with published factor domains, risk bands and annual soil loss
- Remediation works with budgets, due dates and actuals; closing a feature requires completed work plus a tolerable reassessment, or a recorded override
- Erosion report: risk mix, estimated annual soil loss, unaddressed high-risk features, overdue works and spend

## [0.69.0] - 2023-12-25

### Added

- Trellis systems per block with derived wire length, posts per row, age and replacement-due dates (schema v68)
- Condition inspections with derived failure rates and sound/fair/poor/critical grades
- Planned repairs citing the inspection that found the work, with budgets, actuals and variance
- Trellis report: condition mix, overdue replacements, stale inspections, outstanding failures and repair spend

## [0.68.0] - 2023-12-25

### Added

- Vertebrate pest monitoring (schema v67): block transect observations by species with derived damage incidence and severity bands, estimated kilogram and money loss from expected yield and grape price, deterrent assets with service intervals and non-overlapping block deployments, observation cover detection, permit-gated lethal control actions, and a report with alerts, species totals, covered-vs-uncovered incidence, unprotected high-damage blocks and overdue deterrent service

## [0.67.0] - 2023-12-25

### Added

- Trade and press sample programme (schema v66): recipients by channel with annual bottle caps re-checked at approval and dispatch, 90-day same-wine duplicate guard with recorded repeat reasons, dispatch drawing loose bottles before breaking cases and never touching sales-reserved cases, frozen bottle/shipping cost, follow-up dates and outcomes (listed/ordered/reviewed with press scores/rejected/no response), blocked recipients, and a channel conversion and cost-per-conversion report with overdue follow-ups
- Shared draw_bottles helper in common.py now backs both show sample shipping and trade sample dispatch

## [0.66.0] - 2023-12-25

### Added

- Fortified wine production (schema v65): styles with alcohol/sugar ranges, minimum ageing and vessel rules; spirit lots drawn down by actual additions with insufficient stock refused.
- Fortification runs compute the spirit addition by Pearson square, record sugar at arrest, flag actual-vs-planned variance beyond tolerance, and require an override reason when resulting sugar sits outside the style range.
- Ageing with gauging-derived angel's share, flor checks and younger-wine feeding for fino styles, volume-weighted blending where a 10/20/30/40-year indication is claimable only when average age earns it, and release gates (minimum age, recent passing lab, alcohol/sugar in range, healthy flor) that clearance lists and release enforces.

## [0.65.0] - 2023-12-25

### Added

- Pomace and winery byproduct valorisation (schema v64): streams (marc, seeds, skins, lees, tartrate, stems) with expected yield per tonne crushed and storage limits; batches received against a crush reference with received-vs-expected tracking and derived spoilage that blocks processing.
- Processing runs under strict mass balance (output + loss <= input, residual derived) producing seed oil, compost, tartrate, spirit or feed with yield percentages and costs; batch status syncs from quantities through received/processing/processed/sold/disposed.
- FIFO sales of processed stock that skip spoiled perishable runs, contract-enforced price/minimum lot/coverage, payment ledger with overpayment refused and derived overdue; costed disposal of raw or processed material and a margin/spoilage-risk report.

## [0.64.0] - 2023-12-25

### Added

- Wine fault diagnosis and remediation (schema v63): a catalogue of faults with suspect/confirm/resolve thresholds on a primary marker; a case opens suspected and confirms only on one lab reading past the confirm threshold or two independent observers at suspect level or worse.
- Ordered remediation plans against confirmed cases: dosed treatments compute grams from mg/L x volume, legal caps refuse outright (copper at most 0.50 mg/L, one SO2 addition at most 50 mg/L), required steps cannot be skipped, and downgrade/destroy close the case as such, never as resolved.
- Re-test resolves only inside the resolve threshold, otherwise severity escalates; unresolved confirmed faults block bottling clearance (exit 1) while suspected cases warn only.

## [0.63.0] - 2023-12-25

### Added

- Cellar sanitation (schema v62): CIP plans with ordered steps (chemical, minimum concentration, contact minutes, temperature) and frequency per equipment type; assets bind to a plan and their due date derives from the last passed clean, so a failed attempt -- recorded with reasons, chemical still consumed -- never resets the clock.
- ATP/micro swab verification against plan thresholds: a failed or pending swab, a later failed attempt, or an overdue date flags the asset not cleared for use until a re-clean passes parameters and swab.
- Chemical stock drawn per received batch (expired or insufficient batches refused), costed pro-rata, with reorder reporting.

## [0.62.0] - 2023-12-24

### Added

- Custom-crush contract winemaking: clients, per-vintage contracts with tolerance ceilings, fruit intakes billed on accepted tonnes, billable operations, payments, and wine release gated on a settled balance (schema v61)

## [0.61.0] - 2023-12-24

### Added

- Keg fleet for wine on tap (schema v60): keg register with a dirty/cleaned/filled/at_customer/maintenance/lost/retired state machine, cleaning gated on method temperature and an ATP swab pass (failures booked, keg stays dirty), annual pressure-test gate on filling, fills deducting volume from ageing/ready lots only, dispatch deposit charges and return refunds less damage fees, lost-keg deposit forfeit and found recovery, and a report deriving deposit liability, turnaround, clean failure rate, overdue kegs and pressure tests due.

## [0.60.0] - 2023-12-24

### Added

- Solera fractional blending (schema v59): systems with contiguous scales (solera plus criaderas), age-weighted volume so average age is derived from mixing arithmetic and exact ageing between dated operations, sacas gated by maximum draw fraction and minimum rest with written overrides, rocios moving exactly one level down, sobretabla entering only at the top scale, merma loss booking, cellar checks (alcohol, volatile acidity, flor) with derived flags, and a report deriving turnover, steady-state average age and target-age compliance.

## [0.59.0] - 2023-12-24

### Added

- Smoke taint (schema v58): wildfire/hazard-reduction smoke events with a dated exposure window, daily per-block PM2.5 readings with a derived PM2.5-hours exposure index, guaiacol and 4-methylguaiacol lab samples with risk derived from estate thresholds, block decisions (accept/monitor/divert/reject) gated on evidence with written overrides for accepting high-risk fruit, event assessment blocked until every sampled block is decided, and costed mitigations (fruit washing, carbon fining, reverse osmosis, blending dilution, early harvest).

## [0.58.0] - 2023-12-24

### Added

- Biosecurity (schema v57): risk zones grouping blocks (one zone per block), quarantine entered with a reason and lifted only after a later clear inspection, hygiene stations with service intervals and overdue flags, a zone-entry log enforcing hygiene in high-risk/quarantined zones and washdown for off-estate machinery, pest inspections whose confirmed phylloxera finding quarantines the zone on the spot, plant-material consignments needing a phytosanitary certificate and serving quarantine before a clear-inspection release, and outbreak incidents with a reported/contained/monitoring/eradicated lifecycle.

## [0.57.0] - 2023-12-24

### Added

- Distillery (schema v56): stills with a maintenance/retired lifecycle, marc lots drawn down by run charges and spent at zero, aborted runs returning their charge, heads/hearts/tails cuts with a hearts-yield sanity cap, one spirit lot per run, proofing derived from alcohol conservation, sample/loss/bulk-sale draws, legal minimum bottling strength per spirit kind, and an excise report in litres of pure alcohol.

## [0.56.0] - 2023-12-24

### Added

- Carbon accounting (schema v54): scope 1/2/3 factor catalogue, inventory years that freeze on close with kg-per-bottle intensity, offset credits retired once against a closed footprint and never below net zero, gross-based reduction targets
- Apiary (schema v55): sites and hives, inspections with queenless detection, varroa threshold alerts cleared by treatment, treatment withholding blocking honey harvest, supers and queen events, winter-loss reporting

## [0.55.0] - 2023-12-24

### Added

- Shared helpers extracted to common.py: one on-date, audit-writer, refund-tier and ledger-sum implementation bound per module instead of copy-pasted bodies
- Operational logging on stderr (--log-level / CASKLY_LOG_LEVEL); env-backed --db/--actor defaults resolve per call under the cached parser
- CONTRIBUTING.md, SECURITY.md threat model, .env.example, Dockerfile and Dependabot; CI pip cache and coverage artifact
- Unit tests for the shared helpers and the scaled-integer value parsers

## [0.54.0] - 2023-12-24

### Added

- Vineyard research trials (schema 53): stated question and primary metric, exactly one control treatment enforced in the schema, replicate plots per treatment gating the start, design frozen once running, per-plot measurements against a ranged metric catalogue (Brix, yield, pruning weight, clusters, disease incidence, berry weight) stored scaled-exact, trial cost ledger, completion gated on minimum measured replicates plus a written conclusion, abandonment with reason, analysis with per-treatment means, spread and delta versus control

## [0.53.0] - 2023-12-24

### Added

- Guest accommodation (schema 52): rooms, suites and cottages with guest caps and base rates, non-overlapping seasonal rate windows, per-night pricing frozen at booking with first-night deposit, overlap-free stays where checkout day frees the room, deposit-capped pre-arrival payments, housekeeping tasks gating check-in and auto-queued at checkout, extras and stay extension repricing only added nights, cancellation ladder and no-show forfeiture, room-nights/ADR/30-day occupancy report

## [0.52.0] - 2023-12-24

### Added

- Winery restaurant (schema 51): dining tables by area and seats, menu dishes by course with plate cost and food-cost percent, slot reservations that cannot double-book a table, per-person deposit capped payments before seating, ordered-fired-served line state machine with void only before firing, repricing that never rewrites ordered lines, service-percent bill with tips ledgered separately, cancellation deposit ladder and no-show forfeiture, covers/revenue/food-cost report

## [0.51.0] - 2023-12-24

### Added

- Wedding and event venue hire (schema 50): spaces with seated and standing capacities, hire fee and deposit percent; enquiries that must fit the space; confirmation gated on the deposit landing and the date being free (one confirmed booking per space per day, enforced in the schema too); priced extras, payment ledger capped at the outstanding balance, cancellation refunds tiered by notice from full at six months to nothing inside a fortnight, completion only once the day arrives and the balance settles, and a revenue and upcoming-events report

## [0.50.0] - 2023-12-24

### Added

- Wine auctions (schema 49): draft catalogue of lots with reserve and estimates, bidding that must beat the high bid by the minimum increment, hammer only at or above reserve, pass and withdraw rules, buyer premium frozen on the auction, settlement ledger capped at hammer plus premium with overdue flagging, and a sell-through report

## [0.49.0] - 2023-12-24

### Added

- Cellar-door till sessions (schema 48): one open drawer per location, counted float, tender ledger across cash, card and gift card, itemised sale lines that must sum to the sale, refunds and payouts capped by the cash in the drawer and by tender sales, cash-up variance with an explanation tolerance, and a daily takings report by tender
- Gift-card tender at the till redeems and refunds through shared giftcards helpers, so the till and the liability ledger cannot drift
- README: restored the netting, machinery and cellarage sections that earlier releases left as placeholder file paths

## [0.48.0] - 2023-12-24

### Added

- Client cellarage accounts with per-case monthly fee, insured cap and arrears grace period (schema 47)
- Deposits refused above insured cap, withdrawals capped at cases on hand and blocked in arrears without an override reason
- Idempotent whole-month fee billing, payment ledger, close only when empty and settled, stored-value report

## [0.47.0] - 2023-12-24

### Added

- Machinery fleet register by kind, make/model, cost, expected life hours and service interval (schema 46)
- Forward-only hour meter, hours-derived overdue service, tank-capped fuel with consumption and cost per hour
- Breakdown downtime clock with out-of-service gating, retirement with salvage, fleet availability report

## [0.46.0] - 2023-12-24

### Added

- Bird, hail, shade and insect nets as tracked assets with mesh, dimensions, cost and expected seasons (schema 45)
- Deployment coverage gates against net and block area, worn-out and open-major-repair refusal, removal damage wearing condition down
- Repair ledger restoring condition, retirement with salvage, coverage and book-value report

## [0.45.0] - 2023-12-24

### Added

- Land leases with landlord, parcel, optional block link, area, term, fixed or per-hectare rent, annual escalation, payment frequency, notice days and renewal options (schema v44)
- Activation generates the escalating rent schedule and refuses a second active lease on the same parcel over overlapping dates; payments are a ledger per instalment with partial balances, refused overpayment and derived arrears
- Market rent reviews reprice future unpaid instalments only; renewal consumes an option, enforces the notice deadline without an override reason and schedules the new years at continuing escalation; termination cancels future instalments, keeps arrears and can add a fee; report totals leased area, annual commitment, next-twelve-months dues, arrears and notice deadlines

## [0.44.0] - 2023-12-24

### Added

- State shipping permits by channel with issue/expiry, per-recipient and whole-state annual volume caps, tax rate and fee; overlapping permits for one state and channel conflict (schema v43)
- Dry-area ZIP prefixes block shipments; eligibility check answers with every reason and the recipient headroom without recording anything
- Shipments reserve cap headroom while planned, dispatch re-checks the permit on the actual date, refused and returned shipments free the cap, and tax is frozen from the permit rate at planning; report totals volume, value and tax by state with permits expiring within sixty days

## [0.43.0] - 2023-12-24

### Added

- Cellar-door tour products and sessions with capacity, minimum party, ticket price and deposit percent (schema v42)
- Bookings hold places without overselling; waitlisted parties are promoted in order as places free up
- Deposit and balance tracked per booking; cancellation refunds scale with notice, session cancellation refunds in full, no-shows get nothing; report separates gross, refunds and net with occupancy and no-show rates

## [0.42.0] - 2023-12-24

### Added

- Waste loads by stream and destination with measured diversion rate; hazardous loads need contractor and docket (schema v41)
- Compost batches from weighed inputs with weighted C:N recipe; activation refuses piles that cannot heat
- Temperature/turning logs evidence the hot phase; maturity needs age, hot days and a cooled pile; applications to blocks capped at finished mass with kg/ha rate

## [0.41.0] - 2023-12-24

### Added

- Staff register with role, employment kind and leaving flow; qualification types with validity, warning window and role requirements (schema v40)
- Training records derive expiry, supersede the previous current record, verify once and never by the holder; revocation does not revive superseded evidence
- Competency check answers whether a person may do gated work on a date; expiring list and report flag requirement gaps by role

## [0.40.0] - 2023-12-24

### Added

- Laboratory instrument register with interval, tolerance and serial identity (schema v39)
- Calibration result derived from as-found/as-left error; failure quarantines the instrument
- Verification checks quarantine on out-of-tolerance deviation and cannot extend an expired calibration

## [0.39.0] - 2023-12-24

### Added

- Excise bonded warehouses with licence, capacity and financial guarantee (schema v38)
- Duty-suspended receipts, transfers and removals; domestic duty per litre of pure alcohol
- Transfer shortages beyond a 0.5% allowance charged duty; guarantee caps unpaid duty plus in-transit exposure

## [0.38.0] - 2023-12-24

### Added

- Effluent discharge permits with daily volume caps and BOD/TSS/pH quality limits (schema v37)
- Lab samples raise severity-graded breaches; three open breaches auto-suspend the permit
- Discharge refused while draft, suspended, expired or outside the permit term; reinstatement only once every breach is resolved

## [0.37.0] - 2023-12-24

### Added

- Product recalls (schema v36): an incident is opened against one finished-stock lot with reason, severity class and regulator reference, one live recall per lot, and traces forward through order lines to every customer actually shipped cases of it
- Containment quarantines unreserved on-hand cases out of saleable stock; class I quarantine must be destroyed, lower classes may be released, and cancelling a false alarm restores the stock
- Customers are notified (singly or all) and acknowledge before recoveries or write-offs are recorded against them, each capped at the cases that customer was shipped
- Closure requires every affected customer notified, every shipped case recovered or written off with a reason, and quarantined cases disposed of; freight, destruction, refund, testing and notification costs accumulate in a ledger and the report totals recovery rate and cost by severity

## [0.36.0] - 2023-12-24

### Added

- Crop insurance (schema v35): policies insure named blocks against hail, frost, fire, flood, drought, disease or multi-peril for a fixed term, each block with its own insured value and the sum capped by the policy aggregate limit
- Activation refuses double insurance -- another active policy on the same block against the same peril over overlapping dates -- and retired blocks cannot be covered
- Claims must fall inside the term on a covered block for a covered peril, be filed within ninety days of term end, and cannot exceed the block insured value or duplicate an earlier claim for the same incident
- Assessment caps at the claimed loss; approval applies the deductible then caps at insured value and remaining aggregate, below-deductible claims must be denied, and payment is in tranches capped at the approved payout; report totals premium, payouts, outstanding and loss ratio

## [0.35.0] - 2023-12-24

### Added

- En primeur futures (schema v34): campaigns offer a capped number of cases from one unbottled lot at a fixed case price inside an offer window with a later delivery date, and the cap is physical -- never more cases than the lot volume could fill at twelve 750 ml bottles
- Allocations offered to active customers reserve cases against the campaign cap, one live allocation per customer; accepting in part releases the rest to the pool, declining or campaign close expiry releases all of it, and the case price is snapshotted at offer time
- Payments in tranches capped at the balance due; cancelling an allocation or a whole campaign refunds every payment in the ledger instead of deleting it
- Fulfilment only after the campaign has closed, the delivery date has arrived and the allocation is paid in full, drawing real cases from finished stock of the same lot and refusing other lots or reserved cases; report totals sell-through, due, paid and outstanding

## [0.34.0] - 2023-12-24

### Added

- Gift cards and vouchers (schema v33): stored-value cards issued for a face value with optional purchaser customer and recipient, expiring two years from issue by default, every movement a ledger row with the balance after it so outstanding liability always reconciles
- Partial redemption capped at the balance, never on a frozen, voided or expired card and never after expiry; top-ups on live cards, and refunds restore spent value without ever exceeding everything put on the card
- Lost-card flow: freeze with a reason, then replacement moves the exact remaining balance to a new code and voids the old one, so liability neither doubles nor vanishes
- Voiding and the expiry sweep write unspent balances off as breakage in the ledger; expiry extension for goodwill, and the report totals liability by status, redemption rate, breakage and expiring buckets

## [0.33.0] - 2023-12-24

### Added

- Channel price lists (schema v32): trade/retail/club/export/cellar-door lists over effective windows, draft-only line editing, active lists immutable, and two active lists for one channel may not overlap in time
- Quantity tier lines per stock: a higher minimum-case tier may never price above a lower one, so a bulk buyer paying more is refused as a data error
- Percentage promotions per stock or whole channel with minimum cases; overlapping promotions that could both apply to one wine refuse at creation, so a quote never guesses which discount wins
- price quote resolves the active list for a channel and date, picks the best qualifying tier, applies the one fitting promotion, totals gross/discount/net half-up per line, derives per-case cost from the bottling run where recorded and warns below cost; unpriced stock errors by name, and the report flags expiring lists and unpriced stock

## [0.32.0] - 2023-12-24

### Added

- Chemical register (schema v31): hazard class, signal word, storage location and SDS issue date with a review interval deriving the due date; expired and expiring safety data sheets are flagged until renewed
- Storage incompatibility enforced at registration -- acids with alkalis and oxidisers with flammables cannot share a location without a recorded override reason, and live clashes surface in views and the report
- Safety incidents (injury/near-miss/spill/property/environmental) with severity flow reported to investigating to actions-open to closed: spills must name the chemical, lost-time days only on injuries, serious and critical incidents cannot skip investigation, and closing needs a root cause with no open corrective actions
- Corrective actions derive due dates from severity, need evidence to complete, and cannot be verified by whoever completed them; the safety report totals lost-time days, days since the last lost-time injury, overdue actions and stale SDSs

## [0.31.0] - 2023-12-24

### Added

- Wine shows and competitions (schema v30): shows with entry deadline, judging date, per-entry fee, sample-bottle requirement and configurable gold/silver/bronze score thresholds
- Entries link finished stock by class (one live entry per stock per class), are refused after the deadline, and ship sample bottles only once the fee is paid in full or waived with a reason; shipping draws loose bottles first and breaks unreserved cases for the rest
- Judging derives the medal from the score against the show thresholds, trophies require gold, results cannot predate judging day, and the report totals fees, medal strike rate, best scores and upcoming deadlines

## [0.30.0] - 2023-12-24

### Added

- Barrel programme (schema v29): individual oak assets with cooperage, origin, toast, capacity, purchase cost and configurable depreciation life
- Fills link live lots without deducting lot volume (active-fill overfill warning instead); emptying records recovered wine and annualised angel's-share evaporation with leak warnings; refill gated on sanitation dated on or after last emptying
- Fill-count oak impact (new oak/seasoned/neutral), repair cycle returning barrels dirty, retirement with salvage, straight-line book value and report by status/oak/toast with overdue sanitation and evaporation totals

## [0.29.0] - 2023-12-24

### Added

- Customer returns (schema v28): returns against shipped/delivered orders by reason kind, lines capped at ordered cases minus live returns' claims so cases cannot be returned or credited twice
- Per-line inspection fates: resaleable restocks, damaged/faulty destroyed, quarantine held until a release decision restocks or destroys; rejection/cancellation only before inspection
- Credit notes in whole or partial tranches reversing order discount and invoice tax half-up per note, applied against net invoice balance owed with refund-due/account-credit remainder and invoice totals never mutated; report by reason/customer with return rate and resaleable recovery

## [0.28.0] - 2023-12-24

### Added

- Sparkling programme (schema v27): tirage batches from ageing/ready base lots with lot volume deducted at bottling, yeast/sugar, target pressure and a configurable minimum lees age
- Lees-age gate on riddling and disgorging with an explicit audited override; riddling records, pressure readings with traditional-method range warnings, per-stage breakage/loss tracking
- Tranche disgorging with dosage-derived sweetness category (brut nature to doux) and closure; cancellation before disgorging writes bottles off without restoring lot volume; report by stage with lees-age distribution, disgorging yield and losses

## [0.27.0] - 2023-12-24

### Added

- Export consignments (schema v26): customer, market, Incoterms and freight, with case lines that reserve finished stock on entry and release on removal or cancellation
- Standard document checklist (commercial invoice, packing list, certificate of origin, bill of lading) auto-created; ready and dispatch are gated on every required document being issued, and dispatch re-checks the gate
- Dispatch decrements on-hand and reserved cases; report by status and market with goods value, landed cost per case and missing-document consignments

## [0.26.0] - 2023-12-24

### Added

- Water sources, seasonal allocations and metered use (schema v25): bore/dam/river/mains/recycled sources with licence numbers and active/restricted/retired status
- Use is capped by allocated plus carryover kilolitres per season unless explicitly allowed over; restricted sources refuse amenity use; meter readings must be monotonic with delta cross-checks
- Season report with remaining volume, percent used, near-limit and over-allocated warnings

## [0.25.0] - 2023-12-24

### Added

- Nursery propagation batches (schema v24): grafted and own-rooted cuttings from collection through callusing, planting out, grading and dispatch
- Shrinking-count rules enforced: struck <= started, graded + culled <= struck, dispatched <= graded per grade; grafted batches must calluse first
- Take and grade-out percentages with low-take warnings, dispatch to blocks or external destinations, pipeline report by variety

## [0.24.0] - 2023-12-24

### Added

- Certification schemes (organic, biodynamic, sustainable, appellation, food safety) scoped to the estate or one block, with certifier, certificate number and validity window; applied/auditing/certified/suspended/lapsed/withdrawn lifecycle with reasons required for suspension and withdrawal.
- Audits (initial, surveillance, recertification, unannounced) scheduled, started and completed with the outcome derived from findings -- an audit with open critical findings cannot pass, override or not, and one live audit per certification at a time.
- Findings carry severity, clause, owner and a due date derived from severity (critical 7 days, major 30, minor 90, observation 180), move open to in-progress to resolved to verified, need evidence to resolve, and cannot be verified by whoever resolved them.
- Certificates issue only from a fresh (180-day) non-failed audit with no unverified critical/major findings; reinstatement from suspension waits for critical findings to verify closed. Report shows days to expiry, expiring-soon and expired-but-marked-certified certificates, overdue corrective actions and next surveillance due dates.

## [0.23.0] - 2023-12-24

### Added

- Harvest crews with members by role (picker, driver, supervisor), joining and leaving guarded against open shifts, and crew deactivation refused while a shift is open.
- Crew shifts in a block with start/end/break times, overlap refusal per crew, and piece, hourly or mixed pay -- mixed pays the greater of piece and hourly so a slow block still pays a floor; rates required per basis, shifts capped at 16 hours.
- Shift entries record kilograms, bins, part-shift hours, bonus and deduction; when a shift is tied to a harvest pick, claimed kilograms cannot exceed the pick weight without an explicit override. Closing freezes pay and flags effective hourly rates below a floor; paying records date and reference. Season report totals kilograms, hours, gross and unpaid pay, productivity and cost per kilogram by crew, member and block.

## [0.22.0] - 2023-12-24

### Added

- Blind sensory panels: sessions by purpose (blend, release, ageing, quality, benchmark) pour estate lots or external benchmark wines under blind codes; lot identity is masked in every view until the session is closed and explicitly revealed.
- Each taster scores a sample once on a 100-point card (appearance 15, aroma 30, palate 40, finish 15) with faults from a fixed vocabulary and a verdict; severe-fault and score/verdict mismatches warn at entry, and closing requires every sample to reach the session minimum panel size.
- Consensus reports mean, median, spread, component means, fault and verdict counts and a derived recommendation -- a majority severe-fault or reject call overrides generous scores. Report adds fault totals, taster calibration (harsh/lenient flags against the panel mean) and a lot consensus history with trend.

## [0.21.0] - 2023-12-24

### Added

- Vine health censuses per planting and row range: healthy, weak, diseased, dead and missing counted against the vines expected in that range (planting density pro-rated by rows), with survival and productive percentages, uncounted and disease-share warnings, and a trend against the previous census; one live census per planting per date, voidable with a reason, removed plantings refuse counting.
- Replant batches recorded against the gaps the latest census found -- cumulative replanting cannot exceed missing plus dead without an explicit --allow-over, failed batches reopen their gaps, established batches close them, with cost per vine.
- Report flags plantings below a survival threshold, never-counted and stale censuses, and the total vines still to replant.

## [0.20.0] - 2023-12-24

### Added

- Growers and grape supply contracts: variety, season, target weight, price per kilogram, minimum/maximum Brix spec, below-spec discount in basis points per tenth of a Brix, tolerance percentage and a delivery window; draft/active/closed/cancelled lifecycle with guards (no cancelling accepted history, no deactivating a grower with live contracts).
- Deliveries weighed gross and tare with net derived; accepting prices the load -- full price at spec, discounted below spec, refused outright when the contract allows no discount or the Brix was not recorded -- and accepted weight cannot pass target plus tolerance without an explicit --allow-over; rejections need a reason.
- Season report of contracted versus accepted weight, weighted Brix, shortfalls beyond tolerance and payables per contract and grower.

## [0.19.0] - 2023-12-24

### Added

- Dry-goods and cellar supplies (bottles, closures, labels, capsules, cartons, yeast, nutrients, chemicals, filter media, cleaning) stocked as dated lots with supplier, unit cost and expiry derived from shelf life when not stated; expired-on-arrival deliveries refused and duplicate lot codes rejected.
- Issuing is first-expiry-first-out across available lots, never touches expired or quarantined stock, rolls back whole when short, warns on near-expiry lots, and can be tied to a validated bottling run; returns go back to their exact lot capped at net-issued, adjustments need a reason and cannot drive a lot negative, and lots with movements cannot be voided away.
- Report values stock at lot cost, flags supplies at or below reorder level, and lists expiring and expired lots.

## [0.18.0] - 2023-12-24

### Added

- Season spray programmes per block: dated steps by growth stage with product, active ingredient, target, rate and withholding period, checked as a whole -- a step whose withholding cannot clear the expected harvest date is refused, and repeating the same active ingredient consecutively raises a resistance-rotation warning.
- Activation materialises steps as planned spray applications exactly once, refusing (and rolling back) when a matching planned spray already exists; draft programmes can be cancelled, activated ones are history.
- Season report of programme progress by spray status, flagging blocks without an active programme.

## [0.17.0] - 2023-12-24

### Added

- Soil lab analyses per block (pH, organic matter, N/P/K/Ca/Mg ppm, EC, texture, depth) rated low/adequate/high against documented vineyard bands, with deficiency lists and acidity/salinity/organic-matter warnings.
- Indicative amendment plan from the latest analysis: lime tonnes per hectare toward pH 6.5 and phosphorus/potassium kg per hectare to target levels, scaled by sampling depth and labelled as planning figures.
- Duplicate live sample per block/date/depth refused; report shows latest analysis per block, deficiencies, stale samples and unsampled blocks.

## [0.16.0] - 2023-12-24

### Added

- Crop yield estimates from field samples (vines sampled, bunches per vine, bunch weight) scaled to planting or block: kg per vine, forecast tonnes and tonnes per hectare, sample-share confidence band and target-yield comparison with over-crop thinning warning.
- Draft/confirmed/superseded/void lifecycle -- confirming supersedes the previous confirmed estimate for the same scope and season, so one live forecast per scope.
- Season report of confirmed forecast versus actual harvested weight with variance percentage, flagging blocks with no confirmed estimate.

## [0.15.0] - 2023-12-24

### Added

- Backup snapshots via the SQLite online backup API (0600, overwrite-guarded) with verify: integrity, foreign keys, schema version, table counts and SHA-256.
- JSON export of all tables (or a chosen subset) with format/schema/count metadata, written 0600.
- Import that preserves ids into an empty database only -- --replace required over live data -- validating format, schema version, known tables/columns and foreign keys in one transaction so a bad file changes nothing; the importing database keeps its own audit trail.

## [0.14.0] - 2023-12-24

### Added

- Vineyard field work: pruning, shoot thinning, leaf removal, hedging, tying, suckering, cover-crop, fertilising and irrigation passes per block/planting with row-run bounds, crew hours and cost (with cost per hectare).
- Irrigation records water volume and method with derived depth in millimetres over the worked area and soil-moisture before/after, warning when moisture did not rise.
- Duplicate passes refused, retired blocks and removed plantings refuse work, mistaken records voided with a reason and excluded from the season/block summary of passes, hours, cost, water and days since irrigation.

## [0.13.0] - 2023-12-24

### Added

- Compliance returns (monthly/quarterly/annual/custom) computed from the books: completed bottling and losses, trade and club dispatch, and tasting pours in the period, frozen as a line snapshot with bottles/cases/source counts.
- Declared volumes per category with variance against the computed snapshot; filing is blocked beyond 5% variance unless explicitly acknowledged, and never before the period ends.
- Overlapping live returns are refused so a litre cannot be declared twice; draft/filed/accepted/rejected lifecycle with reopen-after-rejection guarded against replacement returns, plus a duty estimate on dispatched volume at the return's rate per litre and a filed-volumes summary.

## [0.12.0] - 2023-12-24

### Added

- Wine-club memberships with tier discounts (classic 10%, reserve 15%, collector 20%), pause/resume/cancel lifecycle, and shipments that reserve stock on packing, draw it down on shipping and release it on cancellation; overselling and frozen (paused) memberships refused.
- Cellar-door tastings with seat capacity and per-seat fees, customer/guest bookings that cannot oversell the room, attendance and no-show handling on completion.
- Bottles poured drawn from finished stock loose-first then by breaking unreserved cases; reserved cases are never touched and a poured tasting cannot be cancelled.

## [0.11.0] - 2023-12-24

### Added

- Equipment register with service intervals, derived next-due dates and overdue/due-soon flags; maintenance records (service/repair/inspection) with costs, where only services and inspections reset the clock and meter readings cannot go backwards.
- Prioritised staff tasks linked to blocks/equipment with open/in-progress/done/cancelled lifecycle; completing with --record-service writes the service record.
- Retirement guards (open tasks block it, retired is terminal) and an ops report of overdue servicing and tasks.

## [0.10.0] - 2023-12-24

### Added

- Daily weather per block with growing-degree-day (base 10 C), rainfall, frost-day and heat-day season summaries.
- Phenology tracking per planting and season with stage-order and date-monotonicity guards, plus a latest-stage board.
- Frost alerts from forecasts at or below 2 C with severity bands, mitigation, acknowledgement/resolution lifecycle and actual-minimum/damage recording.

## [0.9.0] - 2023-12-24

### Added

- Customers (trade/retail/club, optional credit limit, active/suspended) and sales orders with per-case line pricing and order discount; confirmation reserves finished stock (overselling refused), checks credit exposure, shipping draws stock down and cancelling releases the reservation.
- Invoicing from shipped/delivered orders (one per order) with tax on the discounted total in integer cents, payments that cannot exceed the balance, issued/partially-paid/paid states and overdue derived from the due date.
- `sales` summary: orders by status, invoiced/collected/outstanding, overdue invoices and case availability.

## [0.8.0] - 2023-12-24

### Added

- Bottling runs from ready lots (bottle size, closure type, label lot, planned vs actual bottles, bottles per case) with planned/actual volume never exceeding the lot, fill-loss and variance percentages, and cost per bottle/case from run costs in cents.
- In-progress QC checks (fill volume, dissolved oxygen, defects) judged against fixed thresholds; completion requires the latest check to pass.
- Finished-goods case stock with loose bottles, on-hand/reserved/available cases and traceability to run, source lot and label lot; emptied lots become bottled and free their vessel.

## [0.7.0] - 2023-12-24

### Added

- Blend plans with percentage components drawn from real cellar lots: percentages must sum to 100 within 0.5 points, draws normalise to the target volume exactly, and no component may draw more than its source holds (re-checked at execution).
- Blend execution decrements sources, credits an existing destination lot or creates a new one in a vessel, frees emptied vessels, and records a volume-weighted lab estimate (pH via hydrogen-ion concentration) with lab-coverage reporting.
- Trial-blend scaling to any bench volume with per-component shortfall flags; draft/approved/executed/cancelled state machine with immutable executed plans.

## [0.6.0] - 2023-12-24

### Added

- Racking with declared lees loss and topping from a source lot with exact volume conservation, style matching and vintage/variety warnings.
- Recorded cellar operations (rack, topping, lees stirring, oak, sampling) with before/after volumes and per-lot loss totals.
- Barrel toast, oak origin and fill number on vessels, plus an ageing report with ullage and overdue-topping flags.

## [0.5.0] - 2023-12-24

### Added

- Lab readings per lot (Brix, pH, TA, VA, free/total SO2, alcohol, temperature) with sanity warnings and a latest-reading board.
- Fermentation health report: active/sluggish/stuck/dry from the Brix curve, estimated alcohol from sugar drop, molecular SO2 versus the 0.5 mg/L target, and a KMS dose calculator for free-SO2 targets.
- Cellar additions by total amount or g/hL dose rate with per-kind totals, and per-lot malolactic tracking with strain and dates.

## [0.4.0] - 2023-12-24

### Added

- Cellar vessels (tank/barrel/cask/amphora/bin) with capacity and a cleaning/maintenance/retired lifecycle; in_use is derived from occupancy and an occupied vessel refuses manual status changes.
- Wine lots with a must/fermenting/ageing/ready/bottled/archived lifecycle, vessel transfers, exact volume-conserving splits and reasoned volume adjustments.
- Crush intake drawing down accepted picks into must/fermenting lots with cumulative-weight, vintage, variety and juice-yield guards, plus a cellar capacity/utilisation summary.

## [0.3.0] - 2023-12-24

### Added

- Harvest picks with weight and Brix/pH/TA readings, guarded by spray
  withholding periods and the producing-planting rule, with a
  ripeness note against the variety's typical Brix and a
  recorded/accepted/rejected lifecycle.
- Harvest bins that subdivide a pick without exceeding its weight,
  with a full/in-transit/emptied/rejected lifecycle frozen by pick
  rejection, plus a season yield report (t/ha, kg/vine, weighted
  Brix) by block and variety.

## [0.2.0] - 2023-12-24

### Added

- Crop protection: scouting observations (category, subject, 0-5
  severity with notes required at 4-5, incidence, growth stage) with
  list filters and a severity summary by block and subject.
- Spray applications with a planned/applied/cancelled lifecycle,
  product/rate/withholding-period records, duplicate-application
  detection, `spray check` harvest clearance (exit 1 inside a
  withholding period) and an all-blocks restrictions report.

## [0.1.0] - 2023-12-24

### Added

- Project scaffold: stdlib-only Python 3.10+ CLI, SQLite storage with
  append-only migrations, `0600` database files, `BEGIN IMMEDIATE`
  mutations with same-transaction audit rows and a required actor.
- Typed errors with stable codes and the 0/1/2 exit-code contract;
  `--json` output for every command; scaled-integer quantities
  (cents, grams, millilitres, Brix ×10) parsed exactly via Decimal.
- Vineyard structure: varieties, blocks with an
  active/fallow/retired lifecycle, and plantings with clone,
  rootstock, row runs and a young/producing/grafted/removed
  lifecycle. Live row runs cannot overlap; fallow/retired blocks
  reject new plantings and blocks with producing vines cannot go
  fallow or retired.
- `vineyard` summary (area, live vines, density, variety mix),
  `doctor` integrity check and `audit` listing.
