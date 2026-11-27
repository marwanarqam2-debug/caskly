# Caskly architecture

Caskly is a single-process, stdlib-only Python CLI over one SQLite
database. It is built for a small estate team that needs records it
can trust — spray withholding periods, harvest weights, cellar
movements, invoices — without running a server.

## Layers

- `caskly.cli` — argument parsing, global `--db` / `--actor` /
  `--json`, error-to-exit-code mapping. Domain modules register
  their own subcommands; handlers return plain dicts.
- `caskly.render` — renders handler dicts as text tables and
  key/value blocks. `--json` prints the same dict verbatim, so text
  and JSON can never disagree about content.
- Domain modules (`vineyard`, and later scouting/sprays, harvest,
  cellar, sales…) — validation, state machines and cross-entity
  rules. Each exposes `register(subparsers)`.
- `caskly.common` — shared reference resolution (block by code,
  variety by name, …).
- `caskly.store` — connection handling, migrations, the
  `BEGIN IMMEDIATE` write transaction and audit rows.
- `caskly.schema` — append-only migration list. A database from any
  earlier release upgrades in place; shipped migrations never change.
- `caskly.values` — exact scaled-integer parsing/formatting (cents,
  grams, millilitres, Brix ×10, pH ×100) via `Decimal`; no binary
  floats ever touch a stored quantity.
- `caskly.errors` — typed errors with stable codes.

## Invariants

1. Every mutation requires an actor and writes an audit row in the
   same transaction as the change.
2. Writers serialize with `BEGIN IMMEDIATE`; foreign keys are on.
3. The database file is `0600`.
4. Exit codes: 0 answered, 1 negative answer about valid input
   (conflict, illegal transition, withholding in force, insufficient
   quantity), 2 unusable input or environment.
5. State machines are explicit: illegal transitions are rejected with
   `illegal_transition`, never silently coerced.
6. Cross-entity rules live in the domain module that owns the
   mutation and are checked inside the write transaction (e.g.
   planting row-run overlap, block retirement with producing vines).

## Schema

Schema version 1: `audit_log`, `varieties`, `blocks`, `plantings`.
Version 2 adds `scout_observations` and `spray_applications`; the
withholding rule lives in `protection.active_restrictions` and is
shared by `spray check` and harvest. Later rounds append migrations
for harvest (`harvest_picks`, `harvest_bins` in version 3),
fermentation, barrels, bottling, stock, sales and compliance.
Version 4 adds vessels, wine_lots and crush_sources; occupancy and capacity rules live in cellar.py.
Version 5 adds lab_readings, cellar_additions and malolactic; ferment health and SO2 maths live in fermentation.py.
Version 6 adds cellar_operations and barrel detail columns on vessels; racking/topping rules live in ageing.py.
Version 7 adds blend_plans and blend_components; recipe rules live in blending.py and execution (volume movement, weighted lab) in blend_execution.py.
Version 8 adds bottling_runs, bottling_qc and finished_stock; run/QC rules live in bottling.py, stock views in stock.py.
Version 9 adds customers, orders, order_lines, invoices and payments; order queries/totals/exposure live in orders.py, handlers in customers.py, sales.py and invoicing.py.
Version 10 adds weather_observations, phenology_events and frost_alerts; GDD and stage-order rules live in weather.py.
Version 11 adds equipment, maintenance_records and tasks; service-due and task rules live in operations.py.
Version 12 adds club_memberships, club_shipments, club_shipment_lines, tastings, tasting_bookings and tasting_wines; club rules live in club.py, tasting rules in tastings.py.
Version 13 adds compliance_returns and compliance_lines; period, variance and duty rules live in compliance.py.
Version 14 adds vineyard_work; canopy/irrigation rules and depth maths live in fieldwork.py.
Data safety (backup/export/import) lives in transfer.py; no schema change.
- crop.py: sampled yield forecasts (draft/confirmed/superseded/void) with confidence bands and forecast-vs-actual variance against harvest picks.
- soil.py: lab analyses with nutrient rating bands, deficiency/warning derivation and depth-scaled lime/P/K planning figures.
- programme.py: season spray programmes with withholding-vs-harvest checks, rotation warnings and once-only activation into planned sprays.
- supplies.py: dry-goods lots, FEFO issuing, quarantine, reorder/expiry/valuation (schema 18).
- contracts.py: growers, grape contracts, priced deliveries, fulfilment report (schema 19).
- census.py: vine health censuses, survival trend, gap-capped replanting (schema 20).
- sensory.py: blind panels, masked samples, 100-point cards, consensus and taster calibration (schema 21).
- crews.py: harvest crews, shifts, piece/hourly/mixed pay capped by pick weight (schema 22).
- certification.py: schemes, audits, severity findings, corrective actions, issue guards (schema 23).
- nursery.py: propagation batches, callusing, grading, dispatch, take report (schema 24).
- water.py: sources, seasonal allocations, capped metered use, season report (schema 25).
- export.py: consignments, case reservation, document gating, dispatch (schema 26).
- sparkling.py: tirage, lees ageing gate, riddling, pressure, tranche disgorging with dosage sweetness, per-stage losses (schema 27).
- returns.py: customer returns, inspection fates, quarantine release, credit notes applied/refund-due/account-credit (schema 28).
- barrels.py: oak assets, fills with lot-overfill warning, angel's share, sanitation gate, repairs, depreciation (schema 29).
- shows.py: wine-show entries, fee gate, sample shipping from stock, derived medals (schema 30).
- safety.py: chemical register with SDS expiry and storage incompatibility, incidents and corrective actions (schema 31).
- pricing.py: channel price lists, quantity tiers, promotions and quotes with below-cost warning (schema 32).
- giftcards.py: gift cards/vouchers liability ledger, freeze/replace, expiry breakage (schema 33).
- futures.py: en primeur campaigns, allocations, tranche payments, stock fulfilment (schema 34).
- insurance.py: crop insurance policies over blocks, double-insurance refusal, claim assessment with deductible and aggregate caps (schema 35).
- recall.py: product recall incidents, forward trace to shipped customers, quarantine, recovery accounting and cost ledger (schema 36).
- effluent.py: discharge permits, daily volume caps, BOD/TSS/pH sample breaches with auto-suspension and reinstatement gates (schema 37).
- excise.py: bonded warehouses, duty-suspended movements, shortage duty, guarantee-capped exposure and duty ledger (schema 38).
- calibration.py: instrument register, derived calibration results, verification checks, quarantine and compliance reporting (schema 39).
- training.py: staff register, qualification types, superseding training records, verification, revocation, competency check and requirement gaps (schema 40).
- compost.py: waste streams with diversion rate, C:N recipe compost batches, hot-phase logs, maturity gates and block application (schema 41).
- tours.py: tour products, sessions, capacity-capped bookings, waitlist promotion, deposit/refund ladder and visitor report (schema 42).
- shipping.py: state DTC permits, recipient/state annual caps, dry areas, eligibility check, shipment lifecycle and tax reporting (schema 43).
- leases.py: land leases, escalating rent schedules, instalment payment ledger, rent reviews, renewal options, termination and arrears reporting (schema 44).
- netting.py: net assets, deployment coverage gates, wear, repair ledger, book value (schema 45).
- machinery.py: fleet register, forward-only meter, service due, fuel, breakdown downtime (schema 46).
- cellarage.py: client storage accounts, insured-cap deposits, monthly fee accrual, arrears gate (schema 47).
- till.py: cellar-door till sessions, tender ledger, gift-card tender, sale lines, cash-up variance, daily takings (schema 48).
- auctions.py: auction catalogue, increment bidding, reserve hammer/pass rules, buyer premium, settlement ledger (schema 49).
- weddings.py: venue spaces, enquiry-to-confirmed bookings, deposit and date-conflict gates, tiered cancellation refunds (schema 50).
- restaurant.py: dining tables, menu with plate cost, slot reservations, deposit gate, line state machine, service bill and tips (schema 51).
- stays.py: guest rooms, seasonal rates, per-night frozen pricing, housekeeping gate, extension and ADR report (schema 52).
- trials.py: research trials, one-control design, replicate gates, scaled measurements, delta-vs-control analysis (schema 53).
Quality round 0.55.0: common.py owns the shared helpers; logging never touches the JSON payload.
Carbon v54 and apiary v55: factors and frozen inventories; varroa alerts and withholding.
- distillery.py: stills, marc charges, cuts, proofing by alcohol conservation, bottling minima, LPA report (schema 56).
- biosecurity.py: risk zones, hygiene gates, phylloxera auto-quarantine, plant-material quarantine (schema 57).
- smoke.py: exposure index, marker-derived risk, decision gates, costed mitigations (schema 58).
- solera.py: contiguous scales, age-weighted mixing, saca draw/rest gates, rocio/sobretabla, merma, checks, turnover report (schema 59).
- kegs.py: keg state machine, ATP cleaning gate, pressure-test fill gate, deposit ledger, overdue report (schema 60).
- v61 customcrush.py: crush clients/contracts/intakes/operations/charges/payments/releases; tolerance ceiling and settled-balance release gate.
- v62 sanitation.py: CIP plans/steps, assets, cleans, swabs, chemical batches; passed-clean due dates and cleared-for-use gate.
- v63 faults.py: fault catalogue/cases/observations/plans/steps; threshold confirmation, legal dose caps, bottling clearance gate.
- v64 pomace.py: streams/batches/runs/contracts/sales/disposals; mass balance, FIFO spoilage-aware sales, margin report.
- v65 fortified.py: styles/spirit/runs/ageing/flor/blends/releases; Pearson-square additions, average-age indications, release gates.
- v66 samples.py: recipients/requests; annual caps, duplicate guard, shared draw_bottles, outcomes and conversion report.
- v67 wildlife.py: transect observations, deterrent deployments/service, permit-gated actions, cover-effectiveness report.
- v68 trellis: systems, condition inspections and evidence-cited repairs (`trellis.py`)
- v69 erosion: features, RUSLE assessments and evidence-gated remediation (`erosion.py`)
- v70 covercrop.py: stands, biomass assessments, operations; live-area ceiling, nitrogen credit, evidence-gated establishment and termination.
- v71 tissue.py: samples and per-nutrient results; tissue/stage sufficiency bands, adequacy flag, trend and deficiency report.
- v72 topwork.py: conversion projects, operations, take assessments; vine ceilings, take-rate gates and yield ramp.
- v73 trunk.py: disease surveys, remedial treatments, planting summary and risk report; incidence/severity/risk derivations, remedial caps tied to surveyed symptomatic counts, follow-up recovery gating.
- v74 maturity.py -- berry maturity samples, per-planting season ripeness targets, sugar/acid rates and harvest-date prediction
- v75 tartrate.py — tartrate stability tests (conductivity drop bands, cold/freeze crystal tests), stabilisation treatments with kind-specific temperature/dose/volume rules, and derived per-lot stability state with spend reporting.
`pruning.py` owns winter pruning programmes, passes and balance samples (Ravaz index, pruning-weight ratings, completion gating) against plantings.
`protein.py` owns protein stability: heat/TCA tests, bentonite dose-ladder trials with minimum-effective-dose derivation, and fining treatments gated on that minimum.
`oxygen.py` owns dissolved oxygen: readings with saturation derivation, pickup events bracketed by readings, and inert-gas/mechanical treatments with a derived per-lot state.
`sulfur.py` owns sulfur dioxide: readings judged by derived molecular SO2 (pKa 1.81) with bound SO2 and style-ceiling headroom, and additions dosed by product strength (KMBS/gas/liquid/tablet) under excessive and total-ceiling override gates, with binding-loss derivation and a derived per-lot state.
`acidity.py` owns wine acid management: readings judged balanced/flat/sharp/conflicting from TA and pH against style bands, with VA legal-ceiling verdicts, blend-blocking and pH risk; and adjustments dosed by agent effectiveness under caps, bench-trial and override gates, with achieved-delta variance derivation and a derived per-lot state.
`phenolics.py` owns phenolics and colour management: three-wavelength readings deriving intensity, hue and style-band assessment with tannin verdicts and browning/oxidation flags; and fining treatments with eight purpose-limited agents under dose caps, allergen, bench-trial and override gates, with achieved-delta variance derivation and a derived per-lot state.
`microbial.py` owns microbial stability: per-organism lab tests deriving verdicts from count bands with auditable sugar, phenol-taint and acetic-acid escalations; and seven treatment kinds under pore-size, dose-cap, molecular-SO2 and working-window rules, with blind-treatment and second-approver gates, log10-reduction derivation and a worst-organism derived lot state.
`frost.py` owns frost protection (the `frostguard` command, distinct from weather's frost alerts): per-kind protection assets with coverage, fuel, rate and service rules; frost events deriving severity from stage critical temperatures; protection runs enforcing inversion, sprinkler-rate and stop-temperature physics with derived water use and effectiveness; and superseding bud-damage assessments feeding protected-versus-unprotected reporting.
`vigor.py` owns precision viticulture (the `vigor` command, distinct from crop forecasts and treatment trials): per-index vigor scans deriving uniformity bands and vigor classes under cloud-cover and dormancy rules; low/medium/high management zones ordered against the scan and capped at exactly 100% for full zoning; variable-rate prescriptions enforcing compensatory versus leaf-removal rate direction, independent approval past quantity thresholds and applied-variance flags; and a low-vigor-first harvest plan with season reporting.
`canopy.py` owns canopy management (the `canopy` command, distinct from fieldwork's work log and vigor's spatial maps): measured canopy assessments deriving density and exposure bands, a balance score, sunburn risk and spacing-based comparators under per-method sample minimums; timed canopy passes with per-kind phenology windows, target metrics, method and side rules, basis-assessment improvement checks and independent approval past a cost threshold; a planned-to-completed state machine deriving attainment from post-pass assessments; and attention, overdue and cost-per-hectare reporting.
`yeast.py` owns yeast and fermentation nutrition (the `yeast` command, distinct from fermentation's vital signs): a strain catalogue with species alcohol-tolerance caps; inoculations by kind and role with rehydration physics, pitch-limit checks and the sequential co-ferment pattern; YAN assessments deriving required nitrogen from Brix and demand class; nutrient additions deriving YAN contribution under the inorganic legal cap and late-addition refusal; stuck-ferment interventions with detox, restart-strain and pied-de-cuve rules; and uncovered-lot, overfeed and restart-success reporting.
`lees.py` owns sur-lie ageing and batonnage (the `lees` command, distinct from ageing programmes and cellar transfers): per-lot lees programmes by kind and style with interval and minimum/target months; stirring events with method/vessel rules and schedule derivation; chemistry assessments deriving autolysis stage and reductive-risk verdicts; partial and final rackings with yield-loss accounting moving real lot volume; and overdue, risk-list and distribution reporting.
`energy.py` owns the winery energy book (the `energy` command, distinct from carbon accounting): kind-true generation/storage assets; tiered grid tariffs in deci-cents; period readings enforcing export and supply/demand balance with derived self-sufficiency and tariff cost; load allocations capped by consumption; battery cycles with efficiency and state-of-charge checks; generator runs under nameplate rating; and cost, load-mix and efficiency reporting.
`distribution.py` owns wholesale distribution (the `distribution` command, distinct from sales orders and shipping): distributors and agreements with margin/discount caps, minimum commitments and ascending rebate tiers; exclusivity enforced at activation; shipments reserving and drawing finished stock like sales, priced net of discount; depletions capped by deliveries deriving sell-through; once-only tier rebates with approval and payment; and expiring, attainment and liability reporting.
- filtration.py: media catalogue, filterability verdicts and runs with integrity evidence; loss leaves the lot.
- irrigation.py: method-true zones, water-status stress bands, purpose-gated events, metered variance checks.
- additions.py: agent compatibility tables, bench ladders, dose arithmetic, labelling derivation.
- appassimento.py: style windows, sugar-conservation prediction, mould bands, press gates.
- vermouth.py: Artemisia rule, sugar bands, fortification arithmetic, name gate.
- vinegar.py: theory ceiling, mother cultures, over-oxidation risk, dilution floor.
- carbonic.py: method bands, blanket and temperature flags, press and finish gates.
- icewine.py: freeze gates, hanging loss, frozen-press yield and fermentation arithmetic.
- common.py: shared scalar/field/insert helpers; batched vessel/yield/invoice list reads (0.99).
- skincontact.py: white-only maceration, style bands, cap work, natural-claim check.
- petnat.py: ancestral method, sugar-pressure arithmetic, bottle-rating ceiling.
- flor.py: biological ageing, ullage and calendar gates, veil readings, topping rules.
- botrytis.py: noble vs grey rot, selective passes, yield ceilings, sugar account.
- mistelle.py: mutage blend arithmetic, spirit pairing, ageing calendars.
- piquette.py: pomace colour rules, rehydration arithmetic, maceration calendar.
- verjus.py: unripe ceilings, acid floors, settling and pasteurisation gates.
- saba.py: reduction arithmetic, simmer readings, target-Brix finishing.
- vinsanto.py: drying arithmetic, caratelli, madre and sealed years.
- amaro.py: style contracts, maceration readings, dilution arithmetic.
- madeira.py: fortification arithmetic, estufagem/canteiro heat calendars.
- coldsoak.py: molecular SO2, purpose calendars, warming to inoculation.
- mead.py: must arithmetic, yeast tolerance, nitrogen scheduling.
- cider.py: fruit-class contract, keeving, carbonation arithmetic.
- sake.py: polishing grades, sandan shikomi, warimizu dilution.
- dealcohol.py: claim bands, per-pass method limits, label honesty.
- kombucha.py: SCOBY acidification, flavour blending, priming pressure.
- grants.py: programme rates, eligible spend windows, claims, clawback.
- coldchain.py: logger excursion integration, MKT, disposition, carrier claims.
- closures.py: acceptance sampling, TCA/moisture/torque verdicts, draws, recalls.
- deposit.py: placements/returns liability, matured return rate, ledger settlement.
orders.py/customers.py: grouped exposure, totals and order views for list paths; common.py: shared scaled-field parsers.
- pallets.py: FIFO pallet-day hire, loss/damage charges, ledger settlement.
- cooperage.py: quoted work orders, approval ceiling, barrel state sync.
- library.py: library wine holdings, inspection verdicts, gated releases.
- labels.py: per-market label approval checklists, revisions, print stock.
- allocation.py: weighted fair-share allocation, claim windows, waitlist top-ups.
residues.py      market MRLs, lab samples, per-market verdicts
provenance.py    bottle serials, custody chain, authenticity checks
renewal.py       block renewal plans, capital ledger, payback
- schema v127: packaging_specs, packaging_components, packaging_rates, packaging_declarations and packaging_declaration_lines (packaging.py)
- schema v128: receival_days and receival_bookings (receival.py)
- schema v129: proficiency_schemes, proficiency_rounds and proficiency_actions (proficiency.py)
- schema v130: enrichment_plans (enrichment.py)
- schema v131: presses, press_loads and press_cycles (pressing.py)
- schema v132: settling_runs (settling.py)
- values.py: div_half_up, the exact half-up integer division money paths share
- schema v133: co2_zones, co2_sensors, co2_readings, co2_ventilations and co2_permits (co2.py)
- schema v134: beer_lots and beer_events (beer.py)
- schema v135: cap_plans and cap_rounds (capwork.py)
- schema v136: recork_clinics and recork_payments (recork.py)
- schema v137: oakalt_products, oakalt_restocks and oakalt_plans (oakalt.py)
- schema v138: climate_stations and climate_days (climate.py)
- schema v139: mildew_weather and mildew_events (mildew.py)
- schema v140: blanket_gases, blanket_events and blanket_verifications (blanketing.py)
- common.py: check, the shared domain-rule guard the 26 modules bind
- store.py: restrict_file, the shared 0600 restriction
