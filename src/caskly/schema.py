"""Append-only SQLite schema migrations.

Each entry is ``(version, sql)``. Migrations are only ever appended:
a database created by any earlier release must upgrade in place by
applying the entries it has not seen, in order, each in its own
transaction. Never edit a shipped migration; add a new one.
"""

from __future__ import annotations

MIGRATIONS: list[tuple[int, str]] = [
    (
        1,
        """
        CREATE TABLE audit_log (
            id INTEGER PRIMARY KEY,
            at TEXT NOT NULL,
            actor TEXT NOT NULL,
            action TEXT NOT NULL,
            entity TEXT NOT NULL,
            entity_id TEXT NOT NULL,
            details TEXT NOT NULL DEFAULT ''
        );
        CREATE INDEX idx_audit_entity ON audit_log(entity, entity_id);
        CREATE INDEX idx_audit_at ON audit_log(at);

        CREATE TABLE varieties (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            color TEXT NOT NULL CHECK (color IN ('red', 'white', 'rose')),
            origin TEXT NOT NULL DEFAULT '',
            typical_brix_x10 INTEGER
                CHECK (typical_brix_x10 IS NULL
                       OR typical_brix_x10 BETWEEN 100 AND 350),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE blocks (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            area_m2 INTEGER NOT NULL CHECK (area_m2 > 0),
            soil TEXT NOT NULL DEFAULT '',
            aspect TEXT NOT NULL DEFAULT '',
            elevation_m INTEGER CHECK (elevation_m IS NULL
                                       OR elevation_m BETWEEN -50 AND 4000),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'fallow', 'retired')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE plantings (
            id INTEGER PRIMARY KEY,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            variety_id INTEGER NOT NULL REFERENCES varieties(id),
            clone TEXT NOT NULL DEFAULT '',
            rootstock TEXT NOT NULL DEFAULT '',
            row_start INTEGER NOT NULL CHECK (row_start >= 1),
            row_end INTEGER NOT NULL CHECK (row_end >= row_start),
            vine_count INTEGER NOT NULL CHECK (vine_count > 0),
            row_spacing_cm INTEGER CHECK (row_spacing_cm IS NULL
                                          OR row_spacing_cm BETWEEN 50 AND 600),
            vine_spacing_cm INTEGER CHECK (vine_spacing_cm IS NULL
                                           OR vine_spacing_cm BETWEEN 30 AND 400),
            planted_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'producing'
                CHECK (status IN ('young', 'producing', 'grafted', 'removed')),
            removed_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_plantings_block ON plantings(block_id, status);
        CREATE INDEX idx_plantings_variety ON plantings(variety_id);
        """,
    ),
    (
        2,
        """
        CREATE TABLE scout_observations (
            id INTEGER PRIMARY KEY,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            planting_id INTEGER REFERENCES plantings(id),
            observed_on TEXT NOT NULL,
            category TEXT NOT NULL
                CHECK (category IN ('pest', 'disease', 'nutrition',
                                    'weather', 'other')),
            subject TEXT NOT NULL,
            severity INTEGER NOT NULL CHECK (severity BETWEEN 0 AND 5),
            incidence_pct_x10 INTEGER
                CHECK (incidence_pct_x10 IS NULL
                       OR incidence_pct_x10 BETWEEN 0 AND 1000),
            growth_stage TEXT
                CHECK (growth_stage IS NULL OR growth_stage IN
                    ('dormant', 'budburst', 'shoot_growth', 'flowering',
                     'fruit_set', 'veraison', 'ripening', 'harvest',
                     'post_harvest')),
            scout TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_scout_block ON scout_observations(block_id, observed_on);

        CREATE TABLE spray_applications (
            id INTEGER PRIMARY KEY,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            scheduled_on TEXT NOT NULL,
            applied_on TEXT,
            product TEXT NOT NULL,
            active_ingredient TEXT NOT NULL DEFAULT '',
            target TEXT NOT NULL DEFAULT '',
            rate_ml_per_ha INTEGER
                CHECK (rate_ml_per_ha IS NULL OR rate_ml_per_ha > 0),
            withholding_days INTEGER NOT NULL
                CHECK (withholding_days BETWEEN 0 AND 365),
            operator TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'applied', 'cancelled')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_spray_block ON spray_applications(block_id, status);
        """,
    ),
    (
        3,
        """
        CREATE TABLE harvest_picks (
            id INTEGER PRIMARY KEY,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            planting_id INTEGER REFERENCES plantings(id),
            picked_on TEXT NOT NULL,
            kg_grams INTEGER NOT NULL CHECK (kg_grams > 0),
            brix_x10 INTEGER CHECK (brix_x10 IS NULL
                                    OR brix_x10 BETWEEN 50 AND 400),
            ph_x100 INTEGER CHECK (ph_x100 IS NULL
                                   OR ph_x100 BETWEEN 200 AND 600),
            ta_x100 INTEGER CHECK (ta_x100 IS NULL
                                   OR ta_x100 BETWEEN 0 AND 3000),
            method TEXT NOT NULL DEFAULT 'hand'
                CHECK (method IN ('hand', 'machine')),
            crew TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'accepted', 'rejected')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_picks_block ON harvest_picks(block_id, picked_on);

        CREATE TABLE harvest_bins (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            pick_id INTEGER NOT NULL REFERENCES harvest_picks(id),
            kg_grams INTEGER NOT NULL CHECK (kg_grams > 0),
            status TEXT NOT NULL DEFAULT 'full'
                CHECK (status IN ('full', 'in_transit', 'emptied', 'rejected')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_bins_pick ON harvest_bins(pick_id, status);
        """,
    ),
    (
        4,
        """
        CREATE TABLE vessels (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            kind TEXT NOT NULL DEFAULT 'tank'
                CHECK (kind IN ('tank', 'barrel', 'cask', 'amphora', 'bin')),
            material TEXT NOT NULL DEFAULT '',
            capacity_ml INTEGER NOT NULL CHECK (capacity_ml > 0),
            location TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'empty'
                CHECK (status IN ('empty', 'in_use', 'cleaning',
                                  'maintenance', 'retired')),
            acquired_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_vessels_status ON vessels(status, kind);

        CREATE TABLE wine_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2100),
            variety_id INTEGER REFERENCES varieties(id),
            style TEXT NOT NULL DEFAULT 'red'
                CHECK (style IN ('red', 'white', 'rose', 'sparkling',
                                 'fortified', 'dessert')),
            status TEXT NOT NULL DEFAULT 'must'
                CHECK (status IN ('must', 'fermenting', 'ageing', 'ready',
                                  'bottled', 'archived')),
            volume_ml INTEGER NOT NULL DEFAULT 0 CHECK (volume_ml >= 0),
            vessel_id INTEGER REFERENCES vessels(id),
            started_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_lots_vessel ON wine_lots(vessel_id, status);
        CREATE INDEX idx_lots_vintage ON wine_lots(vintage, status);

        CREATE TABLE crush_sources (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            pick_id INTEGER NOT NULL REFERENCES harvest_picks(id),
            kg_grams INTEGER NOT NULL CHECK (kg_grams > 0),
            juice_ml INTEGER NOT NULL CHECK (juice_ml > 0),
            crushed_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_crush_lot ON crush_sources(lot_id);
        CREATE INDEX idx_crush_pick ON crush_sources(pick_id);
        """,
    ),
    (
        5,
        """
        CREATE TABLE lab_readings (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            taken_on TEXT NOT NULL,
            brix_x10 INTEGER CHECK (brix_x10 IS NULL
                                    OR brix_x10 BETWEEN -20 AND 400),
            ph_x100 INTEGER CHECK (ph_x100 IS NULL
                                   OR ph_x100 BETWEEN 200 AND 600),
            ta_x100 INTEGER CHECK (ta_x100 IS NULL
                                   OR ta_x100 BETWEEN 0 AND 3000),
            va_x100 INTEGER CHECK (va_x100 IS NULL
                                   OR va_x100 BETWEEN 0 AND 500),
            free_so2_mg_l INTEGER CHECK (free_so2_mg_l IS NULL
                                         OR free_so2_mg_l BETWEEN 0 AND 500),
            total_so2_mg_l INTEGER CHECK (total_so2_mg_l IS NULL
                                          OR total_so2_mg_l BETWEEN 0 AND 1000),
            alcohol_x10 INTEGER CHECK (alcohol_x10 IS NULL
                                       OR alcohol_x10 BETWEEN 0 AND 250),
            temp_c_x10 INTEGER CHECK (temp_c_x10 IS NULL
                                      OR temp_c_x10 BETWEEN -50 AND 500),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_lab_lot ON lab_readings(lot_id, taken_on);

        CREATE TABLE cellar_additions (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            added_on TEXT,
            kind TEXT NOT NULL CHECK (kind IN ('yeast', 'nutrient', 'so2',
                'acid', 'sugar', 'enzyme', 'fining', 'other')),
            product TEXT NOT NULL,
            amount_mg INTEGER NOT NULL CHECK (amount_mg > 0),
            dose_note TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_additions_lot ON cellar_additions(lot_id, kind);

        CREATE TABLE malolactic (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL UNIQUE REFERENCES wine_lots(id),
            status TEXT NOT NULL DEFAULT 'not_started'
                CHECK (status IN ('not_started', 'in_progress',
                                  'complete', 'blocked')),
            strain TEXT NOT NULL DEFAULT '',
            started_on TEXT,
            completed_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        6,
        """
        ALTER TABLE vessels ADD COLUMN toast TEXT NOT NULL DEFAULT '';
        ALTER TABLE vessels ADD COLUMN oak_origin TEXT NOT NULL DEFAULT '';
        ALTER TABLE vessels ADD COLUMN fill_number INTEGER
            CHECK (fill_number IS NULL OR fill_number >= 1);

        CREATE TABLE cellar_operations (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            kind TEXT NOT NULL CHECK (kind IN ('rack', 'topping',
                'lees_stir', 'oak', 'sample')),
            on_date TEXT,
            from_vessel_id INTEGER REFERENCES vessels(id),
            to_vessel_id INTEGER REFERENCES vessels(id),
            source_lot_id INTEGER REFERENCES wine_lots(id),
            volume_before_ml INTEGER NOT NULL CHECK (volume_before_ml >= 0),
            volume_after_ml INTEGER NOT NULL CHECK (volume_after_ml >= 0),
            loss_ml INTEGER NOT NULL DEFAULT 0 CHECK (loss_ml >= 0),
            product TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_operations_lot ON cellar_operations(lot_id, kind);
        """,
    ),
    (
        7,
        """
        CREATE TABLE blend_plans (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'approved', 'executed',
                                  'cancelled')),
            target_volume_ml INTEGER NOT NULL CHECK (target_volume_ml > 0),
            destination_lot_id INTEGER REFERENCES wine_lots(id),
            new_lot_code TEXT,
            new_lot_name TEXT NOT NULL DEFAULT '',
            new_lot_vintage INTEGER
                CHECK (new_lot_vintage IS NULL
                       OR new_lot_vintage BETWEEN 1900 AND 2100),
            new_lot_style TEXT
                CHECK (new_lot_style IS NULL OR new_lot_style IN
                    ('red', 'white', 'rose', 'sparkling', 'fortified',
                     'dessert')),
            new_lot_status TEXT
                CHECK (new_lot_status IS NULL OR new_lot_status IN
                    ('ageing', 'ready')),
            destination_vessel_id INTEGER REFERENCES vessels(id),
            executed_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            -- Exactly one destination mode at creation (enforced in
            -- blending.add_plan); after execution destination_lot_id
            -- also points at the lot a new-lot plan created.
            CHECK (destination_lot_id IS NOT NULL
                   OR new_lot_code IS NOT NULL)
        );
        CREATE INDEX idx_blends_status ON blend_plans(status);

        CREATE TABLE blend_components (
            id INTEGER PRIMARY KEY,
            plan_id INTEGER NOT NULL REFERENCES blend_plans(id),
            source_lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            percent_x100 INTEGER NOT NULL
                CHECK (percent_x100 BETWEEN 1 AND 10000),
            drawn_ml INTEGER CHECK (drawn_ml IS NULL OR drawn_ml >= 0),
            created_at TEXT NOT NULL,
            UNIQUE (plan_id, source_lot_id)
        );
        CREATE INDEX idx_blend_components_plan
            ON blend_components(plan_id);
        CREATE INDEX idx_blend_components_source
            ON blend_components(source_lot_id);
        """,
    ),
    (
        8,
        """
        CREATE TABLE bottling_runs (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'in_progress', 'completed',
                                  'cancelled')),
            bottle_ml INTEGER NOT NULL CHECK (bottle_ml BETWEEN 50 AND 6000),
            closure_type TEXT NOT NULL DEFAULT 'cork'
                CHECK (closure_type IN ('cork', 'screw_cap', 'crown_cap',
                    'glass_stopper', 'synthetic')),
            label_lot TEXT NOT NULL DEFAULT '',
            planned_bottles INTEGER NOT NULL CHECK (planned_bottles > 0),
            actual_bottles INTEGER
                CHECK (actual_bottles IS NULL OR actual_bottles > 0),
            bottles_per_case INTEGER NOT NULL DEFAULT 12
                CHECK (bottles_per_case BETWEEN 1 AND 48),
            loss_ml INTEGER NOT NULL DEFAULT 0 CHECK (loss_ml >= 0),
            run_cost_cents INTEGER NOT NULL DEFAULT 0
                CHECK (run_cost_cents >= 0),
            planned_on TEXT,
            started_on TEXT,
            completed_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_bottling_lot ON bottling_runs(lot_id, status);

        CREATE TABLE bottling_qc (
            id INTEGER PRIMARY KEY,
            run_id INTEGER NOT NULL REFERENCES bottling_runs(id),
            checked_on TEXT,
            sample_bottles INTEGER NOT NULL CHECK (sample_bottles > 0),
            fill_ml INTEGER CHECK (fill_ml IS NULL OR fill_ml > 0),
            dissolved_oxygen_x100 INTEGER
                CHECK (dissolved_oxygen_x100 IS NULL
                       OR dissolved_oxygen_x100 BETWEEN 0 AND 2000),
            defects INTEGER NOT NULL DEFAULT 0 CHECK (defects >= 0),
            passed INTEGER NOT NULL CHECK (passed IN (0, 1)),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_bottling_qc_run ON bottling_qc(run_id);

        CREATE TABLE finished_stock (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            run_id INTEGER NOT NULL UNIQUE REFERENCES bottling_runs(id),
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            bottle_ml INTEGER NOT NULL,
            closure_type TEXT NOT NULL,
            label_lot TEXT NOT NULL DEFAULT '',
            bottles_per_case INTEGER NOT NULL,
            cases_on_hand INTEGER NOT NULL DEFAULT 0
                CHECK (cases_on_hand >= 0),
            cases_reserved INTEGER NOT NULL DEFAULT 0
                CHECK (cases_reserved >= 0),
            loose_bottles INTEGER NOT NULL DEFAULT 0
                CHECK (loose_bottles >= 0),
            created_at TEXT NOT NULL,
            CHECK (cases_reserved <= cases_on_hand)
        );
        CREATE INDEX idx_stock_lot ON finished_stock(lot_id);
        """,
    ),
    (
        9,
        """
        CREATE TABLE customers (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'trade'
                CHECK (kind IN ('trade', 'retail', 'club')),
            email TEXT NOT NULL DEFAULT '',
            phone TEXT NOT NULL DEFAULT '',
            address TEXT NOT NULL DEFAULT '',
            credit_limit_cents INTEGER
                CHECK (credit_limit_cents IS NULL
                       OR credit_limit_cents >= 0),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'suspended')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_customers_kind ON customers(kind, status);

        CREATE TABLE orders (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            customer_id INTEGER NOT NULL REFERENCES customers(id),
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'confirmed', 'shipped',
                                  'delivered', 'cancelled')),
            discount_pct_x100 INTEGER NOT NULL DEFAULT 0
                CHECK (discount_pct_x100 BETWEEN 0 AND 10000),
            ordered_on TEXT,
            shipped_on TEXT,
            delivered_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_orders_customer ON orders(customer_id, status);

        CREATE TABLE order_lines (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL REFERENCES orders(id),
            stock_id INTEGER NOT NULL REFERENCES finished_stock(id),
            cases INTEGER NOT NULL CHECK (cases > 0),
            unit_price_cents INTEGER NOT NULL
                CHECK (unit_price_cents >= 0),
            created_at TEXT NOT NULL,
            UNIQUE (order_id, stock_id)
        );
        CREATE INDEX idx_order_lines_order ON order_lines(order_id);
        CREATE INDEX idx_order_lines_stock ON order_lines(stock_id);

        CREATE TABLE invoices (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            order_id INTEGER NOT NULL UNIQUE REFERENCES orders(id),
            status TEXT NOT NULL DEFAULT 'issued'
                CHECK (status IN ('issued', 'partially_paid', 'paid')),
            issued_on TEXT NOT NULL,
            due_on TEXT NOT NULL,
            tax_pct_x100 INTEGER NOT NULL DEFAULT 0
                CHECK (tax_pct_x100 BETWEEN 0 AND 10000),
            subtotal_cents INTEGER NOT NULL CHECK (subtotal_cents >= 0),
            discount_cents INTEGER NOT NULL DEFAULT 0
                CHECK (discount_cents >= 0),
            tax_cents INTEGER NOT NULL DEFAULT 0 CHECK (tax_cents >= 0),
            total_cents INTEGER NOT NULL CHECK (total_cents >= 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_invoices_status ON invoices(status, due_on);

        CREATE TABLE payments (
            id INTEGER PRIMARY KEY,
            invoice_id INTEGER NOT NULL REFERENCES invoices(id),
            paid_on TEXT NOT NULL,
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            method TEXT NOT NULL DEFAULT 'bank'
                CHECK (method IN ('bank', 'card', 'cash', 'cheque',
                                  'other')),
            reference TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_payments_invoice ON payments(invoice_id);
        """,
    ),
    (
        10,
        """
        CREATE TABLE weather_observations (
            id INTEGER PRIMARY KEY,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            observed_on TEXT NOT NULL,
            temp_min_x10 INTEGER NOT NULL
                CHECK (temp_min_x10 BETWEEN -300 AND 600),
            temp_max_x10 INTEGER NOT NULL
                CHECK (temp_max_x10 BETWEEN -300 AND 600),
            rainfall_mm_x10 INTEGER
                CHECK (rainfall_mm_x10 IS NULL
                       OR rainfall_mm_x10 BETWEEN 0 AND 5000),
            humidity_pct INTEGER
                CHECK (humidity_pct IS NULL
                       OR humidity_pct BETWEEN 0 AND 100),
            wind_kmh_x10 INTEGER
                CHECK (wind_kmh_x10 IS NULL
                       OR wind_kmh_x10 BETWEEN 0 AND 3000),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (block_id, observed_on),
            CHECK (temp_min_x10 <= temp_max_x10)
        );
        CREATE INDEX idx_weather_block
            ON weather_observations(block_id, observed_on);

        CREATE TABLE phenology_events (
            id INTEGER PRIMARY KEY,
            planting_id INTEGER NOT NULL REFERENCES plantings(id),
            season INTEGER NOT NULL CHECK (season BETWEEN 1900 AND 2100),
            stage TEXT NOT NULL CHECK (stage IN ('dormant', 'budburst',
                'shoot_growth', 'flowering', 'fruit_set', 'veraison',
                'ripening', 'harvest', 'post_harvest')),
            observed_on TEXT NOT NULL,
            pct_vines_x10 INTEGER
                CHECK (pct_vines_x10 IS NULL
                       OR pct_vines_x10 BETWEEN 0 AND 1000),
            observer TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (planting_id, season, stage)
        );
        CREATE INDEX idx_phenology_planting
            ON phenology_events(planting_id, season);

        CREATE TABLE frost_alerts (
            id INTEGER PRIMARY KEY,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            forecast_on TEXT NOT NULL,
            forecast_min_x10 INTEGER NOT NULL
                CHECK (forecast_min_x10 BETWEEN -300 AND 20),
            actual_min_x10 INTEGER
                CHECK (actual_min_x10 IS NULL
                       OR actual_min_x10 BETWEEN -300 AND 600),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'acknowledged', 'resolved')),
            mitigation TEXT NOT NULL DEFAULT '',
            damage TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_frost_block ON frost_alerts(block_id, status);
        """,
    ),
    (
        11,
        """
        CREATE TABLE equipment (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'other'
                CHECK (kind IN ('tractor', 'sprayer', 'harvester',
                    'press', 'pump', 'forklift', 'other')),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'maintenance', 'retired')),
            acquired_on TEXT,
            service_interval_days INTEGER
                CHECK (service_interval_days IS NULL
                       OR service_interval_days BETWEEN 1 AND 3650),
            last_serviced_on TEXT,
            meter_hours_x10 INTEGER
                CHECK (meter_hours_x10 IS NULL OR meter_hours_x10 >= 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_equipment_status ON equipment(status, kind);

        CREATE TABLE maintenance_records (
            id INTEGER PRIMARY KEY,
            equipment_id INTEGER NOT NULL REFERENCES equipment(id),
            kind TEXT NOT NULL
                CHECK (kind IN ('service', 'repair', 'inspection')),
            on_date TEXT NOT NULL,
            cost_cents INTEGER NOT NULL DEFAULT 0 CHECK (cost_cents >= 0),
            meter_hours_x10 INTEGER
                CHECK (meter_hours_x10 IS NULL OR meter_hours_x10 >= 0),
            technician TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_maintenance_equipment
            ON maintenance_records(equipment_id, on_date);

        CREATE TABLE tasks (
            id INTEGER PRIMARY KEY,
            title TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'other'
                CHECK (kind IN ('vineyard', 'cellar', 'maintenance',
                    'harvest', 'other')),
            block_id INTEGER REFERENCES blocks(id),
            equipment_id INTEGER REFERENCES equipment(id),
            assignee TEXT NOT NULL DEFAULT '',
            priority TEXT NOT NULL DEFAULT 'normal'
                CHECK (priority IN ('low', 'normal', 'high', 'urgent')),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'in_progress', 'done',
                    'cancelled')),
            due_on TEXT,
            estimate_minutes INTEGER
                CHECK (estimate_minutes IS NULL OR estimate_minutes > 0),
            completed_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_tasks_status ON tasks(status, due_on);
        CREATE INDEX idx_tasks_equipment ON tasks(equipment_id, status);
        """,
    ),
    (
        12,
        """
        CREATE TABLE club_memberships (
            id INTEGER PRIMARY KEY,
            customer_id INTEGER NOT NULL UNIQUE REFERENCES customers(id),
            tier TEXT NOT NULL DEFAULT 'classic'
                CHECK (tier IN ('classic', 'reserve', 'collector')),
            discount_pct_x100 INTEGER NOT NULL
                CHECK (discount_pct_x100 BETWEEN 0 AND 10000),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'paused', 'cancelled')),
            joined_on TEXT NOT NULL,
            cases_per_shipment INTEGER NOT NULL DEFAULT 1
                CHECK (cases_per_shipment > 0),
            shipments_per_year INTEGER NOT NULL DEFAULT 4
                CHECK (shipments_per_year BETWEEN 1 AND 12),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_club_status ON club_memberships(status, tier);

        CREATE TABLE club_shipments (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            membership_id INTEGER NOT NULL REFERENCES club_memberships(id),
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'packed', 'shipped',
                    'cancelled')),
            planned_on TEXT,
            shipped_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_club_shipments_member
            ON club_shipments(membership_id, status);

        CREATE TABLE club_shipment_lines (
            id INTEGER PRIMARY KEY,
            shipment_id INTEGER NOT NULL REFERENCES club_shipments(id),
            stock_id INTEGER NOT NULL REFERENCES finished_stock(id),
            cases INTEGER NOT NULL CHECK (cases > 0),
            unit_price_cents INTEGER NOT NULL
                CHECK (unit_price_cents >= 0),
            created_at TEXT NOT NULL,
            UNIQUE (shipment_id, stock_id)
        );
        CREATE INDEX idx_club_lines_shipment
            ON club_shipment_lines(shipment_id);

        CREATE TABLE tastings (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            title TEXT NOT NULL,
            on_date TEXT NOT NULL,
            host TEXT NOT NULL DEFAULT '',
            capacity INTEGER NOT NULL CHECK (capacity BETWEEN 1 AND 1000),
            fee_cents INTEGER NOT NULL DEFAULT 0 CHECK (fee_cents >= 0),
            status TEXT NOT NULL DEFAULT 'scheduled'
                CHECK (status IN ('scheduled', 'completed', 'cancelled')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_tastings_date ON tastings(on_date, status);

        CREATE TABLE tasting_bookings (
            id INTEGER PRIMARY KEY,
            tasting_id INTEGER NOT NULL REFERENCES tastings(id),
            customer_id INTEGER REFERENCES customers(id),
            guest_name TEXT NOT NULL,
            seats INTEGER NOT NULL CHECK (seats > 0),
            status TEXT NOT NULL DEFAULT 'booked'
                CHECK (status IN ('booked', 'attended', 'no_show',
                    'cancelled')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_tasting_bookings
            ON tasting_bookings(tasting_id, status);

        CREATE TABLE tasting_wines (
            id INTEGER PRIMARY KEY,
            tasting_id INTEGER NOT NULL REFERENCES tastings(id),
            stock_id INTEGER NOT NULL REFERENCES finished_stock(id),
            bottles_opened INTEGER NOT NULL CHECK (bottles_opened > 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (tasting_id, stock_id)
        );
        CREATE INDEX idx_tasting_wines ON tasting_wines(tasting_id);
        """,
    ),
    (
        13,
        """
        CREATE TABLE compliance_returns (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            kind TEXT NOT NULL DEFAULT 'monthly'
                CHECK (kind IN ('monthly', 'quarterly', 'annual',
                    'custom')),
            period_start TEXT NOT NULL,
            period_end TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'filed', 'accepted',
                    'rejected')),
            duty_rate_cents_per_litre INTEGER NOT NULL DEFAULT 0
                CHECK (duty_rate_cents_per_litre >= 0),
            filed_on TEXT,
            reference TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (period_end >= period_start)
        );
        CREATE INDEX idx_compliance_period
            ON compliance_returns(period_start, period_end, status);

        CREATE TABLE compliance_lines (
            id INTEGER PRIMARY KEY,
            return_id INTEGER NOT NULL
                REFERENCES compliance_returns(id),
            category TEXT NOT NULL
                CHECK (category IN ('bottled', 'bottling_loss',
                    'trade_dispatch', 'club_dispatch',
                    'tasting_pour')),
            computed_ml INTEGER NOT NULL DEFAULT 0
                CHECK (computed_ml >= 0),
            declared_ml INTEGER
                CHECK (declared_ml IS NULL OR declared_ml >= 0),
            bottles INTEGER NOT NULL DEFAULT 0 CHECK (bottles >= 0),
            cases INTEGER NOT NULL DEFAULT 0 CHECK (cases >= 0),
            sources INTEGER NOT NULL DEFAULT 0 CHECK (sources >= 0),
            created_at TEXT NOT NULL,
            UNIQUE (return_id, category)
        );
        CREATE INDEX idx_compliance_lines_return
            ON compliance_lines(return_id, category);
        """,
    ),
    (
        14,
        """
        CREATE TABLE vineyard_work (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            planting_id INTEGER REFERENCES plantings(id),
            kind TEXT NOT NULL
                CHECK (kind IN ('pruning', 'shoot_thinning',
                    'leaf_removal', 'hedging', 'tying', 'suckering',
                    'cover_crop', 'fertilising', 'irrigation',
                    'other')),
            on_date TEXT NOT NULL,
            row_start INTEGER CHECK (row_start IS NULL OR row_start >= 1),
            row_end INTEGER
                CHECK (row_end IS NULL OR row_end >= row_start),
            water_ml INTEGER NOT NULL DEFAULT 0 CHECK (water_ml >= 0),
            method TEXT NOT NULL DEFAULT ''
                CHECK (method IN ('', 'drip', 'sprinkler', 'furrow',
                    'flood', 'manual')),
            soil_moisture_before_x10 INTEGER
                CHECK (soil_moisture_before_x10 IS NULL
                       OR soil_moisture_before_x10 BETWEEN 0 AND 1000),
            soil_moisture_after_x10 INTEGER
                CHECK (soil_moisture_after_x10 IS NULL
                       OR soil_moisture_after_x10 BETWEEN 0 AND 1000),
            crew_hours_x10 INTEGER NOT NULL DEFAULT 0
                CHECK (crew_hours_x10 >= 0),
            cost_cents INTEGER NOT NULL DEFAULT 0
                CHECK (cost_cents >= 0),
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (kind != 'irrigation' OR water_ml > 0),
            CHECK (kind = 'irrigation' OR water_ml = 0)
        );
        CREATE INDEX idx_work_block
            ON vineyard_work(block_id, on_date, kind);
        CREATE INDEX idx_work_planting
            ON vineyard_work(planting_id, on_date);
        """,
    ),
    (
        15,
        """
        CREATE TABLE crop_estimates (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            planting_id INTEGER REFERENCES plantings(id),
            season INTEGER NOT NULL CHECK (season BETWEEN 1900 AND 2100),
            estimated_on TEXT NOT NULL,
            method TEXT NOT NULL DEFAULT 'bunch_count'
                CHECK (method IN ('bunch_count', 'berry_sample',
                    'lag_phase', 'historical')),
            vines_sampled INTEGER NOT NULL CHECK (vines_sampled > 0),
            bunches_per_vine_x10 INTEGER NOT NULL
                CHECK (bunches_per_vine_x10 BETWEEN 0 AND 1000),
            bunch_weight_grams INTEGER NOT NULL
                CHECK (bunch_weight_grams BETWEEN 1 AND 5000),
            target_t_per_ha_x100 INTEGER
                CHECK (target_t_per_ha_x100 IS NULL
                       OR target_t_per_ha_x100 > 0),
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'confirmed', 'superseded',
                    'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_estimates_block
            ON crop_estimates(block_id, season, status);
        CREATE INDEX idx_estimates_planting
            ON crop_estimates(planting_id, season, status);
        """,
    ),
    (
        16,
        """
        CREATE TABLE soil_analyses (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            sampled_on TEXT NOT NULL,
            depth_cm INTEGER NOT NULL DEFAULT 20
                CHECK (depth_cm BETWEEN 5 AND 200),
            ph_x100 INTEGER NOT NULL CHECK (ph_x100 BETWEEN 300 AND 1000),
            organic_matter_x10 INTEGER
                CHECK (organic_matter_x10 IS NULL
                       OR organic_matter_x10 BETWEEN 0 AND 300),
            nitrogen_ppm INTEGER CHECK (nitrogen_ppm IS NULL
                OR nitrogen_ppm BETWEEN 0 AND 1000),
            phosphorus_ppm INTEGER CHECK (phosphorus_ppm IS NULL
                OR phosphorus_ppm BETWEEN 0 AND 1000),
            potassium_ppm INTEGER CHECK (potassium_ppm IS NULL
                OR potassium_ppm BETWEEN 0 AND 5000),
            calcium_ppm INTEGER CHECK (calcium_ppm IS NULL
                OR calcium_ppm BETWEEN 0 AND 20000),
            magnesium_ppm INTEGER CHECK (magnesium_ppm IS NULL
                OR magnesium_ppm BETWEEN 0 AND 5000),
            ec_x100 INTEGER CHECK (ec_x100 IS NULL
                OR ec_x100 BETWEEN 0 AND 2000),
            texture TEXT NOT NULL DEFAULT ''
                CHECK (texture IN ('', 'sand', 'loamy_sand', 'sandy_loam',
                    'loam', 'clay_loam', 'clay', 'silt')),
            lab TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_soil_block
            ON soil_analyses(block_id, sampled_on, status);
        """,
    ),
    (
        17,
        """
        CREATE TABLE spray_programmes (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            season INTEGER NOT NULL CHECK (season BETWEEN 1900 AND 2100),
            expected_harvest_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'active', 'cancelled')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_programmes_block
            ON spray_programmes(block_id, season, status);

        CREATE TABLE spray_programme_steps (
            id INTEGER PRIMARY KEY,
            programme_id INTEGER NOT NULL
                REFERENCES spray_programmes(id),
            seq INTEGER NOT NULL CHECK (seq > 0),
            planned_on TEXT NOT NULL,
            growth_stage TEXT NOT NULL
                CHECK (growth_stage IN ('dormant', 'budburst',
                    'shoot_growth', 'flowering', 'fruit_set', 'veraison',
                    'ripening', 'harvest', 'post_harvest')),
            product TEXT NOT NULL,
            active_ingredient TEXT NOT NULL DEFAULT '',
            target TEXT NOT NULL DEFAULT '',
            rate_ml_per_ha INTEGER
                CHECK (rate_ml_per_ha IS NULL OR rate_ml_per_ha > 0),
            withholding_days INTEGER NOT NULL
                CHECK (withholding_days BETWEEN 0 AND 365),
            spray_id INTEGER REFERENCES spray_applications(id),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (programme_id, seq)
        );
        CREATE INDEX idx_programme_steps
            ON spray_programme_steps(programme_id, planned_on);
        """,
    ),
    (
        18,
        """
        CREATE TABLE supplies (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            category TEXT NOT NULL
                CHECK (category IN ('bottle', 'closure', 'label',
                    'capsule', 'carton', 'yeast', 'nutrient', 'chemical',
                    'filter', 'cleaning', 'other')),
            unit TEXT NOT NULL DEFAULT 'each'
                CHECK (unit IN ('each', 'g', 'kg', 'ml', 'l')),
            reorder_level INTEGER NOT NULL DEFAULT 0
                CHECK (reorder_level >= 0),
            shelf_life_days INTEGER
                CHECK (shelf_life_days IS NULL
                    OR shelf_life_days BETWEEN 1 AND 3650),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'discontinued')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE supply_lots (
            id INTEGER PRIMARY KEY,
            supply_id INTEGER NOT NULL REFERENCES supplies(id),
            lot_code TEXT NOT NULL COLLATE NOCASE,
            received_on TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            unit_cost_cents INTEGER NOT NULL CHECK (unit_cost_cents >= 0),
            expires_on TEXT,
            supplier TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'available'
                CHECK (status IN ('available', 'quarantined', 'void')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (supply_id, lot_code)
        );
        CREATE INDEX idx_supply_lots
            ON supply_lots(supply_id, expires_on, status);

        CREATE TABLE supply_movements (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES supply_lots(id),
            kind TEXT NOT NULL
                CHECK (kind IN ('issue', 'return', 'adjust')),
            quantity INTEGER NOT NULL CHECK (quantity != 0),
            moved_on TEXT NOT NULL,
            reference TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_supply_movements
            ON supply_movements(lot_id, moved_on);
        """,
    ),
    (
        19,
        """
        CREATE TABLE growers (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            region TEXT NOT NULL DEFAULT '',
            contact TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'inactive')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE grape_contracts (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            grower_id INTEGER NOT NULL REFERENCES growers(id),
            variety_id INTEGER NOT NULL REFERENCES varieties(id),
            season INTEGER NOT NULL CHECK (season BETWEEN 1900 AND 2100),
            target_grams INTEGER NOT NULL CHECK (target_grams > 0),
            price_cents_per_kg INTEGER NOT NULL
                CHECK (price_cents_per_kg > 0),
            min_brix_x10 INTEGER
                CHECK (min_brix_x10 IS NULL
                    OR min_brix_x10 BETWEEN 50 AND 400),
            max_brix_x10 INTEGER
                CHECK (max_brix_x10 IS NULL
                    OR max_brix_x10 BETWEEN 50 AND 400),
            discount_bp_per_tenth INTEGER NOT NULL DEFAULT 0
                CHECK (discount_bp_per_tenth BETWEEN 0 AND 10000),
            tolerance_pct INTEGER NOT NULL DEFAULT 10
                CHECK (tolerance_pct BETWEEN 0 AND 100),
            window_start TEXT,
            window_end TEXT,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'active', 'closed',
                    'cancelled')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_contracts_season
            ON grape_contracts(season, status, grower_id);

        CREATE TABLE grape_deliveries (
            id INTEGER PRIMARY KEY,
            contract_id INTEGER NOT NULL REFERENCES grape_contracts(id),
            delivered_on TEXT NOT NULL,
            gross_grams INTEGER NOT NULL CHECK (gross_grams > 0),
            tare_grams INTEGER NOT NULL CHECK (tare_grams >= 0),
            net_grams INTEGER NOT NULL CHECK (net_grams > 0),
            brix_x10 INTEGER
                CHECK (brix_x10 IS NULL OR brix_x10 BETWEEN 50 AND 400),
            ph_x100 INTEGER
                CHECK (ph_x100 IS NULL OR ph_x100 BETWEEN 200 AND 600),
            ta_x100 INTEGER
                CHECK (ta_x100 IS NULL OR ta_x100 BETWEEN 0 AND 3000),
            vehicle TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'accepted', 'rejected')),
            reject_reason TEXT NOT NULL DEFAULT '',
            adjusted_price_cents_per_kg INTEGER
                CHECK (adjusted_price_cents_per_kg IS NULL
                    OR adjusted_price_cents_per_kg >= 0),
            payable_cents INTEGER
                CHECK (payable_cents IS NULL OR payable_cents >= 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_deliveries_contract
            ON grape_deliveries(contract_id, status, delivered_on);
        """,
    ),
    (
        20,
        """
        CREATE TABLE vine_censuses (
            id INTEGER PRIMARY KEY,
            planting_id INTEGER NOT NULL REFERENCES plantings(id),
            counted_on TEXT NOT NULL,
            rows_from INTEGER NOT NULL CHECK (rows_from >= 1),
            rows_to INTEGER NOT NULL CHECK (rows_to >= rows_from),
            vines_expected INTEGER NOT NULL CHECK (vines_expected > 0),
            healthy INTEGER NOT NULL CHECK (healthy >= 0),
            weak INTEGER NOT NULL DEFAULT 0 CHECK (weak >= 0),
            diseased INTEGER NOT NULL DEFAULT 0 CHECK (diseased >= 0),
            dead INTEGER NOT NULL DEFAULT 0 CHECK (dead >= 0),
            missing INTEGER NOT NULL DEFAULT 0 CHECK (missing >= 0),
            counted_by TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_censuses_planting
            ON vine_censuses(planting_id, counted_on, status);

        CREATE TABLE replant_records (
            id INTEGER PRIMARY KEY,
            planting_id INTEGER NOT NULL REFERENCES plantings(id),
            census_id INTEGER REFERENCES vine_censuses(id),
            planted_on TEXT NOT NULL,
            vines INTEGER NOT NULL CHECK (vines > 0),
            rootstock TEXT NOT NULL DEFAULT '',
            cost_cents INTEGER NOT NULL DEFAULT 0 CHECK (cost_cents >= 0),
            status TEXT NOT NULL DEFAULT 'planted'
                CHECK (status IN ('planted', 'established', 'failed')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_replants_planting
            ON replant_records(planting_id, planted_on, status);
        """,
    ),
    (
        21,
        """
        CREATE TABLE sensory_sessions (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            held_on TEXT NOT NULL,
            purpose TEXT NOT NULL DEFAULT 'quality'
                CHECK (purpose IN ('blend', 'release', 'ageing',
                    'quality', 'benchmark')),
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'open', 'closed',
                    'cancelled')),
            min_tasters INTEGER NOT NULL DEFAULT 3
                CHECK (min_tasters BETWEEN 1 AND 50),
            location TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_sensory_sessions
            ON sensory_sessions(status, held_on);

        CREATE TABLE sensory_samples (
            id INTEGER PRIMARY KEY,
            session_id INTEGER NOT NULL REFERENCES sensory_sessions(id),
            lot_id INTEGER REFERENCES wine_lots(id),
            benchmark_name TEXT NOT NULL DEFAULT '',
            blind_code TEXT NOT NULL COLLATE NOCASE,
            position INTEGER NOT NULL CHECK (position >= 1),
            revealed INTEGER NOT NULL DEFAULT 0 CHECK (revealed IN (0, 1)),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK ((lot_id IS NOT NULL) != (benchmark_name != '')),
            UNIQUE (session_id, blind_code),
            UNIQUE (session_id, position)
        );
        CREATE INDEX idx_sensory_samples
            ON sensory_samples(session_id, position);
        CREATE INDEX idx_sensory_samples_lot
            ON sensory_samples(lot_id);

        CREATE TABLE sensory_scores (
            id INTEGER PRIMARY KEY,
            sample_id INTEGER NOT NULL REFERENCES sensory_samples(id),
            taster TEXT NOT NULL COLLATE NOCASE,
            appearance INTEGER NOT NULL CHECK (appearance BETWEEN 0 AND 15),
            aroma INTEGER NOT NULL CHECK (aroma BETWEEN 0 AND 30),
            palate INTEGER NOT NULL CHECK (palate BETWEEN 0 AND 40),
            finish INTEGER NOT NULL CHECK (finish BETWEEN 0 AND 15),
            faults TEXT NOT NULL DEFAULT '',
            verdict TEXT NOT NULL DEFAULT 'hold'
                CHECK (verdict IN ('reject', 'hold', 'ready',
                    'excellent')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (sample_id, taster)
        );
        CREATE INDEX idx_sensory_scores
            ON sensory_scores(sample_id, taster);
        """,
    ),
    (
        22,
        """
        CREATE TABLE crews (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            leader TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'inactive')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE crew_members (
            id INTEGER PRIMARY KEY,
            crew_id INTEGER NOT NULL REFERENCES crews(id),
            name TEXT NOT NULL COLLATE NOCASE,
            role TEXT NOT NULL DEFAULT 'picker'
                CHECK (role IN ('picker', 'driver', 'supervisor')),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'left')),
            joined_on TEXT,
            left_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_crew_members ON crew_members(crew_id, status);

        CREATE TABLE crew_shifts (
            id INTEGER PRIMARY KEY,
            crew_id INTEGER NOT NULL REFERENCES crews(id),
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            pick_id INTEGER REFERENCES harvest_picks(id),
            worked_on TEXT NOT NULL,
            start_minute INTEGER NOT NULL
                CHECK (start_minute BETWEEN 0 AND 1439),
            end_minute INTEGER NOT NULL
                CHECK (end_minute BETWEEN 1 AND 1440),
            break_minutes INTEGER NOT NULL DEFAULT 0
                CHECK (break_minutes >= 0),
            pay_basis TEXT NOT NULL DEFAULT 'piece'
                CHECK (pay_basis IN ('piece', 'hourly', 'mixed')),
            piece_rate_cents_per_kg INTEGER NOT NULL DEFAULT 0
                CHECK (piece_rate_cents_per_kg >= 0),
            hourly_rate_cents INTEGER NOT NULL DEFAULT 0
                CHECK (hourly_rate_cents >= 0),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'closed', 'paid', 'cancelled')),
            paid_on TEXT,
            pay_reference TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (end_minute > start_minute)
        );
        CREATE INDEX idx_crew_shifts
            ON crew_shifts(crew_id, worked_on, status);
        CREATE INDEX idx_crew_shifts_block
            ON crew_shifts(block_id, worked_on);

        CREATE TABLE shift_entries (
            id INTEGER PRIMARY KEY,
            shift_id INTEGER NOT NULL REFERENCES crew_shifts(id),
            member_id INTEGER NOT NULL REFERENCES crew_members(id),
            kg_grams INTEGER NOT NULL DEFAULT 0 CHECK (kg_grams >= 0),
            bins INTEGER NOT NULL DEFAULT 0 CHECK (bins >= 0),
            hours_minutes INTEGER
                CHECK (hours_minutes IS NULL OR hours_minutes > 0),
            bonus_cents INTEGER NOT NULL DEFAULT 0 CHECK (bonus_cents >= 0),
            deduction_cents INTEGER NOT NULL DEFAULT 0
                CHECK (deduction_cents >= 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (shift_id, member_id)
        );
        CREATE INDEX idx_shift_entries ON shift_entries(shift_id);
        """,
    ),
    (
        23,
        """
        CREATE TABLE certifications (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            scheme TEXT NOT NULL
                CHECK (scheme IN ('organic', 'biodynamic', 'sustainable',
                    'appellation', 'food_safety', 'other')),
            certifier TEXT NOT NULL,
            block_id INTEGER REFERENCES blocks(id),
            status TEXT NOT NULL DEFAULT 'applied'
                CHECK (status IN ('applied', 'auditing', 'certified',
                    'suspended', 'lapsed', 'withdrawn')),
            certificate_no TEXT NOT NULL DEFAULT '',
            issued_on TEXT,
            expires_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_certifications
            ON certifications(status, scheme, expires_on);

        CREATE TABLE cert_audits (
            id INTEGER PRIMARY KEY,
            certification_id INTEGER NOT NULL
                REFERENCES certifications(id),
            kind TEXT NOT NULL DEFAULT 'initial'
                CHECK (kind IN ('initial', 'surveillance',
                    'recertification', 'unannounced')),
            scheduled_on TEXT NOT NULL,
            completed_on TEXT,
            auditor TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'scheduled'
                CHECK (status IN ('scheduled', 'in_progress',
                    'completed', 'cancelled')),
            outcome TEXT
                CHECK (outcome IS NULL OR outcome IN
                    ('pass', 'pass_with_findings', 'fail')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_cert_audits
            ON cert_audits(certification_id, status, scheduled_on);

        CREATE TABLE audit_findings (
            id INTEGER PRIMARY KEY,
            audit_id INTEGER NOT NULL REFERENCES cert_audits(id),
            severity TEXT NOT NULL
                CHECK (severity IN ('critical', 'major', 'minor',
                    'observation')),
            clause TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL,
            owner TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'in_progress', 'resolved',
                    'verified')),
            raised_on TEXT NOT NULL,
            due_on TEXT,
            evidence TEXT NOT NULL DEFAULT '',
            resolved_on TEXT,
            resolved_by TEXT NOT NULL DEFAULT '',
            verified_on TEXT,
            verified_by TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_audit_findings
            ON audit_findings(audit_id, status, severity, due_on);
        """,
    ),
    (
        24,
        """
        CREATE TABLE nursery_batches (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            variety_id INTEGER NOT NULL REFERENCES varieties(id),
            clone TEXT NOT NULL DEFAULT '',
            rootstock TEXT NOT NULL DEFAULT '',
            method TEXT NOT NULL DEFAULT 'grafted'
                CHECK (method IN ('grafted', 'own_rooted')),
            source_block_id INTEGER REFERENCES blocks(id),
            status TEXT NOT NULL DEFAULT 'collected'
                CHECK (status IN ('collected', 'callusing', 'planted',
                    'growing', 'graded', 'dispatched', 'failed',
                    'closed')),
            quantity_started INTEGER NOT NULL CHECK (quantity_started > 0),
            quantity_struck INTEGER
                CHECK (quantity_struck IS NULL OR quantity_struck >= 0),
            quantity_first INTEGER NOT NULL DEFAULT 0
                CHECK (quantity_first >= 0),
            quantity_second INTEGER NOT NULL DEFAULT 0
                CHECK (quantity_second >= 0),
            quantity_culled INTEGER NOT NULL DEFAULT 0
                CHECK (quantity_culled >= 0),
            dispatched_first INTEGER NOT NULL DEFAULT 0
                CHECK (dispatched_first >= 0),
            dispatched_second INTEGER NOT NULL DEFAULT 0
                CHECK (dispatched_second >= 0),
            collected_on TEXT NOT NULL,
            graded_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (quantity_struck IS NULL
                   OR quantity_struck <= quantity_started),
            CHECK (dispatched_first <= quantity_first),
            CHECK (dispatched_second <= quantity_second)
        );
        CREATE INDEX idx_nursery_batches
            ON nursery_batches(status, variety_id, collected_on);

        CREATE TABLE nursery_dispatches (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES nursery_batches(id),
            block_id INTEGER REFERENCES blocks(id),
            destination TEXT NOT NULL DEFAULT '',
            grade TEXT NOT NULL CHECK (grade IN ('first', 'second')),
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            dispatched_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_nursery_dispatches
            ON nursery_dispatches(batch_id, dispatched_on);
        """,
    ),
    (
        25,
        """
        CREATE TABLE water_sources (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL
                CHECK (kind IN ('bore', 'dam', 'river', 'mains',
                    'recycled')),
            licence_no TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'restricted', 'retired')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_water_sources
            ON water_sources(status, kind);

        CREATE TABLE water_allocations (
            id INTEGER PRIMARY KEY,
            source_id INTEGER NOT NULL REFERENCES water_sources(id),
            season_year INTEGER NOT NULL
                CHECK (season_year BETWEEN 2000 AND 2100),
            allocated_kl INTEGER NOT NULL CHECK (allocated_kl > 0),
            carryover_kl INTEGER NOT NULL DEFAULT 0
                CHECK (carryover_kl >= 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (source_id, season_year)
        );
        CREATE INDEX idx_water_allocations
            ON water_allocations(source_id, season_year);

        CREATE TABLE water_uses (
            id INTEGER PRIMARY KEY,
            source_id INTEGER NOT NULL REFERENCES water_sources(id),
            block_id INTEGER REFERENCES blocks(id),
            used_on TEXT NOT NULL,
            quantity_kl INTEGER NOT NULL CHECK (quantity_kl > 0),
            purpose TEXT NOT NULL DEFAULT 'irrigation'
                CHECK (purpose IN ('irrigation', 'frost_protection',
                    'cellar', 'amenity', 'other')),
            meter_kl INTEGER
                CHECK (meter_kl IS NULL OR meter_kl >= 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_water_uses
            ON water_uses(source_id, used_on);
        CREATE INDEX idx_water_uses_block
            ON water_uses(block_id, used_on);
        """,
    ),
    (
        26,
        """
        CREATE TABLE export_consignments (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            customer_id INTEGER NOT NULL REFERENCES customers(id),
            market TEXT NOT NULL,
            incoterm TEXT NOT NULL DEFAULT 'fob'
                CHECK (incoterm IN ('exw', 'fca', 'fob', 'cfr', 'cif',
                    'dap', 'ddp')),
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'packing', 'ready',
                    'dispatched', 'arrived', 'cancelled')),
            freight_cents INTEGER NOT NULL DEFAULT 0
                CHECK (freight_cents >= 0),
            dispatched_on TEXT,
            arrived_on TEXT,
            cancel_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_export_consignments
            ON export_consignments(status, market, customer_id);

        CREATE TABLE export_lines (
            id INTEGER PRIMARY KEY,
            consignment_id INTEGER NOT NULL
                REFERENCES export_consignments(id),
            stock_id INTEGER NOT NULL REFERENCES finished_stock(id),
            cases INTEGER NOT NULL CHECK (cases > 0),
            price_per_case_cents INTEGER NOT NULL DEFAULT 0
                CHECK (price_per_case_cents >= 0),
            created_at TEXT NOT NULL,
            UNIQUE (consignment_id, stock_id)
        );
        CREATE INDEX idx_export_lines
            ON export_lines(consignment_id, stock_id);

        CREATE TABLE export_documents (
            id INTEGER PRIMARY KEY,
            consignment_id INTEGER NOT NULL
                REFERENCES export_consignments(id),
            kind TEXT NOT NULL
                CHECK (kind IN ('certificate_of_origin',
                    'health_certificate', 'lab_analysis',
                    'bill_of_lading', 'packing_list',
                    'commercial_invoice', 'phytosanitary')),
            required INTEGER NOT NULL DEFAULT 1
                CHECK (required IN (0, 1)),
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'issued')),
            reference TEXT NOT NULL DEFAULT '',
            issued_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (consignment_id, kind)
        );
        CREATE INDEX idx_export_documents
            ON export_documents(consignment_id, status, kind);
        """,
    ),
    (
        27,
        """
        CREATE TABLE sparkling_batches (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            method TEXT NOT NULL DEFAULT 'traditional'
                CHECK (method IN ('traditional', 'transfer',
                    'ancestral')),
            status TEXT NOT NULL DEFAULT 'tirage'
                CHECK (status IN ('tirage', 'ageing_on_lees',
                    'riddling', 'disgorged', 'finished', 'cancelled')),
            bottles_filled INTEGER NOT NULL CHECK (bottles_filled > 0),
            bottle_ml INTEGER NOT NULL
                CHECK (bottle_ml BETWEEN 100 AND 15000),
            tirage_on TEXT NOT NULL,
            yeast_g_per_l_x100 INTEGER NOT NULL DEFAULT 0
                CHECK (yeast_g_per_l_x100 >= 0),
            sugar_g_per_l_x100 INTEGER NOT NULL DEFAULT 0
                CHECK (sugar_g_per_l_x100 >= 0),
            target_pressure_bar_x10 INTEGER NOT NULL DEFAULT 60
                CHECK (target_pressure_bar_x10 BETWEEN 10 AND 100),
            min_lees_months INTEGER NOT NULL DEFAULT 9
                CHECK (min_lees_months BETWEEN 0 AND 240),
            lees_override_reason TEXT NOT NULL DEFAULT '',
            disgorged_bottles INTEGER NOT NULL DEFAULT 0
                CHECK (disgorged_bottles >= 0),
            disgorged_on TEXT,
            dosage_g_per_l_x100 INTEGER
                CHECK (dosage_g_per_l_x100 IS NULL
                       OR dosage_g_per_l_x100 >= 0),
            sweetness TEXT
                CHECK (sweetness IS NULL OR sweetness IN
                    ('brut_nature', 'extra_brut', 'brut', 'extra_dry',
                     'dry', 'demi_sec', 'doux')),
            closure TEXT
                CHECK (closure IS NULL OR closure IN
                    ('cork', 'crown', 'screwcap', 'glass_stopper')),
            finished_on TEXT,
            cancelled_on TEXT,
            cancel_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_sparkling_batches
            ON sparkling_batches(status, lot_id, tirage_on);

        CREATE TABLE sparkling_riddling (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES sparkling_batches(id),
            riddled_on TEXT NOT NULL,
            method TEXT NOT NULL
                CHECK (method IN ('hand', 'gyropalette')),
            bottles_turned INTEGER NOT NULL CHECK (bottles_turned > 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_sparkling_riddling
            ON sparkling_riddling(batch_id, riddled_on);

        CREATE TABLE sparkling_pressure (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES sparkling_batches(id),
            read_on TEXT NOT NULL,
            pressure_bar_x10 INTEGER NOT NULL
                CHECK (pressure_bar_x10 BETWEEN 0 AND 150),
            sample_bottles INTEGER NOT NULL DEFAULT 1
                CHECK (sample_bottles > 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_sparkling_pressure
            ON sparkling_pressure(batch_id, read_on);

        CREATE TABLE sparkling_losses (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES sparkling_batches(id),
            stage TEXT NOT NULL
                CHECK (stage IN ('tirage', 'ageing_on_lees',
                    'riddling', 'disgorging')),
            kind TEXT NOT NULL
                CHECK (kind IN ('breakage', 'leakage', 'oxidised',
                    'sample', 'cancelled', 'other')),
            bottles INTEGER NOT NULL CHECK (bottles > 0),
            reason TEXT NOT NULL,
            recorded_on TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_sparkling_losses
            ON sparkling_losses(batch_id, stage, kind);

        CREATE TABLE sparkling_disgorgements (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES sparkling_batches(id),
            disgorged_on TEXT NOT NULL,
            bottles INTEGER NOT NULL CHECK (bottles > 0),
            dosage_g_per_l_x100 INTEGER NOT NULL
                CHECK (dosage_g_per_l_x100 >= 0),
            sweetness TEXT NOT NULL
                CHECK (sweetness IN ('brut_nature', 'extra_brut',
                    'brut', 'extra_dry', 'dry', 'demi_sec', 'doux')),
            closure TEXT NOT NULL
                CHECK (closure IN ('cork', 'crown', 'screwcap',
                    'glass_stopper')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_sparkling_disgorgements
            ON sparkling_disgorgements(batch_id, disgorged_on);
        """,
    ),
    (
        28,
        """
        CREATE TABLE customer_returns (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            order_id INTEGER NOT NULL REFERENCES orders(id),
            reason_kind TEXT NOT NULL DEFAULT 'other'
                CHECK (reason_kind IN ('corked', 'faulty', 'damaged',
                    'wrong_item', 'over_supply', 'recall', 'other')),
            status TEXT NOT NULL DEFAULT 'requested'
                CHECK (status IN ('requested', 'received',
                    'inspected', 'credited', 'rejected', 'cancelled')),
            requested_on TEXT,
            received_on TEXT,
            inspected_on TEXT,
            credited_on TEXT,
            close_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_customer_returns
            ON customer_returns(status, order_id, reason_kind);

        CREATE TABLE return_lines (
            id INTEGER PRIMARY KEY,
            return_id INTEGER NOT NULL
                REFERENCES customer_returns(id),
            stock_id INTEGER NOT NULL REFERENCES finished_stock(id),
            cases INTEGER NOT NULL CHECK (cases > 0),
            condition TEXT
                CHECK (condition IS NULL OR condition IN
                    ('resaleable', 'damaged', 'faulty', 'quarantine')),
            disposition TEXT NOT NULL DEFAULT 'pending'
                CHECK (disposition IN ('pending', 'restocked',
                    'destroyed', 'quarantined', 'released_restocked',
                    'released_destroyed')),
            credited_cases INTEGER NOT NULL DEFAULT 0
                CHECK (credited_cases >= 0
                       AND credited_cases <= cases),
            inspected_on TEXT,
            created_at TEXT NOT NULL,
            UNIQUE (return_id, stock_id)
        );
        CREATE INDEX idx_return_lines
            ON return_lines(return_id, stock_id, disposition);

        CREATE TABLE credit_notes (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            return_id INTEGER NOT NULL
                REFERENCES customer_returns(id),
            invoice_id INTEGER REFERENCES invoices(id),
            issued_on TEXT NOT NULL,
            gross_cents INTEGER NOT NULL CHECK (gross_cents >= 0),
            discount_cents INTEGER NOT NULL DEFAULT 0
                CHECK (discount_cents >= 0),
            net_cents INTEGER NOT NULL CHECK (net_cents >= 0),
            tax_cents INTEGER NOT NULL DEFAULT 0
                CHECK (tax_cents >= 0),
            total_cents INTEGER NOT NULL CHECK (total_cents >= 0),
            applied_cents INTEGER NOT NULL DEFAULT 0
                CHECK (applied_cents >= 0),
            refund_due_cents INTEGER NOT NULL DEFAULT 0
                CHECK (refund_due_cents >= 0),
            status TEXT NOT NULL
                CHECK (status IN ('applied', 'partially_applied',
                    'refund_due', 'account_credit')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_credit_notes
            ON credit_notes(return_id, invoice_id, status);

        CREATE TABLE credit_note_lines (
            id INTEGER PRIMARY KEY,
            credit_note_id INTEGER NOT NULL
                REFERENCES credit_notes(id),
            return_line_id INTEGER NOT NULL
                REFERENCES return_lines(id),
            cases INTEGER NOT NULL CHECK (cases > 0),
            unit_price_cents INTEGER NOT NULL
                CHECK (unit_price_cents >= 0),
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_credit_note_lines
            ON credit_note_lines(credit_note_id, return_line_id);
        """,
    ),
    (
        29,
        """
        CREATE TABLE barrels (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            cooperage TEXT NOT NULL,
            oak_origin TEXT NOT NULL DEFAULT 'french'
                CHECK (oak_origin IN ('french', 'american',
                    'hungarian', 'other')),
            toast TEXT NOT NULL DEFAULT 'medium'
                CHECK (toast IN ('light', 'medium', 'medium_plus',
                    'heavy', 'untoasted')),
            capacity_ml INTEGER NOT NULL CHECK (capacity_ml > 0),
            purchased_on TEXT NOT NULL,
            cost_cents INTEGER NOT NULL DEFAULT 0
                CHECK (cost_cents >= 0),
            life_years INTEGER NOT NULL DEFAULT 5
                CHECK (life_years BETWEEN 1 AND 50),
            status TEXT NOT NULL DEFAULT 'new'
                CHECK (status IN ('new', 'filled', 'empty_clean',
                    'empty_dirty', 'repair', 'retired')),
            retired_on TEXT,
            retire_reason TEXT NOT NULL DEFAULT '',
            salvage_cents INTEGER NOT NULL DEFAULT 0
                CHECK (salvage_cents >= 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_barrels
            ON barrels(status, oak_origin, toast);

        CREATE TABLE barrel_fills (
            id INTEGER PRIMARY KEY,
            barrel_id INTEGER NOT NULL REFERENCES barrels(id),
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            filled_on TEXT NOT NULL,
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            emptied_on TEXT,
            recovered_ml INTEGER
                CHECK (recovered_ml IS NULL OR recovered_ml >= 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_barrel_fills
            ON barrel_fills(barrel_id, emptied_on);
        CREATE INDEX idx_barrel_fills_lot
            ON barrel_fills(lot_id, emptied_on);

        CREATE TABLE barrel_sanitation (
            id INTEGER PRIMARY KEY,
            barrel_id INTEGER NOT NULL REFERENCES barrels(id),
            sanitised_on TEXT NOT NULL,
            method TEXT NOT NULL
                CHECK (method IN ('steam', 'sulfur', 'ozone',
                    'water', 'citric')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_barrel_sanitation
            ON barrel_sanitation(barrel_id, sanitised_on);

        CREATE TABLE barrel_repairs (
            id INTEGER PRIMARY KEY,
            barrel_id INTEGER NOT NULL REFERENCES barrels(id),
            started_on TEXT NOT NULL,
            completed_on TEXT,
            description TEXT NOT NULL,
            cost_cents INTEGER NOT NULL DEFAULT 0
                CHECK (cost_cents >= 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_barrel_repairs
            ON barrel_repairs(barrel_id, completed_on);
        """,
    ),
    (
        30,
        """
        CREATE TABLE wine_shows (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            region TEXT NOT NULL DEFAULT '',
            entry_deadline TEXT NOT NULL,
            judging_on TEXT NOT NULL,
            results_on TEXT,
            entry_fee_cents INTEGER NOT NULL DEFAULT 0
                CHECK (entry_fee_cents >= 0),
            bottles_required INTEGER NOT NULL DEFAULT 4
                CHECK (bottles_required BETWEEN 1 AND 48),
            gold_x10 INTEGER NOT NULL DEFAULT 950
                CHECK (gold_x10 BETWEEN 0 AND 1000),
            silver_x10 INTEGER NOT NULL DEFAULT 900
                CHECK (silver_x10 BETWEEN 0 AND 1000),
            bronze_x10 INTEGER NOT NULL DEFAULT 850
                CHECK (bronze_x10 BETWEEN 0 AND 1000),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'closed', 'judged',
                    'cancelled')),
            cancel_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (gold_x10 > silver_x10
                AND silver_x10 > bronze_x10)
        );
        CREATE INDEX idx_wine_shows
            ON wine_shows(status, entry_deadline);

        CREATE TABLE show_entries (
            id INTEGER PRIMARY KEY,
            show_id INTEGER NOT NULL REFERENCES wine_shows(id),
            stock_id INTEGER NOT NULL REFERENCES finished_stock(id),
            class_name TEXT NOT NULL,
            entered_on TEXT NOT NULL,
            fee_cents INTEGER NOT NULL DEFAULT 0
                CHECK (fee_cents >= 0),
            fee_paid_cents INTEGER NOT NULL DEFAULT 0
                CHECK (fee_paid_cents >= 0),
            fee_waived INTEGER NOT NULL DEFAULT 0
                CHECK (fee_waived IN (0, 1)),
            waive_reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'entered'
                CHECK (status IN ('entered', 'shipped', 'judged',
                    'withdrawn')),
            shipped_on TEXT,
            bottles_sent INTEGER NOT NULL DEFAULT 0
                CHECK (bottles_sent >= 0),
            judged_on TEXT,
            score_x10 INTEGER
                CHECK (score_x10 IS NULL
                    OR score_x10 BETWEEN 0 AND 1000),
            trophy INTEGER NOT NULL DEFAULT 0
                CHECK (trophy IN (0, 1)),
            judge_notes TEXT NOT NULL DEFAULT '',
            withdraw_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_show_entries
            ON show_entries(show_id, status);
        CREATE INDEX idx_show_entries_stock
            ON show_entries(stock_id, status);
        """,
    ),
    (
        31,
        """
        CREATE TABLE chemicals (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            hazard_class TEXT NOT NULL DEFAULT 'none'
                CHECK (hazard_class IN ('acid', 'alkali', 'oxidiser',
                    'flammable', 'toxic', 'corrosive',
                    'environmental', 'none')),
            signal_word TEXT NOT NULL DEFAULT 'warning'
                CHECK (signal_word IN ('danger', 'warning', 'none')),
            location TEXT NOT NULL,
            sds_on TEXT NOT NULL,
            sds_review_months INTEGER NOT NULL DEFAULT 60
                CHECK (sds_review_months BETWEEN 1 AND 240),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'archived')),
            override_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_chemicals
            ON chemicals(status, location, hazard_class);

        CREATE TABLE safety_incidents (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            occurred_on TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'near_miss'
                CHECK (kind IN ('injury', 'near_miss', 'spill',
                    'property_damage', 'environmental')),
            severity TEXT NOT NULL DEFAULT 'minor'
                CHECK (severity IN ('minor', 'moderate', 'serious',
                    'critical')),
            location TEXT NOT NULL DEFAULT '',
            block_id INTEGER REFERENCES blocks(id),
            chemical_id INTEGER REFERENCES chemicals(id),
            person TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL,
            lost_time_days INTEGER NOT NULL DEFAULT 0
                CHECK (lost_time_days >= 0),
            status TEXT NOT NULL DEFAULT 'reported'
                CHECK (status IN ('reported', 'investigating',
                    'actions_open', 'closed')),
            root_cause TEXT NOT NULL DEFAULT '',
            closed_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_safety_incidents
            ON safety_incidents(status, severity, occurred_on);
        CREATE INDEX idx_safety_incidents_chemical
            ON safety_incidents(chemical_id, status);

        CREATE TABLE corrective_actions (
            id INTEGER PRIMARY KEY,
            incident_id INTEGER NOT NULL
                REFERENCES safety_incidents(id),
            description TEXT NOT NULL,
            owner TEXT NOT NULL,
            due_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'done', 'verified')),
            done_on TEXT,
            done_by TEXT NOT NULL DEFAULT '',
            evidence TEXT NOT NULL DEFAULT '',
            verified_on TEXT,
            verified_by TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_corrective_actions
            ON corrective_actions(incident_id, status, due_on);
        """,
    ),
    (
        32,
        """
        CREATE TABLE price_lists (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            channel TEXT NOT NULL DEFAULT 'trade'
                CHECK (channel IN ('trade', 'retail', 'club',
                    'export', 'cellar_door')),
            effective_from TEXT NOT NULL,
            effective_to TEXT,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'active', 'archived')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_price_lists
            ON price_lists(channel, status, effective_from);

        CREATE TABLE price_lines (
            id INTEGER PRIMARY KEY,
            list_id INTEGER NOT NULL REFERENCES price_lists(id),
            stock_id INTEGER NOT NULL REFERENCES finished_stock(id),
            min_cases INTEGER NOT NULL DEFAULT 1
                CHECK (min_cases > 0),
            case_price_cents INTEGER NOT NULL
                CHECK (case_price_cents > 0),
            created_at TEXT NOT NULL,
            UNIQUE (list_id, stock_id, min_cases)
        );
        CREATE INDEX idx_price_lines
            ON price_lines(list_id, stock_id, min_cases);

        CREATE TABLE promotions (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            channel TEXT NOT NULL DEFAULT 'trade'
                CHECK (channel IN ('trade', 'retail', 'club',
                    'export', 'cellar_door')),
            stock_id INTEGER REFERENCES finished_stock(id),
            percent_off INTEGER NOT NULL
                CHECK (percent_off BETWEEN 1 AND 90),
            min_cases INTEGER NOT NULL DEFAULT 1
                CHECK (min_cases > 0),
            starts_on TEXT NOT NULL,
            ends_on TEXT,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'cancelled')),
            cancel_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_promotions
            ON promotions(channel, status, starts_on);
        """,
    ),
    (
        33,
        """
        CREATE TABLE gift_cards (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            kind TEXT NOT NULL DEFAULT 'gift_card'
                CHECK (kind IN ('gift_card', 'voucher')),
            initial_cents INTEGER NOT NULL CHECK (initial_cents >= 0),
            balance_cents INTEGER NOT NULL DEFAULT 0
                CHECK (balance_cents >= 0),
            issued_on TEXT NOT NULL,
            expires_on TEXT NOT NULL,
            purchaser_id INTEGER REFERENCES customers(id),
            recipient TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'frozen', 'voided',
                    'expired')),
            frozen_reason TEXT NOT NULL DEFAULT '',
            void_reason TEXT NOT NULL DEFAULT '',
            replaces_id INTEGER REFERENCES gift_cards(id),
            replaced_by_id INTEGER REFERENCES gift_cards(id),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_gift_cards
            ON gift_cards(status, expires_on);

        CREATE TABLE gift_card_txns (
            id INTEGER PRIMARY KEY,
            card_id INTEGER NOT NULL REFERENCES gift_cards(id),
            kind TEXT NOT NULL
                CHECK (kind IN ('issue', 'redeem', 'top_up', 'refund',
                    'void_writeoff', 'expire_writeoff',
                    'replace_out', 'replace_in')),
            amount_cents INTEGER NOT NULL,
            balance_after_cents INTEGER NOT NULL
                CHECK (balance_after_cents >= 0),
            reference TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_on TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_gift_card_txns
            ON gift_card_txns(card_id, id);
        """,
    ),
    (
        34,
        """
        CREATE TABLE futures_campaigns (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            case_price_cents INTEGER NOT NULL
                CHECK (case_price_cents > 0),
            cases_offered INTEGER NOT NULL CHECK (cases_offered > 0),
            opens_on TEXT NOT NULL,
            closes_on TEXT NOT NULL,
            delivery_from TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'open', 'closed',
                    'cancelled')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_futures_campaigns
            ON futures_campaigns(status, closes_on);

        CREATE TABLE futures_allocations (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            campaign_id INTEGER NOT NULL
                REFERENCES futures_campaigns(id),
            customer_id INTEGER NOT NULL REFERENCES customers(id),
            cases_offered INTEGER NOT NULL CHECK (cases_offered > 0),
            cases_accepted INTEGER
                CHECK (cases_accepted IS NULL OR cases_accepted > 0),
            case_price_cents INTEGER NOT NULL
                CHECK (case_price_cents > 0),
            status TEXT NOT NULL DEFAULT 'offered'
                CHECK (status IN ('offered', 'accepted', 'declined',
                    'expired', 'fulfilled', 'cancelled')),
            offered_on TEXT NOT NULL,
            responded_on TEXT,
            fulfilled_on TEXT,
            stock_id INTEGER REFERENCES finished_stock(id),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_futures_allocations
            ON futures_allocations(campaign_id, status);

        CREATE TABLE futures_payments (
            id INTEGER PRIMARY KEY,
            allocation_id INTEGER NOT NULL
                REFERENCES futures_allocations(id),
            kind TEXT NOT NULL CHECK (kind IN ('payment', 'refund')),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            method TEXT NOT NULL DEFAULT 'bank',
            reference TEXT NOT NULL DEFAULT '',
            paid_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_futures_payments
            ON futures_payments(allocation_id, id);
        """,
    ),
    (
        35,
        """
        CREATE TABLE insurance_policies (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            insurer TEXT NOT NULL,
            peril TEXT NOT NULL
                CHECK (peril IN ('hail', 'frost', 'fire', 'flood',
                    'drought', 'disease', 'multi_peril')),
            starts_on TEXT NOT NULL,
            ends_on TEXT NOT NULL,
            premium_cents INTEGER NOT NULL CHECK (premium_cents > 0),
            deductible_cents INTEGER NOT NULL DEFAULT 0
                CHECK (deductible_cents >= 0),
            aggregate_limit_cents INTEGER NOT NULL
                CHECK (aggregate_limit_cents > 0),
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'active', 'cancelled',
                    'expired')),
            cancel_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_insurance_policies
            ON insurance_policies(status, ends_on);

        CREATE TABLE policy_blocks (
            id INTEGER PRIMARY KEY,
            policy_id INTEGER NOT NULL
                REFERENCES insurance_policies(id),
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            insured_value_cents INTEGER NOT NULL
                CHECK (insured_value_cents > 0),
            created_at TEXT NOT NULL,
            UNIQUE (policy_id, block_id)
        );
        CREATE INDEX idx_policy_blocks_block
            ON policy_blocks(block_id);

        CREATE TABLE insurance_claims (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            policy_id INTEGER NOT NULL
                REFERENCES insurance_policies(id),
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            peril TEXT NOT NULL
                CHECK (peril IN ('hail', 'frost', 'fire', 'flood',
                    'drought', 'disease')),
            incident_on TEXT NOT NULL,
            filed_on TEXT NOT NULL,
            description TEXT NOT NULL,
            claimed_loss_cents INTEGER NOT NULL
                CHECK (claimed_loss_cents > 0),
            assessed_loss_cents INTEGER
                CHECK (assessed_loss_cents IS NULL
                       OR assessed_loss_cents >= 0),
            assessor TEXT NOT NULL DEFAULT '',
            payout_cents INTEGER
                CHECK (payout_cents IS NULL OR payout_cents > 0),
            status TEXT NOT NULL DEFAULT 'filed'
                CHECK (status IN ('filed', 'assessed', 'approved',
                    'paid', 'denied', 'withdrawn')),
            denial_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_insurance_claims
            ON insurance_claims(policy_id, status);

        CREATE TABLE claim_payments (
            id INTEGER PRIMARY KEY,
            claim_id INTEGER NOT NULL REFERENCES insurance_claims(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            method TEXT NOT NULL DEFAULT 'bank'
                CHECK (method IN ('bank', 'cheque', 'other')),
            reference TEXT NOT NULL DEFAULT '',
            paid_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_claim_payments
            ON claim_payments(claim_id, id);
        """,
    ),
    (
        36,
        """
        CREATE TABLE recalls (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            stock_id INTEGER NOT NULL REFERENCES finished_stock(id),
            reason TEXT NOT NULL
                CHECK (reason IN ('glass_fragments',
                    'microbial_spoilage', 'labelling_error',
                    'undeclared_allergen', 'closure_failure',
                    'chemical_contamination', 'other')),
            severity TEXT NOT NULL DEFAULT 'class_ii'
                CHECK (severity IN ('class_i', 'class_ii',
                    'class_iii')),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'contained', 'closed',
                    'cancelled')),
            opened_on TEXT NOT NULL,
            closed_on TEXT,
            description TEXT NOT NULL,
            regulator_ref TEXT NOT NULL DEFAULT '',
            cases_quarantined INTEGER NOT NULL DEFAULT 0
                CHECK (cases_quarantined >= 0),
            quarantine_disposition TEXT NOT NULL DEFAULT ''
                CHECK (quarantine_disposition IN ('', 'destroyed',
                    'released')),
            cancel_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_recalls ON recalls(status, severity);

        CREATE TABLE recall_notices (
            id INTEGER PRIMARY KEY,
            recall_id INTEGER NOT NULL REFERENCES recalls(id),
            customer_id INTEGER NOT NULL REFERENCES customers(id),
            notified_on TEXT NOT NULL,
            method TEXT NOT NULL DEFAULT 'email',
            acknowledged_on TEXT,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (recall_id, customer_id)
        );

        CREATE TABLE recall_recoveries (
            id INTEGER PRIMARY KEY,
            recall_id INTEGER NOT NULL REFERENCES recalls(id),
            customer_id INTEGER NOT NULL REFERENCES customers(id),
            cases INTEGER NOT NULL CHECK (cases > 0),
            recovered_on TEXT NOT NULL,
            condition TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_recall_recoveries
            ON recall_recoveries(recall_id, customer_id);

        CREATE TABLE recall_writeoffs (
            id INTEGER PRIMARY KEY,
            recall_id INTEGER NOT NULL REFERENCES recalls(id),
            customer_id INTEGER NOT NULL REFERENCES customers(id),
            cases INTEGER NOT NULL CHECK (cases > 0),
            reason TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_recall_writeoffs
            ON recall_writeoffs(recall_id, customer_id);

        CREATE TABLE recall_costs (
            id INTEGER PRIMARY KEY,
            recall_id INTEGER NOT NULL REFERENCES recalls(id),
            kind TEXT NOT NULL
                CHECK (kind IN ('freight', 'destruction', 'refund',
                    'testing', 'notification', 'other')),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            incurred_on TEXT NOT NULL,
            reference TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_recall_costs ON recall_costs(recall_id, id);
        """,
    ),
    (
        37,
        """
        CREATE TABLE discharge_permits (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            authority TEXT NOT NULL,
            discharge_point TEXT NOT NULL,
            starts_on TEXT NOT NULL,
            ends_on TEXT NOT NULL,
            max_daily_volume_l INTEGER NOT NULL
                CHECK (max_daily_volume_l > 0),
            bod_limit_x10 INTEGER NOT NULL CHECK (bod_limit_x10 > 0),
            tss_limit_x10 INTEGER NOT NULL CHECK (tss_limit_x10 > 0),
            ph_min_x100 INTEGER NOT NULL
                CHECK (ph_min_x100 BETWEEN 0 AND 1400),
            ph_max_x100 INTEGER NOT NULL
                CHECK (ph_max_x100 BETWEEN 0 AND 1400),
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'active', 'suspended',
                    'expired')),
            suspension_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (ph_max_x100 > ph_min_x100)
        );
        CREATE INDEX idx_discharge_permits
            ON discharge_permits(status, ends_on);

        CREATE TABLE effluent_discharges (
            id INTEGER PRIMARY KEY,
            permit_id INTEGER NOT NULL
                REFERENCES discharge_permits(id),
            discharged_on TEXT NOT NULL,
            volume_l INTEGER NOT NULL CHECK (volume_l > 0),
            source TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_effluent_discharges
            ON effluent_discharges(permit_id, discharged_on);

        CREATE TABLE effluent_samples (
            id INTEGER PRIMARY KEY,
            permit_id INTEGER NOT NULL
                REFERENCES discharge_permits(id),
            sampled_on TEXT NOT NULL,
            bod_x10 INTEGER CHECK (bod_x10 IS NULL OR bod_x10 >= 0),
            tss_x10 INTEGER CHECK (tss_x10 IS NULL OR tss_x10 >= 0),
            ph_x100 INTEGER
                CHECK (ph_x100 IS NULL
                       OR ph_x100 BETWEEN 0 AND 1400),
            lab TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_effluent_samples
            ON effluent_samples(permit_id, sampled_on);

        CREATE TABLE effluent_breaches (
            id INTEGER PRIMARY KEY,
            sample_id INTEGER NOT NULL
                REFERENCES effluent_samples(id),
            parameter TEXT NOT NULL
                CHECK (parameter IN ('bod', 'tss', 'ph')),
            measured_x INTEGER NOT NULL,
            limit_text TEXT NOT NULL,
            severity TEXT NOT NULL
                CHECK (severity IN ('minor', 'major')),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'acknowledged',
                    'resolved')),
            acknowledged_by TEXT NOT NULL DEFAULT '',
            corrective_action TEXT NOT NULL DEFAULT '',
            resolved_on TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_effluent_breaches
            ON effluent_breaches(status, parameter);
        """,
    ),
    (
        38,
        """
        CREATE TABLE excise_warehouses (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            licence_no TEXT NOT NULL UNIQUE COLLATE NOCASE,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'suspended', 'closed')),
            capacity_ml INTEGER NOT NULL CHECK (capacity_ml > 0),
            guarantee_cents INTEGER NOT NULL CHECK (guarantee_cents >= 0),
            opened_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_excise_warehouses
            ON excise_warehouses(status, code);

        CREATE TABLE excise_movements (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            kind TEXT NOT NULL
                CHECK (kind IN ('receipt', 'transfer', 'removal_domestic',
                    'removal_export', 'removal_destruction')),
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'dispatched', 'received',
                    'cancelled')),
            from_warehouse_id INTEGER REFERENCES excise_warehouses(id),
            to_warehouse_id INTEGER REFERENCES excise_warehouses(id),
            wine TEXT NOT NULL,
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            received_ml INTEGER
                CHECK (received_ml IS NULL OR received_ml >= 0),
            abv_x100 INTEGER NOT NULL
                CHECK (abv_x100 BETWEEN 1 AND 10000),
            duty_rate_cents INTEGER NOT NULL CHECK (duty_rate_cents >= 0),
            duty_cents INTEGER NOT NULL DEFAULT 0 CHECK (duty_cents >= 0),
            duty_paid_cents INTEGER NOT NULL DEFAULT 0
                CHECK (duty_paid_cents >= 0),
            reference TEXT NOT NULL DEFAULT '',
            dispatched_on TEXT,
            received_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (from_warehouse_id IS NULL OR to_warehouse_id IS NULL
                OR from_warehouse_id != to_warehouse_id),
            CHECK (duty_paid_cents <= duty_cents)
        );
        CREATE INDEX idx_excise_movements_from
            ON excise_movements(from_warehouse_id, status);
        CREATE INDEX idx_excise_movements_to
            ON excise_movements(to_warehouse_id, status);
        """,
    ),
    (
        39,
        """
        CREATE TABLE instruments (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL
                CHECK (kind IN ('hydrometer', 'refractometer', 'ph_meter',
                    'titrator', 'thermometer', 'scale',
                    'spectrophotometer', 'gas_analyser')),
            serial_no TEXT NOT NULL UNIQUE COLLATE NOCASE,
            location TEXT NOT NULL,
            unit TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_service'
                CHECK (status IN ('in_service', 'quarantined', 'retired')),
            interval_days INTEGER NOT NULL
                CHECK (interval_days BETWEEN 1 AND 3650),
            tolerance_x1000 INTEGER NOT NULL CHECK (tolerance_x1000 > 0),
            commissioned_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_instruments ON instruments(status, kind);

        CREATE TABLE calibrations (
            id INTEGER PRIMARY KEY,
            instrument_id INTEGER NOT NULL REFERENCES instruments(id),
            calibrated_on TEXT NOT NULL,
            due_on TEXT NOT NULL,
            standard TEXT NOT NULL,
            as_found_x1000 INTEGER NOT NULL,
            as_left_x1000 INTEGER NOT NULL,
            result TEXT NOT NULL
                CHECK (result IN ('pass', 'adjusted', 'fail')),
            technician TEXT NOT NULL,
            certificate TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_calibrations
            ON calibrations(instrument_id, calibrated_on);

        CREATE TABLE instrument_checks (
            id INTEGER PRIMARY KEY,
            instrument_id INTEGER NOT NULL REFERENCES instruments(id),
            checked_on TEXT NOT NULL,
            reference_x1000 INTEGER NOT NULL,
            measured_x1000 INTEGER NOT NULL,
            deviation_x1000 INTEGER NOT NULL,
            within_tolerance INTEGER NOT NULL
                CHECK (within_tolerance IN (0, 1)),
            checked_by TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_instrument_checks
            ON instrument_checks(instrument_id, checked_on);
        """,
    ),
    (
        40,
        """
        CREATE TABLE staff_members (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            role TEXT NOT NULL
                CHECK (role IN ('vineyard', 'cellar', 'laboratory',
                    'visitor', 'administration', 'manager')),
            employment TEXT NOT NULL DEFAULT 'permanent'
                CHECK (employment IN ('permanent', 'seasonal', 'casual',
                    'contractor')),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'left')),
            started_on TEXT NOT NULL,
            left_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (left_on IS NULL OR left_on >= started_on)
        );
        CREATE INDEX idx_staff_members ON staff_members(status, role);

        CREATE TABLE qualification_types (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            category TEXT NOT NULL
                CHECK (category IN ('spray_operator', 'chemical_handling',
                    'forklift', 'tractor', 'chainsaw', 'confined_space',
                    'working_at_height', 'first_aid', 'food_safety',
                    'responsible_service', 'electrical', 'other')),
            validity_days INTEGER NOT NULL
                CHECK (validity_days BETWEEN 0 AND 36500),
            warning_days INTEGER NOT NULL DEFAULT 60
                CHECK (warning_days BETWEEN 0 AND 730),
            required_for TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_qualification_types
            ON qualification_types(category, code);

        CREATE TABLE training_records (
            id INTEGER PRIMARY KEY,
            staff_id INTEGER NOT NULL REFERENCES staff_members(id),
            qualification_id INTEGER NOT NULL
                REFERENCES qualification_types(id),
            status TEXT NOT NULL DEFAULT 'current'
                CHECK (status IN ('current', 'superseded', 'revoked')),
            completed_on TEXT NOT NULL,
            expires_on TEXT,
            provider TEXT NOT NULL,
            certificate_no TEXT NOT NULL DEFAULT '',
            score_percent INTEGER
                CHECK (score_percent IS NULL
                    OR score_percent BETWEEN 0 AND 100),
            verified_by TEXT NOT NULL DEFAULT '',
            verified_on TEXT,
            revoked_reason TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (expires_on IS NULL OR expires_on > completed_on)
        );
        CREATE INDEX idx_training_records_staff
            ON training_records(staff_id, status);
        CREATE INDEX idx_training_records_qual
            ON training_records(qualification_id, status);
        CREATE UNIQUE INDEX idx_training_one_current
            ON training_records(staff_id, qualification_id)
            WHERE status = 'current';
        """,
    ),
    (
        41,
        """
        CREATE TABLE compost_batches (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            location TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'building'
                CHECK (status IN ('building', 'active', 'curing',
                    'mature', 'closed', 'rejected')),
            started_on TEXT NOT NULL,
            activated_on TEXT,
            curing_on TEXT,
            matured_on TEXT,
            finished_kg INTEGER
                CHECK (finished_kg IS NULL OR finished_kg > 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_compost_batches
            ON compost_batches(status, started_on);

        CREATE TABLE compost_inputs (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES compost_batches(id),
            material TEXT NOT NULL
                CHECK (material IN ('pomace', 'stems', 'lees',
                    'prunings', 'manure', 'straw', 'cardboard',
                    'green_waste', 'woodchip', 'other')),
            kg INTEGER NOT NULL CHECK (kg > 0),
            cn_x10 INTEGER NOT NULL CHECK (cn_x10 > 0),
            moisture_percent INTEGER
                CHECK (moisture_percent IS NULL
                    OR moisture_percent BETWEEN 0 AND 100),
            added_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_compost_inputs
            ON compost_inputs(batch_id, material);

        CREATE TABLE compost_logs (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES compost_batches(id),
            logged_on TEXT NOT NULL,
            temperature_x10 INTEGER NOT NULL,
            moisture_percent INTEGER
                CHECK (moisture_percent IS NULL
                    OR moisture_percent BETWEEN 0 AND 100),
            turned INTEGER NOT NULL DEFAULT 0 CHECK (turned IN (0, 1)),
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_compost_logs
            ON compost_logs(batch_id, logged_on);

        CREATE TABLE compost_applications (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES compost_batches(id),
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            kg INTEGER NOT NULL CHECK (kg > 0),
            applied_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_compost_applications
            ON compost_applications(batch_id, applied_on);

        CREATE TABLE waste_loads (
            id INTEGER PRIMARY KEY,
            stream TEXT NOT NULL
                CHECK (stream IN ('glass', 'cardboard', 'plastic',
                    'metal', 'chemical_containers', 'green_waste',
                    'general', 'hazardous')),
            destination TEXT NOT NULL
                CHECK (destination IN ('recycled', 'composted',
                    'landfill', 'hazardous_disposal', 'reused')),
            kg INTEGER NOT NULL CHECK (kg > 0),
            contractor TEXT NOT NULL DEFAULT '',
            docket TEXT NOT NULL DEFAULT '',
            cost_cents INTEGER NOT NULL DEFAULT 0 CHECK (cost_cents >= 0),
            removed_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_waste_loads
            ON waste_loads(destination, removed_on);
        """,
    ),
    (
        42,
        """
        CREATE TABLE tour_products (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL
                CHECK (kind IN ('tour', 'tasting', 'masterclass',
                    'dinner', 'private_event')),
            capacity INTEGER NOT NULL CHECK (capacity > 0),
            min_party INTEGER NOT NULL DEFAULT 1 CHECK (min_party > 0),
            duration_minutes INTEGER NOT NULL
                CHECK (duration_minutes BETWEEN 5 AND 1440),
            price_cents INTEGER NOT NULL CHECK (price_cents >= 0),
            deposit_percent INTEGER NOT NULL DEFAULT 50
                CHECK (deposit_percent BETWEEN 0 AND 100),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (min_party <= capacity)
        );
        CREATE INDEX idx_tour_products ON tour_products(active, kind);

        CREATE TABLE tour_sessions (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            product_id INTEGER NOT NULL REFERENCES tour_products(id),
            session_date TEXT NOT NULL,
            start_time TEXT NOT NULL,
            guide TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'scheduled'
                CHECK (status IN ('scheduled', 'confirmed',
                    'completed', 'cancelled')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_tour_sessions
            ON tour_sessions(product_id, session_date, status);

        CREATE TABLE tour_bookings (
            id INTEGER PRIMARY KEY,
            session_id INTEGER NOT NULL REFERENCES tour_sessions(id),
            guest_name TEXT NOT NULL,
            contact TEXT NOT NULL,
            party_size INTEGER NOT NULL CHECK (party_size > 0),
            status TEXT NOT NULL DEFAULT 'held'
                CHECK (status IN ('held', 'confirmed', 'waitlisted',
                    'checked_in', 'no_show', 'cancelled')),
            booked_on TEXT NOT NULL,
            cancelled_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_tour_bookings
            ON tour_bookings(session_id, status);

        CREATE TABLE tour_payments (
            id INTEGER PRIMARY KEY,
            booking_id INTEGER NOT NULL REFERENCES tour_bookings(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents != 0),
            kind TEXT NOT NULL CHECK (kind IN ('payment', 'refund')),
            paid_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((kind = 'payment' AND amount_cents > 0)
                OR (kind = 'refund' AND amount_cents < 0))
        );
        CREATE INDEX idx_tour_payments
            ON tour_payments(booking_id, paid_on);
        """,
    ),
    (
        43,
        """
        CREATE TABLE ship_permits (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            state TEXT NOT NULL CHECK (length(state) = 2),
            channel TEXT NOT NULL DEFAULT 'dtc'
                CHECK (channel IN ('dtc', 'wholesale', 'retail')),
            permit_no TEXT NOT NULL,
            issued_on TEXT NOT NULL,
            expires_on TEXT NOT NULL,
            recipient_cap_ml INTEGER NOT NULL CHECK (recipient_cap_ml > 0),
            state_cap_ml INTEGER CHECK (state_cap_ml > 0),
            tax_bp INTEGER NOT NULL DEFAULT 0
                CHECK (tax_bp BETWEEN 0 AND 3000),
            fee_cents INTEGER NOT NULL DEFAULT 0 CHECK (fee_cents >= 0),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'suspended', 'revoked')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (expires_on > issued_on),
            CHECK (state_cap_ml IS NULL
                OR state_cap_ml >= recipient_cap_ml)
        );
        CREATE INDEX idx_ship_permits
            ON ship_permits(state, channel, status);

        CREATE TABLE ship_dry_areas (
            id INTEGER PRIMARY KEY,
            state TEXT NOT NULL CHECK (length(state) = 2),
            zip_prefix TEXT NOT NULL,
            note TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (state, zip_prefix)
        );

        CREATE TABLE shipments (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            permit_id INTEGER NOT NULL REFERENCES ship_permits(id),
            recipient TEXT NOT NULL,
            zip TEXT NOT NULL,
            cases INTEGER NOT NULL CHECK (cases > 0),
            bottles_per_case INTEGER NOT NULL
                CHECK (bottles_per_case BETWEEN 1 AND 48),
            bottle_ml INTEGER NOT NULL
                CHECK (bottle_ml BETWEEN 50 AND 3000),
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            value_cents INTEGER NOT NULL DEFAULT 0
                CHECK (value_cents >= 0),
            tax_bp INTEGER NOT NULL DEFAULT 0
                CHECK (tax_bp BETWEEN 0 AND 3000),
            tax_cents INTEGER NOT NULL DEFAULT 0 CHECK (tax_cents >= 0),
            age_verified INTEGER NOT NULL DEFAULT 0
                CHECK (age_verified IN (0, 1)),
            carrier TEXT NOT NULL DEFAULT '',
            tracking TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'shipped', 'delivered',
                    'refused', 'returned', 'cancelled')),
            ship_on TEXT NOT NULL,
            dispatched_on TEXT,
            delivered_on TEXT,
            closed_on TEXT,
            close_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_shipments_permit
            ON shipments(permit_id, ship_on, status);
        CREATE INDEX idx_shipments_recipient
            ON shipments(recipient, ship_on, status);
        """,
    ),
    (
        44,
        """
        CREATE TABLE leases (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            landlord TEXT NOT NULL,
            parcel TEXT NOT NULL,
            block_id INTEGER REFERENCES blocks(id),
            area_centi_ha INTEGER NOT NULL CHECK (area_centi_ha > 0),
            start_on TEXT NOT NULL,
            end_on TEXT NOT NULL,
            rent_basis TEXT NOT NULL DEFAULT 'fixed'
                CHECK (rent_basis IN ('fixed', 'per_ha')),
            rent_cents INTEGER NOT NULL CHECK (rent_cents > 0),
            escalation_bp INTEGER NOT NULL DEFAULT 0
                CHECK (escalation_bp BETWEEN 0 AND 2500),
            frequency TEXT NOT NULL DEFAULT 'annual'
                CHECK (frequency IN ('annual', 'semiannual',
                    'quarterly', 'monthly')),
            notice_days INTEGER NOT NULL DEFAULT 90
                CHECK (notice_days BETWEEN 0 AND 730),
            renewal_options INTEGER NOT NULL DEFAULT 0
                CHECK (renewal_options BETWEEN 0 AND 10),
            renewal_years INTEGER NOT NULL DEFAULT 5
                CHECK (renewal_years BETWEEN 1 AND 30),
            renewals_used INTEGER NOT NULL DEFAULT 0
                CHECK (renewals_used >= 0),
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'active', 'terminated',
                    'completed')),
            terminated_on TEXT,
            termination_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (end_on > start_on),
            CHECK (renewals_used <= renewal_options)
        );
        CREATE INDEX idx_leases_parcel ON leases(parcel, status);
        CREATE INDEX idx_leases_end ON leases(status, end_on);

        CREATE TABLE lease_instalments (
            id INTEGER PRIMARY KEY,
            lease_id INTEGER NOT NULL REFERENCES leases(id),
            kind TEXT NOT NULL DEFAULT 'rent'
                CHECK (kind IN ('rent', 'termination_fee')),
            due_on TEXT NOT NULL,
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'cancelled')),
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_lease_instalments
            ON lease_instalments(lease_id, due_on, status);

        CREATE TABLE lease_payments (
            id INTEGER PRIMARY KEY,
            instalment_id INTEGER NOT NULL
                REFERENCES lease_instalments(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            paid_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_lease_payments
            ON lease_payments(instalment_id, paid_on);

        CREATE TABLE lease_reviews (
            id INTEGER PRIMARY KEY,
            lease_id INTEGER NOT NULL REFERENCES leases(id),
            effective_on TEXT NOT NULL,
            old_rent_cents INTEGER NOT NULL,
            new_rent_cents INTEGER NOT NULL,
            reason TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_lease_reviews
            ON lease_reviews(lease_id, effective_on);
        """,
    ),
    (
        45,
        """
        CREATE TABLE nets (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            kind TEXT NOT NULL DEFAULT 'bird'
                CHECK (kind IN ('bird', 'hail', 'shade', 'insect')),
            material TEXT NOT NULL,
            mesh_mm_x10 INTEGER NOT NULL CHECK (mesh_mm_x10 BETWEEN 1 AND 1000),
            length_cm INTEGER NOT NULL CHECK (length_cm >= 100),
            width_cm INTEGER NOT NULL CHECK (width_cm >= 100),
            purchased_on TEXT NOT NULL,
            cost_cents INTEGER NOT NULL CHECK (cost_cents > 0),
            expected_seasons INTEGER NOT NULL
                CHECK (expected_seasons BETWEEN 1 AND 40),
            status TEXT NOT NULL DEFAULT 'stored'
                CHECK (status IN ('stored', 'deployed', 'repair', 'retired')),
            condition_percent INTEGER NOT NULL DEFAULT 100
                CHECK (condition_percent BETWEEN 0 AND 100),
            retired_on TEXT,
            salvage_cents INTEGER NOT NULL DEFAULT 0 CHECK (salvage_cents >= 0),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_nets_status ON nets(status, kind);

        CREATE TABLE net_deployments (
            id INTEGER PRIMARY KEY,
            net_id INTEGER NOT NULL REFERENCES nets(id),
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            deployed_on TEXT NOT NULL,
            removed_on TEXT,
            rows_covered INTEGER NOT NULL CHECK (rows_covered >= 1),
            area_centi_ha INTEGER NOT NULL CHECK (area_centi_ha > 0),
            crew_hours_centi INTEGER NOT NULL DEFAULT 0
                CHECK (crew_hours_centi >= 0),
            damage_percent INTEGER NOT NULL DEFAULT 0
                CHECK (damage_percent BETWEEN 0 AND 100),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (removed_on IS NULL OR removed_on >= deployed_on)
        );
        CREATE INDEX idx_net_deployments
            ON net_deployments(net_id, removed_on);
        CREATE INDEX idx_net_deployments_block
            ON net_deployments(block_id, removed_on);

        CREATE TABLE net_repairs (
            id INTEGER PRIMARY KEY,
            net_id INTEGER NOT NULL REFERENCES nets(id),
            reported_on TEXT NOT NULL,
            kind TEXT NOT NULL
                CHECK (kind IN ('tear', 'edge', 'clips', 'uv', 'seam')),
            severity TEXT NOT NULL CHECK (severity IN ('minor', 'major')),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'done')),
            done_on TEXT,
            cost_cents INTEGER NOT NULL DEFAULT 0 CHECK (cost_cents >= 0),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_net_repairs ON net_repairs(net_id, status);
        """,
    ),
    (
        46,
        """
        CREATE TABLE machines (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            kind TEXT NOT NULL DEFAULT 'tractor'
                CHECK (kind IN ('tractor', 'harvester', 'sprayer', 'mower',
                    'forklift', 'ute', 'implement')),
            make_model TEXT NOT NULL,
            year INTEGER NOT NULL CHECK (year BETWEEN 1950 AND 2100),
            cost_cents INTEGER NOT NULL CHECK (cost_cents > 0),
            expected_life_hours INTEGER NOT NULL
                CHECK (expected_life_hours BETWEEN 100 AND 100000),
            service_interval_hours INTEGER NOT NULL
                CHECK (service_interval_hours BETWEEN 10 AND 5000),
            tank_ml INTEGER NOT NULL DEFAULT 0 CHECK (tank_ml >= 0),
            hours_centi INTEGER NOT NULL DEFAULT 0 CHECK (hours_centi >= 0),
            last_service_hours_centi INTEGER NOT NULL DEFAULT 0
                CHECK (last_service_hours_centi >= 0),
            last_service_on TEXT,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'out_of_service', 'retired')),
            retired_on TEXT,
            salvage_cents INTEGER NOT NULL DEFAULT 0 CHECK (salvage_cents >= 0),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_machines_status ON machines(status, kind);

        CREATE TABLE machine_services (
            id INTEGER PRIMARY KEY,
            machine_id INTEGER NOT NULL REFERENCES machines(id),
            serviced_on TEXT NOT NULL,
            kind TEXT NOT NULL
                CHECK (kind IN ('minor', 'major', 'inspection', 'tyres',
                    'hydraulics')),
            hours_centi INTEGER NOT NULL CHECK (hours_centi >= 0),
            cost_cents INTEGER NOT NULL DEFAULT 0 CHECK (cost_cents >= 0),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_machine_services
            ON machine_services(machine_id, serviced_on);

        CREATE TABLE machine_fuel (
            id INTEGER PRIMARY KEY,
            machine_id INTEGER NOT NULL REFERENCES machines(id),
            filled_on TEXT NOT NULL,
            litres_ml INTEGER NOT NULL CHECK (litres_ml > 0),
            cost_cents INTEGER NOT NULL CHECK (cost_cents > 0),
            hours_centi INTEGER NOT NULL CHECK (hours_centi >= 0),
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_machine_fuel ON machine_fuel(machine_id, filled_on);

        CREATE TABLE machine_breakdowns (
            id INTEGER PRIMARY KEY,
            machine_id INTEGER NOT NULL REFERENCES machines(id),
            opened_on TEXT NOT NULL,
            closed_on TEXT,
            kind TEXT NOT NULL
                CHECK (kind IN ('engine', 'hydraulics', 'electrical',
                    'tyre', 'pto', 'other')),
            description TEXT NOT NULL,
            repair_cost_cents INTEGER NOT NULL DEFAULT 0
                CHECK (repair_cost_cents >= 0),
            downtime_days INTEGER NOT NULL DEFAULT 0
                CHECK (downtime_days >= 0),
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (closed_on IS NULL OR closed_on >= opened_on)
        );
        CREATE INDEX idx_machine_breakdowns
            ON machine_breakdowns(machine_id, closed_on);
        """,
    ),
    (
        47,
        """
        CREATE TABLE cellarage_accounts (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            owner TEXT NOT NULL,
            fee_per_case_cents INTEGER NOT NULL CHECK (fee_per_case_cents > 0),
            insured_cap_cents INTEGER NOT NULL CHECK (insured_cap_cents > 0),
            grace_days INTEGER NOT NULL DEFAULT 30
                CHECK (grace_days BETWEEN 0 AND 365),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'closed')),
            opened_on TEXT NOT NULL,
            closed_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_cellarage_accounts
            ON cellarage_accounts(status, owner);

        CREATE TABLE cellarage_deposits (
            id INTEGER PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES cellarage_accounts(id),
            wine TEXT NOT NULL,
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2100),
            cases_deposited INTEGER NOT NULL CHECK (cases_deposited > 0),
            cases_on_hand INTEGER NOT NULL CHECK (cases_on_hand >= 0),
            bottles_per_case INTEGER NOT NULL
                CHECK (bottles_per_case BETWEEN 1 AND 48),
            declared_value_cents INTEGER NOT NULL DEFAULT 0
                CHECK (declared_value_cents >= 0),
            deposited_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'stored'
                CHECK (status IN ('stored', 'empty')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (cases_on_hand <= cases_deposited)
        );
        CREATE INDEX idx_cellarage_deposits
            ON cellarage_deposits(account_id, status);

        CREATE TABLE cellarage_withdrawals (
            id INTEGER PRIMARY KEY,
            deposit_id INTEGER NOT NULL REFERENCES cellarage_deposits(id),
            cases INTEGER NOT NULL CHECK (cases > 0),
            withdrawn_on TEXT NOT NULL,
            override_reason TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_cellarage_withdrawals
            ON cellarage_withdrawals(deposit_id, withdrawn_on);

        CREATE TABLE cellarage_fees (
            id INTEGER PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES cellarage_accounts(id),
            billed_on TEXT NOT NULL,
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_cellarage_fees ON cellarage_fees(account_id, billed_on);

        CREATE TABLE cellarage_payments (
            id INTEGER PRIMARY KEY,
            account_id INTEGER NOT NULL REFERENCES cellarage_accounts(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            paid_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_cellarage_payments
            ON cellarage_payments(account_id, paid_on);
        """,
    ),
    (
        48,
        """
        CREATE TABLE till_sessions (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            location TEXT NOT NULL DEFAULT 'cellar_door'
                CHECK (location IN ('cellar_door', 'tasting_room',
                    'market', 'event')),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'closed')),
            float_cents INTEGER NOT NULL CHECK (float_cents >= 0),
            opened_on TEXT NOT NULL,
            closed_on TEXT,
            counted_cash_cents INTEGER
                CHECK (counted_cash_cents IS NULL
                    OR counted_cash_cents >= 0),
            variance_cents INTEGER,
            variance_note TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((status = 'closed') = (closed_on IS NOT NULL))
        );
        CREATE INDEX idx_till_sessions
            ON till_sessions(location, status, opened_on);

        CREATE TABLE till_entries (
            id INTEGER PRIMARY KEY,
            session_id INTEGER NOT NULL REFERENCES till_sessions(id),
            kind TEXT NOT NULL
                CHECK (kind IN ('sale', 'refund', 'payout', 'payin')),
            tender TEXT NOT NULL
                CHECK (tender IN ('cash', 'card', 'giftcard')),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            giftcard_id INTEGER REFERENCES gift_cards(id),
            reference TEXT NOT NULL DEFAULT '',
            note TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_on TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((tender = 'giftcard') = (giftcard_id IS NOT NULL)),
            CHECK (kind IN ('sale', 'refund') OR tender = 'cash')
        );
        CREATE INDEX idx_till_entries
            ON till_entries(session_id, kind, tender);
        CREATE INDEX idx_till_entries_day
            ON till_entries(created_on, kind);

        CREATE TABLE till_sale_lines (
            id INTEGER PRIMARY KEY,
            entry_id INTEGER NOT NULL REFERENCES till_entries(id),
            item TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            unit_price_cents INTEGER NOT NULL
                CHECK (unit_price_cents >= 0),
            line_total_cents INTEGER NOT NULL
                CHECK (line_total_cents >= 0),
            CHECK (line_total_cents = quantity * unit_price_cents)
        );
        CREATE INDEX idx_till_sale_lines ON till_sale_lines(entry_id);
        """,
    ),
    (
        49,
        """
        CREATE TABLE auctions (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            title TEXT NOT NULL,
            held_on TEXT NOT NULL,
            venue TEXT NOT NULL DEFAULT '',
            buyer_premium_bp INTEGER NOT NULL DEFAULT 1500
                CHECK (buyer_premium_bp BETWEEN 0 AND 10000),
            min_increment_cents INTEGER NOT NULL
                CHECK (min_increment_cents > 0),
            settlement_days INTEGER NOT NULL DEFAULT 14
                CHECK (settlement_days BETWEEN 0 AND 365),
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'open', 'closed', 'cancelled')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_auctions ON auctions(status, held_on);

        CREATE TABLE auction_lots (
            id INTEGER PRIMARY KEY,
            auction_id INTEGER NOT NULL REFERENCES auctions(id),
            lot_number INTEGER NOT NULL CHECK (lot_number > 0),
            wine TEXT NOT NULL,
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2100),
            bottles INTEGER NOT NULL CHECK (bottles > 0),
            seller TEXT NOT NULL DEFAULT '',
            reserve_cents INTEGER NOT NULL CHECK (reserve_cents >= 0),
            estimate_low_cents INTEGER
                CHECK (estimate_low_cents IS NULL
                    OR estimate_low_cents >= 0),
            estimate_high_cents INTEGER
                CHECK (estimate_high_cents IS NULL
                    OR estimate_high_cents >= 0),
            status TEXT NOT NULL DEFAULT 'catalogued'
                CHECK (status IN ('catalogued', 'open', 'sold',
                    'unsold', 'withdrawn')),
            hammer_cents INTEGER
                CHECK (hammer_cents IS NULL OR hammer_cents > 0),
            buyer TEXT,
            sold_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (auction_id, lot_number),
            CHECK (estimate_low_cents IS NULL
                OR estimate_high_cents IS NULL
                OR estimate_low_cents <= estimate_high_cents),
            CHECK ((status = 'sold') = (hammer_cents IS NOT NULL))
        );
        CREATE INDEX idx_auction_lots
            ON auction_lots(auction_id, status, lot_number);

        CREATE TABLE auction_bids (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES auction_lots(id),
            bidder TEXT NOT NULL,
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            bid_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_auction_bids
            ON auction_bids(lot_id, amount_cents DESC);

        CREATE TABLE auction_payments (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES auction_lots(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            method TEXT NOT NULL DEFAULT 'transfer'
                CHECK (method IN ('cash', 'card', 'transfer')),
            paid_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_auction_payments
            ON auction_payments(lot_id, paid_on);
        """,
    ),
    (
        50,
        """
        CREATE TABLE venue_spaces (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            capacity_seated INTEGER NOT NULL CHECK (capacity_seated > 0),
            capacity_standing INTEGER NOT NULL
                CHECK (capacity_standing > 0),
            hire_fee_cents INTEGER NOT NULL CHECK (hire_fee_cents > 0),
            deposit_percent INTEGER NOT NULL DEFAULT 25
                CHECK (deposit_percent BETWEEN 1 AND 100),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (capacity_standing >= capacity_seated)
        );
        CREATE INDEX idx_venue_spaces ON venue_spaces(status, name);

        CREATE TABLE venue_bookings (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            space_id INTEGER NOT NULL REFERENCES venue_spaces(id),
            client TEXT NOT NULL,
            event_kind TEXT NOT NULL DEFAULT 'wedding'
                CHECK (event_kind IN ('wedding', 'celebration',
                    'corporate', 'tasting')),
            event_on TEXT NOT NULL,
            guests INTEGER NOT NULL CHECK (guests > 0),
            status TEXT NOT NULL DEFAULT 'enquiry'
                CHECK (status IN ('enquiry', 'confirmed', 'completed',
                    'cancelled')),
            hire_fee_cents INTEGER NOT NULL CHECK (hire_fee_cents > 0),
            deposit_due_cents INTEGER NOT NULL
                CHECK (deposit_due_cents >= 0),
            booked_on TEXT NOT NULL,
            cancelled_on TEXT,
            refund_percent INTEGER
                CHECK (refund_percent IS NULL
                    OR refund_percent BETWEEN 0 AND 100),
            refund_due_cents INTEGER NOT NULL DEFAULT 0
                CHECK (refund_due_cents >= 0),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (event_on >= booked_on),
            CHECK ((status = 'cancelled') = (cancelled_on IS NOT NULL))
        );
        CREATE INDEX idx_venue_bookings
            ON venue_bookings(space_id, event_on, status);
        CREATE UNIQUE INDEX idx_venue_bookings_confirmed_day
            ON venue_bookings(space_id, event_on)
            WHERE status = 'confirmed';

        CREATE TABLE venue_extras (
            id INTEGER PRIMARY KEY,
            booking_id INTEGER NOT NULL REFERENCES venue_bookings(id),
            item TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            unit_price_cents INTEGER NOT NULL
                CHECK (unit_price_cents >= 0),
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_venue_extras ON venue_extras(booking_id);

        CREATE TABLE venue_payments (
            id INTEGER PRIMARY KEY,
            booking_id INTEGER NOT NULL REFERENCES venue_bookings(id),
            kind TEXT NOT NULL CHECK (kind IN ('payment', 'refund')),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            method TEXT NOT NULL DEFAULT 'transfer'
                CHECK (method IN ('cash', 'card', 'transfer')),
            paid_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_venue_payments
            ON venue_payments(booking_id, kind, paid_on);
        """,
    ),
    (
        51,
        """
        CREATE TABLE dining_tables (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            area TEXT NOT NULL DEFAULT 'terrace'
                CHECK (area IN ('terrace', 'barrel_hall', 'garden',
                    'private')),
            seats INTEGER NOT NULL CHECK (seats > 0),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_dining_tables ON dining_tables(status, area);

        CREATE TABLE menu_dishes (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            course TEXT NOT NULL DEFAULT 'main'
                CHECK (course IN ('starter', 'main', 'dessert',
                    'wine', 'coffee')),
            price_cents INTEGER NOT NULL CHECK (price_cents > 0),
            cost_cents INTEGER NOT NULL CHECK (cost_cents >= 0),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            allergens TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (cost_cents <= price_cents)
        );
        CREATE INDEX idx_menu_dishes ON menu_dishes(status, course);

        CREATE TABLE reservations (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            table_id INTEGER NOT NULL REFERENCES dining_tables(id),
            guest TEXT NOT NULL,
            party_size INTEGER NOT NULL CHECK (party_size > 0),
            reserved_on TEXT NOT NULL,
            slot TEXT NOT NULL DEFAULT 'dinner'
                CHECK (slot IN ('lunch', 'dinner')),
            status TEXT NOT NULL DEFAULT 'booked'
                CHECK (status IN ('booked', 'seated', 'completed',
                    'cancelled', 'no_show')),
            deposit_due_cents INTEGER NOT NULL DEFAULT 0
                CHECK (deposit_due_cents >= 0),
            service_percent INTEGER NOT NULL DEFAULT 10
                CHECK (service_percent BETWEEN 0 AND 50),
            refund_due_cents INTEGER NOT NULL DEFAULT 0
                CHECK (refund_due_cents >= 0),
            forfeited_cents INTEGER NOT NULL DEFAULT 0
                CHECK (forfeited_cents >= 0),
            booked_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (reserved_on >= booked_on)
        );
        CREATE INDEX idx_reservations
            ON reservations(table_id, reserved_on, slot, status);
        CREATE UNIQUE INDEX idx_reservations_slot
            ON reservations(table_id, reserved_on, slot)
            WHERE status IN ('booked', 'seated');

        CREATE TABLE reservation_lines (
            id INTEGER PRIMARY KEY,
            reservation_id INTEGER NOT NULL
                REFERENCES reservations(id),
            dish_id INTEGER NOT NULL REFERENCES menu_dishes(id),
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            unit_price_cents INTEGER NOT NULL
                CHECK (unit_price_cents > 0),
            unit_cost_cents INTEGER NOT NULL
                CHECK (unit_cost_cents >= 0),
            status TEXT NOT NULL DEFAULT 'ordered'
                CHECK (status IN ('ordered', 'fired', 'served',
                    'voided')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_reservation_lines
            ON reservation_lines(reservation_id, status);

        CREATE TABLE reservation_payments (
            id INTEGER PRIMARY KEY,
            reservation_id INTEGER NOT NULL
                REFERENCES reservations(id),
            kind TEXT NOT NULL
                CHECK (kind IN ('payment', 'refund', 'tip')),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            method TEXT NOT NULL DEFAULT 'card'
                CHECK (method IN ('cash', 'card', 'transfer')),
            paid_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_reservation_payments
            ON reservation_payments(reservation_id, kind, paid_on);
        """,
    ),
    (
        52,
        """
        CREATE TABLE guest_rooms (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL DEFAULT 'room'
                CHECK (kind IN ('room', 'suite', 'cottage')),
            max_guests INTEGER NOT NULL CHECK (max_guests > 0),
            base_rate_cents INTEGER NOT NULL
                CHECK (base_rate_cents > 0),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_guest_rooms ON guest_rooms(status, code);

        CREATE TABLE room_rates (
            id INTEGER PRIMARY KEY,
            room_id INTEGER NOT NULL REFERENCES guest_rooms(id),
            label TEXT NOT NULL,
            starts_on TEXT NOT NULL,
            ends_on TEXT NOT NULL,
            nightly_cents INTEGER NOT NULL CHECK (nightly_cents > 0),
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (ends_on >= starts_on)
        );
        CREATE INDEX idx_room_rates
            ON room_rates(room_id, starts_on, ends_on);

        CREATE TABLE guest_stays (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            room_id INTEGER NOT NULL REFERENCES guest_rooms(id),
            guest TEXT NOT NULL,
            guests INTEGER NOT NULL CHECK (guests > 0),
            check_in TEXT NOT NULL,
            check_out TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'booked'
                CHECK (status IN ('booked', 'checked_in', 'completed',
                    'cancelled', 'no_show')),
            room_total_cents INTEGER NOT NULL
                CHECK (room_total_cents > 0),
            deposit_due_cents INTEGER NOT NULL DEFAULT 0
                CHECK (deposit_due_cents >= 0),
            refund_due_cents INTEGER NOT NULL DEFAULT 0
                CHECK (refund_due_cents >= 0),
            forfeited_cents INTEGER NOT NULL DEFAULT 0
                CHECK (forfeited_cents >= 0),
            booked_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (check_out > check_in),
            CHECK (check_in >= booked_on)
        );
        CREATE INDEX idx_guest_stays
            ON guest_stays(room_id, check_in, check_out, status);

        CREATE TABLE stay_extras (
            id INTEGER PRIMARY KEY,
            stay_id INTEGER NOT NULL REFERENCES guest_stays(id),
            item TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            unit_price_cents INTEGER NOT NULL
                CHECK (unit_price_cents >= 0),
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_stay_extras ON stay_extras(stay_id);

        CREATE TABLE stay_payments (
            id INTEGER PRIMARY KEY,
            stay_id INTEGER NOT NULL REFERENCES guest_stays(id),
            kind TEXT NOT NULL CHECK (kind IN ('payment', 'refund')),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            method TEXT NOT NULL DEFAULT 'card'
                CHECK (method IN ('cash', 'card', 'transfer')),
            paid_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_stay_payments
            ON stay_payments(stay_id, kind, paid_on);

        CREATE TABLE housekeeping_tasks (
            id INTEGER PRIMARY KEY,
            room_id INTEGER NOT NULL REFERENCES guest_rooms(id),
            kind TEXT NOT NULL DEFAULT 'clean'
                CHECK (kind IN ('clean', 'inspect', 'maintenance')),
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'done')),
            due_on TEXT NOT NULL,
            done_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((status = 'done') = (done_on IS NOT NULL))
        );
        CREATE INDEX idx_housekeeping
            ON housekeeping_tasks(room_id, status, due_on);
        """,
    ),
    (
        53,
        """
        CREATE TABLE research_trials (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            question TEXT NOT NULL,
            location TEXT NOT NULL DEFAULT '',
            primary_metric TEXT NOT NULL
                CHECK (primary_metric IN ('brix',
                    'yield_kg_per_vine', 'pruning_weight_kg',
                    'clusters_per_vine', 'disease_incidence_pct',
                    'berry_weight_g')),
            min_replicates INTEGER NOT NULL DEFAULT 3
                CHECK (min_replicates >= 2),
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'running', 'completed',
                    'abandoned')),
            starts_on TEXT NOT NULL,
            concluded_on TEXT,
            conclusion TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((status IN ('completed', 'abandoned'))
                = (concluded_on IS NOT NULL))
        );
        CREATE INDEX idx_research_trials
            ON research_trials(status, starts_on);

        CREATE TABLE trial_treatments (
            id INTEGER PRIMARY KEY,
            trial_id INTEGER NOT NULL
                REFERENCES research_trials(id),
            code TEXT NOT NULL COLLATE NOCASE,
            name TEXT NOT NULL,
            is_control INTEGER NOT NULL DEFAULT 0
                CHECK (is_control IN (0, 1)),
            description TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (trial_id, code)
        );
        CREATE UNIQUE INDEX idx_trial_one_control
            ON trial_treatments(trial_id) WHERE is_control = 1;
        CREATE INDEX idx_trial_treatments
            ON trial_treatments(trial_id, code);

        CREATE TABLE trial_plots (
            id INTEGER PRIMARY KEY,
            trial_id INTEGER NOT NULL
                REFERENCES research_trials(id),
            treatment_id INTEGER NOT NULL
                REFERENCES trial_treatments(id),
            code TEXT NOT NULL COLLATE NOCASE,
            row_ref TEXT NOT NULL DEFAULT '',
            vines INTEGER NOT NULL DEFAULT 20 CHECK (vines > 0),
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (trial_id, code)
        );
        CREATE INDEX idx_trial_plots
            ON trial_plots(trial_id, treatment_id);

        CREATE TABLE trial_measurements (
            id INTEGER PRIMARY KEY,
            plot_id INTEGER NOT NULL REFERENCES trial_plots(id),
            metric TEXT NOT NULL
                CHECK (metric IN ('brix', 'yield_kg_per_vine',
                    'pruning_weight_kg', 'clusters_per_vine',
                    'disease_incidence_pct', 'berry_weight_g')),
            value_scaled INTEGER NOT NULL CHECK (value_scaled >= 0),
            measured_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_trial_measurements
            ON trial_measurements(plot_id, metric, measured_on);

        CREATE TABLE trial_costs (
            id INTEGER PRIMARY KEY,
            trial_id INTEGER NOT NULL
                REFERENCES research_trials(id),
            item TEXT NOT NULL,
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            spent_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_trial_costs ON trial_costs(trial_id, spent_on);
        """,
    ),
    (
        54,
        """
        CREATE TABLE carbon_years (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            year INTEGER NOT NULL UNIQUE CHECK (year BETWEEN 2000 AND 2100),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'closed')),
            bottles_produced INTEGER NOT NULL DEFAULT 0
                CHECK (bottles_produced >= 0),
            closed_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((status = 'closed') = (closed_on IS NOT NULL)),
            CHECK (status = 'open' OR bottles_produced > 0)
        );
        CREATE INDEX idx_carbon_years ON carbon_years(status, year);

        CREATE TABLE carbon_entries (
            id INTEGER PRIMARY KEY,
            year_id INTEGER NOT NULL REFERENCES carbon_years(id),
            factor TEXT NOT NULL,
            scope INTEGER NOT NULL CHECK (scope IN (1, 2, 3)),
            category TEXT NOT NULL,
            quantity_scaled INTEGER NOT NULL CHECK (quantity_scaled > 0),
            co2e_grams INTEGER NOT NULL CHECK (co2e_grams >= 0),
            source TEXT NOT NULL DEFAULT '',
            entered_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_carbon_entries
            ON carbon_entries(year_id, scope, category);

        CREATE TABLE carbon_credits (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            registry TEXT NOT NULL,
            serial TEXT NOT NULL,
            vintage_year INTEGER NOT NULL
                CHECK (vintage_year BETWEEN 2000 AND 2100),
            project TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'purchased'
                CHECK (status IN ('purchased', 'retired')),
            purchased_grams INTEGER NOT NULL CHECK (purchased_grams > 0),
            retired_grams INTEGER NOT NULL DEFAULT 0
                CHECK (retired_grams >= 0
                    AND retired_grams <= purchased_grams),
            retired_year_id INTEGER REFERENCES carbon_years(id),
            cost_cents INTEGER NOT NULL DEFAULT 0 CHECK (cost_cents >= 0),
            purchased_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (registry, serial)
        );
        CREATE INDEX idx_carbon_credits
            ON carbon_credits(status, retired_year_id);

        CREATE TABLE carbon_targets (
            id INTEGER PRIMARY KEY,
            baseline_year_id INTEGER NOT NULL REFERENCES carbon_years(id),
            reduction_percent INTEGER NOT NULL
                CHECK (reduction_percent BETWEEN 1 AND 100),
            target_year INTEGER NOT NULL
                CHECK (target_year BETWEEN 2000 AND 2100),
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        55,
        """
        CREATE TABLE apiary_sites (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            location TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE hives (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            site_id INTEGER NOT NULL REFERENCES apiary_sites(id),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'queenless', 'dead', 'removed')),
            queen_line TEXT NOT NULL DEFAULT '',
            queen_year INTEGER CHECK (queen_year BETWEEN 2000 AND 2100),
            supers_on INTEGER NOT NULL DEFAULT 0 CHECK (supers_on >= 0),
            established_on TEXT NOT NULL,
            ended_on TEXT,
            end_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((status IN ('dead', 'removed'))
                = (ended_on IS NOT NULL))
        );
        CREATE INDEX idx_hives ON hives(site_id, status, code);

        CREATE TABLE hive_inspections (
            id INTEGER PRIMARY KEY,
            hive_id INTEGER NOT NULL REFERENCES hives(id),
            inspected_on TEXT NOT NULL,
            queen_seen INTEGER NOT NULL DEFAULT 0
                CHECK (queen_seen IN (0, 1)),
            eggs_seen INTEGER NOT NULL DEFAULT 0
                CHECK (eggs_seen IN (0, 1)),
            brood_frames INTEGER NOT NULL
                CHECK (brood_frames BETWEEN 0 AND 40),
            stores_frames INTEGER NOT NULL
                CHECK (stores_frames BETWEEN 0 AND 40),
            temperament TEXT NOT NULL DEFAULT 'calm'
                CHECK (temperament IN ('calm', 'nervous', 'defensive')),
            varroa_per_100_scaled INTEGER
                CHECK (varroa_per_100_scaled >= 0),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_hive_inspections
            ON hive_inspections(hive_id, inspected_on);

        CREATE TABLE hive_treatments (
            id INTEGER PRIMARY KEY,
            hive_id INTEGER NOT NULL REFERENCES hives(id),
            product TEXT NOT NULL CHECK (product IN ('oxalic_acid',
                'formic_acid', 'thymol', 'amitraz', 'hop_beta_acids')),
            treated_on TEXT NOT NULL,
            withholding_until TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (withholding_until >= treated_on)
        );
        CREATE INDEX idx_hive_treatments
            ON hive_treatments(hive_id, treated_on);

        CREATE TABLE honey_harvests (
            id INTEGER PRIMARY KEY,
            hive_id INTEGER NOT NULL REFERENCES hives(id),
            harvested_on TEXT NOT NULL,
            supers INTEGER NOT NULL CHECK (supers > 0),
            honey_kg_scaled INTEGER NOT NULL CHECK (honey_kg_scaled > 0),
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_honey_harvests
            ON honey_harvests(hive_id, harvested_on);

        CREATE TABLE queen_events (
            id INTEGER PRIMARY KEY,
            hive_id INTEGER NOT NULL REFERENCES hives(id),
            event TEXT NOT NULL CHECK (event IN ('requeened',
                'supersedure', 'swarm', 'queen_cell', 'marked')),
            event_on TEXT NOT NULL,
            queen_line TEXT NOT NULL DEFAULT '',
            queen_year INTEGER CHECK (queen_year BETWEEN 2000 AND 2100),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_queen_events ON queen_events(hive_id, event_on);
        """,
    ),
    (
        56,
        """
        CREATE TABLE stills (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('pot', 'column')),
            material TEXT NOT NULL DEFAULT 'copper' CHECK (material IN
                ('copper', 'stainless', 'copper_stainless')),
            capacity_ml INTEGER NOT NULL CHECK (capacity_ml > 0),
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN
                ('active', 'maintenance', 'retired')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE marc_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            source TEXT NOT NULL CHECK (source IN
                ('pomace', 'lees', 'wine')),
            variety TEXT NOT NULL DEFAULT '',
            vintage_year INTEGER NOT NULL
                CHECK (vintage_year BETWEEN 1900 AND 2100),
            received_on TEXT NOT NULL,
            kg_received_scaled INTEGER NOT NULL
                CHECK (kg_received_scaled > 0),
            kg_remaining_scaled INTEGER NOT NULL
                CHECK (kg_remaining_scaled >= 0),
            status TEXT NOT NULL DEFAULT 'stored' CHECK (status IN
                ('stored', 'fermenting', 'ready', 'spent', 'discarded')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (kg_remaining_scaled <= kg_received_scaled)
        );
        CREATE INDEX idx_marc_lots ON marc_lots(status, received_on);

        CREATE TABLE distillation_runs (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            still_id INTEGER NOT NULL REFERENCES stills(id),
            marc_lot_id INTEGER NOT NULL REFERENCES marc_lots(id),
            status TEXT NOT NULL DEFAULT 'running' CHECK (status IN
                ('running', 'completed', 'aborted')),
            started_on TEXT NOT NULL,
            completed_on TEXT,
            charge_kg_scaled INTEGER NOT NULL
                CHECK (charge_kg_scaled > 0),
            heads_ml INTEGER CHECK (heads_ml >= 0),
            hearts_ml INTEGER CHECK (hearts_ml > 0),
            tails_ml INTEGER CHECK (tails_ml >= 0),
            hearts_abv_scaled INTEGER
                CHECK (hearts_abv_scaled BETWEEN 400 AND 850),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_distillation_runs
            ON distillation_runs(still_id, status);
        CREATE UNIQUE INDEX idx_one_running_run_per_still
            ON distillation_runs(still_id) WHERE status = 'running';

        CREATE TABLE spirit_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            run_id INTEGER NOT NULL UNIQUE
                REFERENCES distillation_runs(id),
            kind TEXT NOT NULL CHECK (kind IN ('grappa',
                'marc_spirit', 'brandy', 'eau_de_vie')),
            status TEXT NOT NULL DEFAULT 'resting' CHECK (status IN
                ('resting', 'ageing', 'bottled', 'sold_bulk',
                 'exhausted')),
            volume_ml INTEGER NOT NULL CHECK (volume_ml >= 0),
            abv_scaled INTEGER NOT NULL CHECK (abv_scaled > 0),
            vessel TEXT NOT NULL DEFAULT '',
            created_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_spirit_lots ON spirit_lots(kind, status);

        CREATE TABLE spirit_movements (
            id INTEGER PRIMARY KEY,
            spirit_lot_id INTEGER NOT NULL REFERENCES spirit_lots(id),
            kind TEXT NOT NULL CHECK (kind IN ('dilution', 'sample',
                'loss', 'bulk_sale', 'to_barrel', 'bottling')),
            volume_delta_ml INTEGER NOT NULL,
            abv_after_scaled INTEGER NOT NULL
                CHECK (abv_after_scaled > 0),
            moved_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_spirit_movements
            ON spirit_movements(spirit_lot_id, moved_on);
        """,
    ),
    (
        57,
        """
        CREATE TABLE biosecurity_zones (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            risk_level TEXT NOT NULL DEFAULT 'low'
                CHECK (risk_level IN ('low', 'medium', 'high')),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'quarantined')),
            quarantined_since TEXT,
            quarantine_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((status = 'quarantined')
                   = (quarantined_since IS NOT NULL))
        );

        CREATE TABLE zone_blocks (
            id INTEGER PRIMARY KEY,
            zone_id INTEGER NOT NULL
                REFERENCES biosecurity_zones(id),
            block_id INTEGER NOT NULL UNIQUE REFERENCES blocks(id),
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_zone_blocks ON zone_blocks(zone_id);

        CREATE TABLE hygiene_stations (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            zone_id INTEGER NOT NULL
                REFERENCES biosecurity_zones(id),
            kind TEXT NOT NULL CHECK (kind IN ('footbath',
                'washdown', 'steam', 'air_shower')),
            service_interval_days INTEGER NOT NULL
                CHECK (service_interval_days BETWEEN 1 AND 365),
            last_serviced_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_hygiene_stations
            ON hygiene_stations(zone_id);

        CREATE TABLE station_services (
            id INTEGER PRIMARY KEY,
            station_id INTEGER NOT NULL
                REFERENCES hygiene_stations(id),
            serviced_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_station_services
            ON station_services(station_id, serviced_on);

        CREATE TABLE zone_entries (
            id INTEGER PRIMARY KEY,
            zone_id INTEGER NOT NULL
                REFERENCES biosecurity_zones(id),
            entrant_kind TEXT NOT NULL CHECK (entrant_kind IN
                ('person', 'vehicle', 'machinery')),
            name TEXT NOT NULL,
            origin TEXT NOT NULL DEFAULT 'estate' CHECK (origin IN
                ('estate', 'neighbour', 'contractor', 'unknown')),
            hygiene_done INTEGER NOT NULL DEFAULT 0
                CHECK (hygiene_done IN (0, 1)),
            entered_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_zone_entries
            ON zone_entries(zone_id, entered_on);

        CREATE TABLE pest_inspections (
            id INTEGER PRIMARY KEY,
            zone_id INTEGER NOT NULL
                REFERENCES biosecurity_zones(id),
            block_id INTEGER REFERENCES blocks(id),
            pest TEXT NOT NULL CHECK (pest IN ('phylloxera',
                'mealybug', 'glassy_winged_sharpshooter', 'eutypa',
                'leafroll_virus', 'red_blotch_virus',
                'powdery_mildew', 'downy_mildew')),
            method TEXT NOT NULL DEFAULT 'visual' CHECK (method IN
                ('visual', 'root_dig', 'trap', 'lab_sample', 'dog')),
            vines_checked INTEGER NOT NULL CHECK (vines_checked > 0),
            positives INTEGER NOT NULL DEFAULT 0
                CHECK (positives >= 0),
            result TEXT NOT NULL DEFAULT 'clear' CHECK (result IN
                ('clear', 'suspect', 'confirmed')),
            inspected_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (positives <= vines_checked),
            CHECK ((result = 'clear') = (positives = 0))
        );
        CREATE INDEX idx_pest_inspections
            ON pest_inspections(zone_id, inspected_on);

        CREATE TABLE plant_material (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            kind TEXT NOT NULL CHECK (kind IN ('cuttings',
                'rootlings', 'potted_vines', 'seed')),
            variety TEXT NOT NULL DEFAULT '',
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            source TEXT NOT NULL,
            certificate_ref TEXT NOT NULL,
            received_on TEXT NOT NULL,
            quarantine_until TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in_quarantine'
                CHECK (status IN ('in_quarantine', 'released',
                    'rejected', 'destroyed')),
            released_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (quarantine_until >= received_on)
        );
        CREATE INDEX idx_plant_material
            ON plant_material(status, quarantine_until);

        CREATE TABLE material_inspections (
            id INTEGER PRIMARY KEY,
            material_id INTEGER NOT NULL
                REFERENCES plant_material(id),
            result TEXT NOT NULL CHECK (result IN
                ('clear', 'suspect', 'confirmed')),
            inspected_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_material_inspections
            ON material_inspections(material_id, inspected_on);

        CREATE TABLE biosecurity_incidents (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            zone_id INTEGER NOT NULL
                REFERENCES biosecurity_zones(id),
            pest TEXT NOT NULL CHECK (pest IN ('phylloxera',
                'mealybug', 'glassy_winged_sharpshooter', 'eutypa',
                'leafroll_virus', 'red_blotch_virus',
                'powdery_mildew', 'downy_mildew')),
            status TEXT NOT NULL DEFAULT 'reported' CHECK (status IN
                ('reported', 'contained', 'monitoring',
                 'eradicated')),
            reported_on TEXT NOT NULL,
            closed_on TEXT,
            summary TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_biosecurity_incidents
            ON biosecurity_incidents(zone_id, status);
        """,
    ),
    (
        58,
        """
        CREATE TABLE smoke_events (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            source TEXT NOT NULL CHECK (source IN ('wildfire',
                'hazard_reduction', 'neighbour_burn', 'other')),
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN
                ('active', 'ended', 'assessed')),
            started_on TEXT NOT NULL,
            ended_on TEXT,
            distance_km_scaled INTEGER
                CHECK (distance_km_scaled >= 0),
            wind_direction TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (ended_on IS NULL OR ended_on >= started_on)
        );

        CREATE TABLE smoke_readings (
            id INTEGER PRIMARY KEY,
            event_id INTEGER NOT NULL REFERENCES smoke_events(id),
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            reading_on TEXT NOT NULL,
            pm25_scaled INTEGER NOT NULL
                CHECK (pm25_scaled BETWEEN 0 AND 10000),
            hours_scaled INTEGER NOT NULL
                CHECK (hours_scaled BETWEEN 1 AND 240),
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (event_id, block_id, reading_on)
        );
        CREATE INDEX idx_smoke_readings
            ON smoke_readings(event_id, block_id);

        CREATE TABLE smoke_samples (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            event_id INTEGER NOT NULL REFERENCES smoke_events(id),
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            stage TEXT NOT NULL DEFAULT 'pre_harvest'
                CHECK (stage IN ('pre_veraison', 'veraison',
                    'pre_harvest', 'harvest')),
            sampled_on TEXT NOT NULL,
            guaiacol_scaled INTEGER NOT NULL
                CHECK (guaiacol_scaled >= 0),
            methylguaiacol_scaled INTEGER NOT NULL
                CHECK (methylguaiacol_scaled >= 0),
            lab TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_smoke_samples
            ON smoke_samples(event_id, block_id, sampled_on);

        CREATE TABLE smoke_decisions (
            id INTEGER PRIMARY KEY,
            event_id INTEGER NOT NULL REFERENCES smoke_events(id),
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            sample_id INTEGER NOT NULL REFERENCES smoke_samples(id),
            decision TEXT NOT NULL CHECK (decision IN
                ('accept', 'monitor', 'divert', 'reject')),
            risk_at_decision TEXT NOT NULL CHECK (risk_at_decision IN
                ('low', 'moderate', 'high', 'severe')),
            reason TEXT NOT NULL DEFAULT '',
            decided_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_smoke_decisions
            ON smoke_decisions(event_id, block_id, id);

        CREATE TABLE smoke_mitigations (
            id INTEGER PRIMARY KEY,
            event_id INTEGER NOT NULL REFERENCES smoke_events(id),
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            action TEXT NOT NULL CHECK (action IN ('fruit_washing',
                'carbon_fining', 'reverse_osmosis',
                'blending_dilution', 'early_harvest', 'hand_sorting',
                'other')),
            cost_cents INTEGER NOT NULL DEFAULT 0
                CHECK (cost_cents >= 0),
            done_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_smoke_mitigations
            ON smoke_mitigations(event_id, block_id);
        """,
    ),
    (
        59,
        """
        CREATE TABLE solera_systems (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            style TEXT NOT NULL CHECK (style IN ('fino', 'manzanilla',
                'amontillado', 'oloroso', 'palo_cortado',
                'pedro_ximenez', 'moscatel', 'other')),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'resting', 'retired')),
            founded_on TEXT NOT NULL,
            target_age_years_x10 INTEGER NOT NULL
                CHECK (target_age_years_x10 > 0),
            max_draw_pct_x10 INTEGER NOT NULL
                CHECK (max_draw_pct_x10 BETWEEN 1 AND 1000),
            min_rest_days INTEGER NOT NULL DEFAULT 90
                CHECK (min_rest_days >= 0),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE solera_scales (
            id INTEGER PRIMARY KEY,
            system_id INTEGER NOT NULL REFERENCES solera_systems(id),
            level INTEGER NOT NULL CHECK (level BETWEEN 0 AND 12),
            name TEXT NOT NULL,
            butts INTEGER NOT NULL CHECK (butts >= 1),
            capacity_ml INTEGER NOT NULL CHECK (capacity_ml > 0),
            volume_ml INTEGER NOT NULL DEFAULT 0
                CHECK (volume_ml >= 0 AND volume_ml <= capacity_ml),
            weighted_ml_days INTEGER NOT NULL DEFAULT 0
                CHECK (weighted_ml_days >= 0),
            updated_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (system_id, level)
        );
        CREATE INDEX idx_solera_scales
            ON solera_scales(system_id, level);

        CREATE TABLE solera_movements (
            id INTEGER PRIMARY KEY,
            system_id INTEGER NOT NULL REFERENCES solera_systems(id),
            kind TEXT NOT NULL CHECK (kind IN ('saca', 'rocio',
                'sobretabla', 'merma')),
            from_level INTEGER CHECK (from_level IS NULL
                OR from_level BETWEEN 0 AND 12),
            to_level INTEGER CHECK (to_level IS NULL
                OR to_level BETWEEN 0 AND 12),
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            avg_age_days_x10 INTEGER NOT NULL DEFAULT 0
                CHECK (avg_age_days_x10 >= 0),
            moved_on TEXT NOT NULL,
            reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (from_level IS NOT NULL OR to_level IS NOT NULL)
        );
        CREATE INDEX idx_solera_movements
            ON solera_movements(system_id, kind, moved_on);

        CREATE TABLE solera_checks (
            id INTEGER PRIMARY KEY,
            system_id INTEGER NOT NULL REFERENCES solera_systems(id),
            level INTEGER NOT NULL CHECK (level BETWEEN 0 AND 12),
            checked_on TEXT NOT NULL,
            alcohol_pct_x10 INTEGER NOT NULL
                CHECK (alcohol_pct_x10 BETWEEN 0 AND 250),
            va_x100 INTEGER NOT NULL CHECK (va_x100 >= 0),
            flor_pct INTEGER CHECK (flor_pct IS NULL
                OR flor_pct BETWEEN 0 AND 100),
            flags TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_solera_checks
            ON solera_checks(system_id, checked_on);
        """,
    ),
    (
        60,
        """
        CREATE TABLE kegs (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            size_ml INTEGER NOT NULL CHECK (size_ml > 0),
            material TEXT NOT NULL DEFAULT 'stainless'
                CHECK (material IN ('stainless', 'pet')),
            status TEXT NOT NULL DEFAULT 'dirty'
                CHECK (status IN ('dirty', 'cleaned', 'filled',
                    'at_customer', 'maintenance', 'lost', 'retired')),
            deposit_cents INTEGER NOT NULL DEFAULT 0
                CHECK (deposit_cents >= 0),
            acquired_on TEXT NOT NULL,
            cycles INTEGER NOT NULL DEFAULT 0 CHECK (cycles >= 0),
            clean_failures INTEGER NOT NULL DEFAULT 0
                CHECK (clean_failures >= 0),
            last_cleaned_on TEXT,
            last_pressure_test_on TEXT,
            current_customer_id INTEGER REFERENCES customers(id),
            current_lot_id INTEGER REFERENCES wine_lots(id),
            filled_on TEXT,
            best_before_on TEXT,
            dispatched_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (status != 'at_customer'
                OR current_customer_id IS NOT NULL),
            CHECK (status NOT IN ('filled', 'at_customer')
                OR current_lot_id IS NOT NULL)
        );
        CREATE INDEX idx_kegs_status ON kegs(status, code);

        CREATE TABLE keg_events (
            id INTEGER PRIMARY KEY,
            keg_id INTEGER NOT NULL REFERENCES kegs(id),
            kind TEXT NOT NULL CHECK (kind IN ('registered', 'cleaned',
                'clean_failed', 'pressure_test', 'filled', 'dispatched',
                'returned', 'maintenance', 'repaired', 'lost', 'found',
                'retired')),
            customer_id INTEGER REFERENCES customers(id),
            lot_id INTEGER REFERENCES wine_lots(id),
            volume_ml INTEGER CHECK (volume_ml IS NULL OR volume_ml > 0),
            deposit_delta_cents INTEGER NOT NULL DEFAULT 0,
            damage_cents INTEGER NOT NULL DEFAULT 0
                CHECK (damage_cents >= 0),
            days_out INTEGER CHECK (days_out IS NULL OR days_out >= 0),
            condition TEXT NOT NULL DEFAULT '',
            event_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_keg_events ON keg_events(keg_id, event_on, id);
        """,
    ),
    (
        61,
        """
        CREATE TABLE crush_clients (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            licence_no TEXT NOT NULL DEFAULT '',
            contact TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL CHECK (status IN ('active', 'suspended')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE crush_contracts (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            client_id INTEGER NOT NULL REFERENCES crush_clients(id),
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2100),
            variety TEXT NOT NULL,
            service TEXT NOT NULL CHECK (service IN ('crush_only',
                'full_winemaking', 'storage', 'bottling')),
            status TEXT NOT NULL CHECK (status IN ('draft', 'active',
                'completed', 'cancelled')),
            contracted_kg_grams INTEGER NOT NULL
                CHECK (contracted_kg_grams > 0),
            crush_rate_cents_per_tonne INTEGER NOT NULL
                CHECK (crush_rate_cents_per_tonne >= 0),
            tolerance_pct_x10 INTEGER NOT NULL
                CHECK (tolerance_pct_x10 BETWEEN 0 AND 1000),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_crush_contracts
            ON crush_contracts(client_id, vintage, status);

        CREATE TABLE crush_intakes (
            id INTEGER PRIMARY KEY,
            contract_id INTEGER NOT NULL REFERENCES crush_contracts(id),
            received_on TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT '',
            kg_grams INTEGER NOT NULL CHECK (kg_grams > 0),
            rejected_kg_grams INTEGER NOT NULL DEFAULT 0
                CHECK (rejected_kg_grams >= 0
                    AND rejected_kg_grams <= kg_grams),
            brix_x10 INTEGER CHECK (brix_x10 IS NULL
                OR brix_x10 BETWEEN 0 AND 400),
            juice_ml INTEGER NOT NULL DEFAULT 0 CHECK (juice_ml >= 0),
            lot_ref TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_crush_intakes
            ON crush_intakes(contract_id, received_on);

        CREATE TABLE crush_operations (
            id INTEGER PRIMARY KEY,
            contract_id INTEGER NOT NULL REFERENCES crush_contracts(id),
            operation TEXT NOT NULL CHECK (operation IN ('pressing',
                'racking', 'filtration', 'cold_stabilisation',
                'bottling', 'storage_month', 'lab_analysis', 'other')),
            quantity_x100 INTEGER NOT NULL CHECK (quantity_x100 > 0),
            unit TEXT NOT NULL,
            rate_cents INTEGER NOT NULL CHECK (rate_cents >= 0),
            amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
            done_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_crush_operations
            ON crush_operations(contract_id, done_on);

        CREATE TABLE crush_charges (
            id INTEGER PRIMARY KEY,
            contract_id INTEGER NOT NULL REFERENCES crush_contracts(id),
            kind TEXT NOT NULL CHECK (kind IN ('crush', 'operation',
                'storage', 'adjustment')),
            description TEXT NOT NULL,
            amount_cents INTEGER NOT NULL,
            charged_on TEXT NOT NULL,
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_crush_charges
            ON crush_charges(contract_id, charged_on);

        CREATE TABLE crush_payments (
            id INTEGER PRIMARY KEY,
            contract_id INTEGER NOT NULL REFERENCES crush_contracts(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            method TEXT NOT NULL DEFAULT 'transfer',
            paid_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_crush_payments
            ON crush_payments(contract_id, paid_on);

        CREATE TABLE crush_releases (
            id INTEGER PRIMARY KEY,
            contract_id INTEGER NOT NULL REFERENCES crush_contracts(id),
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            released_on TEXT NOT NULL,
            destination TEXT NOT NULL DEFAULT '',
            override_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_crush_releases
            ON crush_releases(contract_id, released_on);
        """,
    ),
    (
        62,
        """
CREATE TABLE sanitation_chemicals (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('caustic', 'acid',
                'sanitiser', 'detergent', 'other')),
            reorder_below_ml INTEGER NOT NULL DEFAULT 0
                CHECK (reorder_below_ml >= 0),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE sanitation_plans (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            equipment_type TEXT NOT NULL CHECK (equipment_type IN
                ('tank', 'press', 'pump', 'hose', 'filler', 'crusher',
                 'barrel_rack', 'cellar_area', 'other')),
            area TEXT NOT NULL DEFAULT '',
            frequency_days INTEGER NOT NULL
                CHECK (frequency_days BETWEEN 1 AND 365),
            atp_limit_rlu INTEGER NOT NULL DEFAULT 150
                CHECK (atp_limit_rlu BETWEEN 1 AND 100000),
            micro_limit_cfu INTEGER NOT NULL DEFAULT 10
                CHECK (micro_limit_cfu BETWEEN 0 AND 100000),
            requires_swab INTEGER NOT NULL DEFAULT 1
                CHECK (requires_swab IN (0, 1)),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_sanitation_plans
            ON sanitation_plans(equipment_type, status);

        CREATE TABLE sanitation_plan_steps (
            id INTEGER PRIMARY KEY,
            plan_id INTEGER NOT NULL REFERENCES sanitation_plans(id),
            step_no INTEGER NOT NULL CHECK (step_no > 0),
            kind TEXT NOT NULL CHECK (kind IN ('pre_rinse',
                'caustic_wash', 'acid_wash', 'sanitise', 'final_rinse',
                'steam', 'other')),
            chemical_id INTEGER REFERENCES sanitation_chemicals(id),
            min_concentration_pct_x100 INTEGER NOT NULL DEFAULT 0
                CHECK (min_concentration_pct_x100 BETWEEN 0 AND 10000),
            min_contact_minutes INTEGER NOT NULL DEFAULT 0
                CHECK (min_contact_minutes BETWEEN 0 AND 1440),
            min_temperature_c_x10 INTEGER NOT NULL DEFAULT 0
                CHECK (min_temperature_c_x10 BETWEEN -100 AND 1200),
            planned_dose_ml INTEGER NOT NULL DEFAULT 0
                CHECK (planned_dose_ml >= 0),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (plan_id, step_no),
            CHECK (chemical_id IS NULL
                OR min_concentration_pct_x100 > 0)
        );
        CREATE INDEX idx_sanitation_plan_steps
            ON sanitation_plan_steps(plan_id, step_no);

        CREATE TABLE sanitation_assets (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            equipment_type TEXT NOT NULL CHECK (equipment_type IN
                ('tank', 'press', 'pump', 'hose', 'filler', 'crusher',
                 'barrel_rack', 'cellar_area', 'other')),
            area TEXT NOT NULL DEFAULT '',
            plan_id INTEGER NOT NULL REFERENCES sanitation_plans(id),
            commissioned_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_sanitation_assets
            ON sanitation_assets(plan_id, equipment_type);

        CREATE TABLE sanitation_chemical_receipts (
            id INTEGER PRIMARY KEY,
            chemical_id INTEGER NOT NULL
                REFERENCES sanitation_chemicals(id),
            batch TEXT NOT NULL COLLATE NOCASE,
            quantity_ml INTEGER NOT NULL CHECK (quantity_ml > 0),
            cost_cents INTEGER NOT NULL DEFAULT 0
                CHECK (cost_cents >= 0),
            received_on TEXT NOT NULL,
            expiry_on TEXT CHECK (expiry_on IS NULL
                OR expiry_on >= received_on),
            supplier TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (chemical_id, batch)
        );
        CREATE INDEX idx_sanitation_receipts
            ON sanitation_chemical_receipts(chemical_id, received_on);

        CREATE TABLE sanitation_cleans (
            id INTEGER PRIMARY KEY,
            asset_id INTEGER NOT NULL REFERENCES sanitation_assets(id),
            plan_id INTEGER NOT NULL REFERENCES sanitation_plans(id),
            performed_on TEXT NOT NULL,
            operator TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('passed', 'failed')),
            failure_reasons TEXT NOT NULL DEFAULT '',
            chemical_id INTEGER NOT NULL
                REFERENCES sanitation_chemicals(id),
            chemical_batch TEXT NOT NULL COLLATE NOCASE,
            chemical_used_ml INTEGER NOT NULL
                CHECK (chemical_used_ml > 0),
            chemical_cost_cents INTEGER NOT NULL DEFAULT 0
                CHECK (chemical_cost_cents >= 0),
            measured_concentration_pct_x100 INTEGER NOT NULL
                CHECK (measured_concentration_pct_x100
                    BETWEEN 0 AND 10000),
            measured_temperature_c_x10 INTEGER NOT NULL
                CHECK (measured_temperature_c_x10
                    BETWEEN -100 AND 1200),
            contact_minutes INTEGER NOT NULL
                CHECK (contact_minutes BETWEEN 0 AND 1440),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((status = 'passed' AND failure_reasons = '')
                OR (status = 'failed' AND failure_reasons <> ''))
        );
        CREATE INDEX idx_sanitation_cleans_asset
            ON sanitation_cleans(asset_id, performed_on, status);
        CREATE INDEX idx_sanitation_cleans_chemical
            ON sanitation_cleans(chemical_id, chemical_batch);

        CREATE TABLE sanitation_swabs (
            id INTEGER PRIMARY KEY,
            clean_id INTEGER NOT NULL REFERENCES sanitation_cleans(id),
            kind TEXT NOT NULL CHECK (kind IN ('atp', 'micro')),
            reading INTEGER NOT NULL
                CHECK (reading BETWEEN 0 AND 1000000),
            limit_value INTEGER NOT NULL CHECK (limit_value >= 0),
            result TEXT NOT NULL CHECK (result IN ('passed', 'failed')),
            taken_on TEXT NOT NULL,
            location TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (clean_id, kind),
            CHECK ((result = 'passed' AND reading <= limit_value)
                OR (result = 'failed' AND reading > limit_value))
        );
        CREATE INDEX idx_sanitation_swabs
            ON sanitation_swabs(clean_id, result);
        """,
    ),
    (
        63,
        """
CREATE TABLE fault_types (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            category TEXT NOT NULL CHECK (category IN
                ('microbial', 'oxidative', 'reductive', 'chemical',
                 'physical')),
            markers TEXT NOT NULL DEFAULT '',
            marker TEXT NOT NULL CHECK (marker IN
                ('volatile_acidity', 'free_so2', 'total_so2',
                 'dissolved_o2', 'h2s_score', 'ethyl_acetate',
                 'brett_4ep', 'acetaldehyde', 'copper_residual',
                 'turbidity')),
            marker_unit TEXT NOT NULL,
            direction TEXT NOT NULL DEFAULT 'above'
                CHECK (direction IN ('above', 'below')),
            suspect_threshold_x1000 INTEGER NOT NULL
                CHECK (suspect_threshold_x1000 >= 0),
            confirm_threshold_x1000 INTEGER NOT NULL
                CHECK (confirm_threshold_x1000 >= 0),
            resolve_threshold_x1000 INTEGER NOT NULL
                CHECK (resolve_threshold_x1000 >= 0),
            default_severity TEXT NOT NULL DEFAULT 'moderate'
                CHECK (default_severity IN
                    ('low', 'moderate', 'high', 'severe')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((direction = 'above'
                    AND resolve_threshold_x1000
                        <= suspect_threshold_x1000
                    AND suspect_threshold_x1000
                        < confirm_threshold_x1000)
                OR (direction = 'below'
                    AND confirm_threshold_x1000
                        < suspect_threshold_x1000
                    AND suspect_threshold_x1000
                        <= resolve_threshold_x1000))
        );
        CREATE INDEX idx_fault_types_category
            ON fault_types(category, code);

        CREATE TABLE fault_cases (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            fault_type_id INTEGER NOT NULL
                REFERENCES fault_types(id),
            lot_ref TEXT NOT NULL COLLATE NOCASE,
            vintage INTEGER NOT NULL
                CHECK (vintage BETWEEN 1900 AND 2100),
            variety TEXT NOT NULL,
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            status TEXT NOT NULL DEFAULT 'suspected'
                CHECK (status IN ('suspected', 'confirmed',
                    'resolved', 'downgraded', 'destroyed')),
            severity TEXT NOT NULL DEFAULT 'moderate'
                CHECK (severity IN
                    ('low', 'moderate', 'high', 'severe')),
            opened_on TEXT NOT NULL,
            confirmed_on TEXT,
            closed_on TEXT,
            resolution TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (confirmed_on IS NULL
                OR confirmed_on >= opened_on),
            CHECK (closed_on IS NULL OR closed_on >= opened_on),
            CHECK ((status IN ('suspected', 'confirmed')
                    AND closed_on IS NULL)
                OR (status IN ('resolved', 'downgraded', 'destroyed')
                    AND closed_on IS NOT NULL
                    AND resolution <> '')),
            CHECK (status <> 'confirmed' OR confirmed_on IS NOT NULL)
        );
        CREATE INDEX idx_fault_cases_lot
            ON fault_cases(lot_ref, status);
        CREATE INDEX idx_fault_cases_open
            ON fault_cases(status, severity, opened_on);
        CREATE INDEX idx_fault_cases_type
            ON fault_cases(fault_type_id, status);

        CREATE TABLE fault_observations (
            id INTEGER PRIMARY KEY,
            case_id INTEGER NOT NULL REFERENCES fault_cases(id),
            kind TEXT NOT NULL CHECK (kind IN ('lab', 'sensory')),
            marker TEXT NOT NULL CHECK (marker IN
                ('volatile_acidity', 'free_so2', 'total_so2',
                 'dissolved_o2', 'h2s_score', 'ethyl_acetate',
                 'brett_4ep', 'acetaldehyde', 'copper_residual',
                 'turbidity')),
            reading_x1000 INTEGER NOT NULL
                CHECK (reading_x1000 >= 0),
            level TEXT NOT NULL CHECK (level IN
                ('clear', 'suspect', 'confirm', 'supporting')),
            observer TEXT NOT NULL,
            observed_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_fault_observations_case
            ON fault_observations(case_id, observed_on, level);

        CREATE TABLE fault_plans (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            case_id INTEGER NOT NULL REFERENCES fault_cases(id),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'completed', 'abandoned')),
            created_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE UNIQUE INDEX idx_fault_plans_one_active
            ON fault_plans(case_id) WHERE status = 'active';
        CREATE INDEX idx_fault_plans_case
            ON fault_plans(case_id, status);

        CREATE TABLE fault_plan_steps (
            id INTEGER PRIMARY KEY,
            plan_id INTEGER NOT NULL REFERENCES fault_plans(id),
            step_no INTEGER NOT NULL CHECK (step_no > 0),
            treatment TEXT NOT NULL CHECK (treatment IN
                ('copper_fining', 'so2_addition', 'racking_aeration',
                 'filtration', 'sterile_filtration', 'bentonite_fining',
                 'carbon_treatment', 'blending_away', 'downgrade',
                 'destroy')),
            required INTEGER NOT NULL DEFAULT 1
                CHECK (required IN (0, 1)),
            dose_mg_per_l_x100 INTEGER NOT NULL DEFAULT 0
                CHECK (dose_mg_per_l_x100 >= 0),
            planned_volume_ml INTEGER NOT NULL
                CHECK (planned_volume_ml > 0),
            planned_dose_grams_x1000 INTEGER NOT NULL DEFAULT 0
                CHECK (planned_dose_grams_x1000 >= 0),
            status TEXT NOT NULL DEFAULT 'pending'
                CHECK (status IN ('pending', 'done', 'skipped')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (plan_id, step_no),
            CHECK (treatment NOT IN ('copper_fining', 'so2_addition',
                    'bentonite_fining', 'carbon_treatment')
                OR dose_mg_per_l_x100 > 0),
            CHECK (treatment <> 'copper_fining'
                OR dose_mg_per_l_x100 <= 50),
            CHECK (treatment <> 'so2_addition'
                OR dose_mg_per_l_x100 <= 5000)
        );
        CREATE INDEX idx_fault_plan_steps
            ON fault_plan_steps(plan_id, step_no, status);

        CREATE TABLE fault_treatments (
            id INTEGER PRIMARY KEY,
            case_id INTEGER NOT NULL REFERENCES fault_cases(id),
            plan_step_id INTEGER NOT NULL UNIQUE
                REFERENCES fault_plan_steps(id),
            treatment TEXT NOT NULL CHECK (treatment IN
                ('copper_fining', 'so2_addition', 'racking_aeration',
                 'filtration', 'sterile_filtration', 'bentonite_fining',
                 'carbon_treatment', 'blending_away', 'downgrade',
                 'destroy')),
            performed_on TEXT NOT NULL,
            operator TEXT NOT NULL,
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            dose_mg_per_l_x100 INTEGER NOT NULL DEFAULT 0
                CHECK (dose_mg_per_l_x100 >= 0),
            dose_grams_x1000 INTEGER NOT NULL DEFAULT 0
                CHECK (dose_grams_x1000 >= 0),
            cost_cents INTEGER NOT NULL DEFAULT 0
                CHECK (cost_cents >= 0),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (treatment <> 'copper_fining'
                OR dose_mg_per_l_x100 <= 50),
            CHECK (treatment <> 'so2_addition'
                OR dose_mg_per_l_x100 <= 5000)
        );
        CREATE INDEX idx_fault_treatments_case
            ON fault_treatments(case_id, performed_on);
        CREATE INDEX idx_fault_treatments_kind
            ON fault_treatments(treatment, performed_on);

        CREATE TABLE fault_retests (
            id INTEGER PRIMARY KEY,
            case_id INTEGER NOT NULL REFERENCES fault_cases(id),
            treatment_id INTEGER REFERENCES fault_treatments(id),
            marker TEXT NOT NULL CHECK (marker IN
                ('volatile_acidity', 'free_so2', 'total_so2',
                 'dissolved_o2', 'h2s_score', 'ethyl_acetate',
                 'brett_4ep', 'acetaldehyde', 'copper_residual',
                 'turbidity')),
            reading_x1000 INTEGER NOT NULL
                CHECK (reading_x1000 >= 0),
            result TEXT NOT NULL CHECK (result IN
                ('resolved', 'still_over')),
            severity_after TEXT NOT NULL CHECK (severity_after IN
                ('low', 'moderate', 'high', 'severe')),
            tested_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_fault_retests_case
            ON fault_retests(case_id, tested_on, result);
        """,
    ),
    (
        64,
        """
        CREATE TABLE pomace_streams (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('marc', 'seeds',
                'skins', 'lees', 'tartrate', 'stems', 'other')),
            expected_yield_kg_per_tonne_x10 INTEGER NOT NULL DEFAULT 0
                CHECK (expected_yield_kg_per_tonne_x10
                    BETWEEN 0 AND 10000),
            storage_limit_days INTEGER NOT NULL
                CHECK (storage_limit_days BETWEEN 1 AND 3650),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_pomace_streams
            ON pomace_streams(kind, status);

        CREATE TABLE pomace_buyers (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            contact TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'inactive')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE pomace_batches (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            stream_id INTEGER NOT NULL
                REFERENCES pomace_streams(id),
            source_ref TEXT NOT NULL,
            received_on TEXT NOT NULL,
            quantity_g INTEGER NOT NULL CHECK (quantity_g > 0),
            crush_tonnes_x1000 INTEGER NOT NULL DEFAULT 0
                CHECK (crush_tonnes_x1000 >= 0),
            moisture_pct_x100 INTEGER NOT NULL DEFAULT 0
                CHECK (moisture_pct_x100 BETWEEN 0 AND 10000),
            status TEXT NOT NULL DEFAULT 'received'
                CHECK (status IN ('received', 'processing',
                    'processed', 'sold', 'disposed')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_pomace_batches_stream
            ON pomace_batches(stream_id, received_on, status);

        CREATE TABLE pomace_contracts (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            buyer_id INTEGER NOT NULL REFERENCES pomace_buyers(id),
            product TEXT NOT NULL CHECK (product IN ('seed_oil',
                'compost', 'tartrate', 'spirit', 'animal_feed',
                'grape_seed', 'dried_skins', 'soil_amendment',
                'other')),
            unit TEXT NOT NULL CHECK (unit IN ('kg', 'l')),
            price_cents_per_unit INTEGER NOT NULL
                CHECK (price_cents_per_unit > 0),
            min_lot_units INTEGER NOT NULL DEFAULT 0
                CHECK (min_lot_units >= 0),
            starts_on TEXT NOT NULL,
            ends_on TEXT CHECK (ends_on IS NULL
                OR ends_on >= starts_on),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'ended')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((product IN ('seed_oil', 'spirit') AND unit = 'l')
                OR (product NOT IN ('seed_oil', 'spirit')
                    AND unit = 'kg'))
        );
        CREATE INDEX idx_pomace_contracts_buyer
            ON pomace_contracts(buyer_id, product, status);

        CREATE TABLE pomace_runs (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES pomace_batches(id),
            product TEXT NOT NULL CHECK (product IN ('seed_oil',
                'compost', 'tartrate', 'spirit', 'animal_feed',
                'grape_seed', 'dried_skins', 'soil_amendment',
                'other')),
            unit TEXT NOT NULL CHECK (unit IN ('kg', 'l')),
            processed_on TEXT NOT NULL,
            operator TEXT NOT NULL,
            method TEXT NOT NULL DEFAULT '',
            input_g INTEGER NOT NULL CHECK (input_g > 0),
            output_g INTEGER NOT NULL CHECK (output_g >= 0),
            output_ml INTEGER NOT NULL DEFAULT 0
                CHECK (output_ml >= 0),
            loss_g INTEGER NOT NULL DEFAULT 0 CHECK (loss_g >= 0),
            cost_cents INTEGER NOT NULL DEFAULT 0
                CHECK (cost_cents >= 0),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (output_g + loss_g <= input_g),
            CHECK ((unit = 'l' AND output_ml > 0)
                OR (unit = 'kg' AND output_ml = 0
                    AND output_g > 0)),
            CHECK ((product IN ('seed_oil', 'spirit') AND unit = 'l')
                OR (product NOT IN ('seed_oil', 'spirit')
                    AND unit = 'kg'))
        );
        CREATE INDEX idx_pomace_runs_batch
            ON pomace_runs(batch_id, processed_on);
        CREATE INDEX idx_pomace_runs_product
            ON pomace_runs(product, processed_on, id);

        CREATE TABLE pomace_sales (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            buyer_id INTEGER NOT NULL REFERENCES pomace_buyers(id),
            contract_id INTEGER REFERENCES pomace_contracts(id),
            product TEXT NOT NULL CHECK (product IN ('seed_oil',
                'compost', 'tartrate', 'spirit', 'animal_feed',
                'grape_seed', 'dried_skins', 'soil_amendment',
                'other')),
            unit TEXT NOT NULL CHECK (unit IN ('kg', 'l')),
            quantity_units INTEGER NOT NULL
                CHECK (quantity_units > 0),
            price_cents_per_unit INTEGER NOT NULL
                CHECK (price_cents_per_unit > 0),
            amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
            sold_on TEXT NOT NULL,
            due_on TEXT NOT NULL CHECK (due_on >= sold_on),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((product IN ('seed_oil', 'spirit') AND unit = 'l')
                OR (product NOT IN ('seed_oil', 'spirit')
                    AND unit = 'kg'))
        );
        CREATE INDEX idx_pomace_sales_buyer
            ON pomace_sales(buyer_id, sold_on);
        CREATE INDEX idx_pomace_sales_product
            ON pomace_sales(product, sold_on);

        CREATE TABLE pomace_sale_allocations (
            id INTEGER PRIMARY KEY,
            sale_id INTEGER NOT NULL REFERENCES pomace_sales(id),
            run_id INTEGER NOT NULL REFERENCES pomace_runs(id),
            quantity_units INTEGER NOT NULL
                CHECK (quantity_units > 0),
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (sale_id, run_id)
        );
        CREATE INDEX idx_pomace_allocations_run
            ON pomace_sale_allocations(run_id);
        CREATE INDEX idx_pomace_allocations_sale
            ON pomace_sale_allocations(sale_id);

        CREATE TABLE pomace_payments (
            id INTEGER PRIMARY KEY,
            sale_id INTEGER NOT NULL REFERENCES pomace_sales(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            paid_on TEXT NOT NULL,
            method TEXT NOT NULL DEFAULT '',
            reference TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_pomace_payments_sale
            ON pomace_payments(sale_id, paid_on);

        CREATE TABLE pomace_disposals (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER REFERENCES pomace_batches(id),
            run_id INTEGER REFERENCES pomace_runs(id),
            quantity_units INTEGER NOT NULL
                CHECK (quantity_units > 0),
            quantity_g INTEGER NOT NULL CHECK (quantity_g >= 0),
            reason TEXT NOT NULL CHECK (reason IN ('spoiled',
                'contaminated', 'unsellable', 'spilled',
                'regulatory', 'other')),
            method TEXT NOT NULL CHECK (method IN ('landfill',
                'composted_on_site', 'incineration',
                'anaerobic_digestion', 'land_spread', 'other')),
            disposed_on TEXT NOT NULL,
            cost_cents INTEGER NOT NULL DEFAULT 0
                CHECK (cost_cents >= 0),
            compliance_note TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK ((batch_id IS NULL) <> (run_id IS NULL))
        );
        CREATE INDEX idx_pomace_disposals_batch
            ON pomace_disposals(batch_id, disposed_on);
        CREATE INDEX idx_pomace_disposals_run
            ON pomace_disposals(run_id, disposed_on);
        """,
    ),
    (
        65,
        """
        CREATE TABLE fortified_styles (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            family TEXT NOT NULL CHECK (family IN ('port', 'sherry',
                'muscat', 'madeira', 'other')),
            alcohol_min_x100 INTEGER NOT NULL
                CHECK (alcohol_min_x100 BETWEEN 100 AND 3000),
            alcohol_max_x100 INTEGER NOT NULL
                CHECK (alcohol_max_x100 BETWEEN 100 AND 3000),
            sugar_min_x10 INTEGER NOT NULL
                CHECK (sugar_min_x10 BETWEEN 0 AND 4000),
            sugar_max_x10 INTEGER NOT NULL
                CHECK (sugar_max_x10 BETWEEN 0 AND 4000),
            min_age_months INTEGER NOT NULL
                CHECK (min_age_months BETWEEN 0 AND 600),
            ageing_vessel TEXT NOT NULL CHECK (ageing_vessel IN
                ('barrel', 'bottle', 'both')),
            flor_required INTEGER NOT NULL DEFAULT 0
                CHECK (flor_required IN (0, 1)),
            age_indication INTEGER NOT NULL DEFAULT 0
                CHECK (age_indication IN (0, 1)),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (alcohol_max_x100 >= alcohol_min_x100),
            CHECK (sugar_max_x10 >= sugar_min_x10)
        );
        CREATE INDEX idx_fortified_styles
            ON fortified_styles(family, status);

        CREATE TABLE fortified_spirit_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            supplier TEXT NOT NULL DEFAULT '',
            strength_x100 INTEGER NOT NULL
                CHECK (strength_x100 BETWEEN 1000 AND 10000),
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            cost_cents_per_litre INTEGER NOT NULL DEFAULT 0
                CHECK (cost_cents_per_litre >= 0),
            received_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_fortified_spirit
            ON fortified_spirit_lots(status, received_on);

        CREATE TABLE fortified_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            style_id INTEGER NOT NULL
                REFERENCES fortified_styles(id),
            source_kind TEXT NOT NULL
                CHECK (source_kind IN ('fortified', 'blend')),
            base_ref TEXT NOT NULL DEFAULT '',
            vintage_year INTEGER CHECK (vintage_year IS NULL
                OR vintage_year BETWEEN 1900 AND 2100),
            initial_volume_ml INTEGER NOT NULL
                CHECK (initial_volume_ml > 0),
            alcohol_x100 INTEGER NOT NULL
                CHECK (alcohol_x100 BETWEEN 0 AND 10000),
            sugar_x10 INTEGER NOT NULL
                CHECK (sugar_x10 BETWEEN 0 AND 4000),
            age_credit_days_x10 INTEGER NOT NULL DEFAULT 0
                CHECK (age_credit_days_x10 >= 0),
            created_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'ageing'
                CHECK (status IN ('ageing', 'released',
                    'blended', 'depleted')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_fortified_lots_style
            ON fortified_lots(style_id, status, created_on);

        CREATE TABLE fortified_runs (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL UNIQUE
                REFERENCES fortified_lots(id),
            style_id INTEGER NOT NULL
                REFERENCES fortified_styles(id),
            spirit_lot_id INTEGER NOT NULL
                REFERENCES fortified_spirit_lots(id),
            base_ref TEXT NOT NULL,
            base_volume_ml INTEGER NOT NULL
                CHECK (base_volume_ml > 0),
            base_alcohol_x100 INTEGER NOT NULL
                CHECK (base_alcohol_x100 BETWEEN 0 AND 3000),
            sugar_at_fortification_x10 INTEGER NOT NULL
                CHECK (sugar_at_fortification_x10
                    BETWEEN 0 AND 4000),
            target_alcohol_x100 INTEGER NOT NULL
                CHECK (target_alcohol_x100 BETWEEN 100 AND 3000),
            computed_spirit_ml INTEGER NOT NULL
                CHECK (computed_spirit_ml > 0),
            actual_spirit_ml INTEGER NOT NULL
                CHECK (actual_spirit_ml > 0),
            variance_ml INTEGER NOT NULL,
            variance_flag INTEGER NOT NULL DEFAULT 0
                CHECK (variance_flag IN (0, 1)),
            result_volume_ml INTEGER NOT NULL
                CHECK (result_volume_ml > 0),
            result_alcohol_x100 INTEGER NOT NULL
                CHECK (result_alcohol_x100 BETWEEN 0 AND 10000),
            result_sugar_x10 INTEGER NOT NULL
                CHECK (result_sugar_x10 BETWEEN 0 AND 4000),
            spirit_cost_cents INTEGER NOT NULL DEFAULT 0
                CHECK (spirit_cost_cents >= 0),
            override_reason TEXT NOT NULL DEFAULT '',
            operator TEXT NOT NULL,
            run_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (result_volume_ml
                = base_volume_ml + actual_spirit_ml),
            CHECK (variance_ml
                = actual_spirit_ml - computed_spirit_ml)
        );
        CREATE INDEX idx_fortified_runs_spirit
            ON fortified_runs(spirit_lot_id, run_on);
        CREATE INDEX idx_fortified_runs_style
            ON fortified_runs(style_id, run_on);

        CREATE TABLE fortified_blends (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL UNIQUE
                REFERENCES fortified_lots(id),
            style_id INTEGER NOT NULL
                REFERENCES fortified_styles(id),
            total_volume_ml INTEGER NOT NULL
                CHECK (total_volume_ml > 0),
            weighted_alcohol_x100 INTEGER NOT NULL
                CHECK (weighted_alcohol_x100 BETWEEN 0 AND 10000),
            weighted_sugar_x10 INTEGER NOT NULL
                CHECK (weighted_sugar_x10 BETWEEN 0 AND 4000),
            average_age_days_x10 INTEGER NOT NULL
                CHECK (average_age_days_x10 >= 0),
            indication_years INTEGER CHECK (indication_years IS NULL
                OR indication_years IN (10, 20, 30, 40)),
            claimed_indication_years INTEGER
                CHECK (claimed_indication_years IS NULL
                    OR claimed_indication_years IN (10, 20, 30, 40)),
            blended_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_fortified_blends_style
            ON fortified_blends(style_id, blended_on);

        CREATE TABLE fortified_blend_components (
            id INTEGER PRIMARY KEY,
            blend_id INTEGER NOT NULL
                REFERENCES fortified_blends(id),
            source_lot_id INTEGER NOT NULL
                REFERENCES fortified_lots(id),
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            age_days_x10 INTEGER NOT NULL
                CHECK (age_days_x10 >= 0),
            alcohol_x100 INTEGER NOT NULL
                CHECK (alcohol_x100 BETWEEN 0 AND 10000),
            sugar_x10 INTEGER NOT NULL
                CHECK (sugar_x10 BETWEEN 0 AND 4000),
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (blend_id, source_lot_id)
        );
        CREATE INDEX idx_fortified_components_source
            ON fortified_blend_components(source_lot_id);
        CREATE INDEX idx_fortified_components_blend
            ON fortified_blend_components(blend_id);

        CREATE TABLE fortified_ageing (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES fortified_lots(id),
            vessel_kind TEXT NOT NULL
                CHECK (vessel_kind IN ('barrel', 'bottle')),
            vessel_ref TEXT NOT NULL,
            started_on TEXT NOT NULL,
            ended_on TEXT CHECK (ended_on IS NULL
                OR ended_on >= started_on),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'ended')),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_fortified_ageing_lot
            ON fortified_ageing(lot_id, status, started_on);

        CREATE TABLE fortified_gaugings (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES fortified_lots(id),
            gauged_on TEXT NOT NULL,
            previous_volume_ml INTEGER NOT NULL
                CHECK (previous_volume_ml > 0),
            measured_volume_ml INTEGER NOT NULL
                CHECK (measured_volume_ml >= 0),
            loss_ml INTEGER NOT NULL CHECK (loss_ml >= 0),
            days_since_previous INTEGER NOT NULL
                CHECK (days_since_previous > 0),
            annual_evaporation_pct_x100 INTEGER NOT NULL
                CHECK (annual_evaporation_pct_x100 >= 0),
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (measured_volume_ml + loss_ml
                = previous_volume_ml)
        );
        CREATE INDEX idx_fortified_gaugings_lot
            ON fortified_gaugings(lot_id, gauged_on);

        CREATE TABLE fortified_flor_checks (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES fortified_lots(id),
            checked_on TEXT NOT NULL,
            flor_status TEXT NOT NULL CHECK (flor_status IN
                ('healthy', 'thin', 'broken', 'absent')),
            coverage_pct_x100 INTEGER NOT NULL DEFAULT 0
                CHECK (coverage_pct_x100 BETWEEN 0 AND 10000),
            action TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_fortified_flor_lot
            ON fortified_flor_checks(lot_id, checked_on);

        CREATE TABLE fortified_feedings (
            id INTEGER PRIMARY KEY,
            source_lot_id INTEGER NOT NULL
                REFERENCES fortified_lots(id),
            dest_lot_id INTEGER NOT NULL
                REFERENCES fortified_lots(id),
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            fed_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL,
            CHECK (source_lot_id <> dest_lot_id)
        );
        CREATE INDEX idx_fortified_feedings_source
            ON fortified_feedings(source_lot_id, fed_on);
        CREATE INDEX idx_fortified_feedings_dest
            ON fortified_feedings(dest_lot_id, fed_on);

        CREATE TABLE fortified_lab_checks (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES fortified_lots(id),
            checked_on TEXT NOT NULL,
            alcohol_x100 INTEGER NOT NULL
                CHECK (alcohol_x100 BETWEEN 0 AND 10000),
            sugar_x10 INTEGER NOT NULL
                CHECK (sugar_x10 BETWEEN 0 AND 4000),
            volatile_acidity_x100 INTEGER NOT NULL DEFAULT 0
                CHECK (volatile_acidity_x100 BETWEEN 0 AND 1000),
            free_so2_mg_l INTEGER NOT NULL DEFAULT 0
                CHECK (free_so2_mg_l BETWEEN 0 AND 500),
            passed INTEGER NOT NULL CHECK (passed IN (0, 1)),
            analyst TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_fortified_lab_lot
            ON fortified_lab_checks(lot_id, checked_on);

        CREATE TABLE fortified_releases (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES fortified_lots(id),
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            destination TEXT NOT NULL CHECK (destination IN
                ('bottling', 'bulk', 'sample', 'other')),
            reference TEXT NOT NULL DEFAULT '',
            indication_years INTEGER CHECK (indication_years IS NULL
                OR indication_years IN (10, 20, 30, 40)),
            released_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_fortified_releases_lot
            ON fortified_releases(lot_id, released_on);
        """,
    ),
    (
        66,
        """
        CREATE TABLE sample_recipients (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            channel TEXT NOT NULL CHECK (channel IN
                ('distributor', 'retail', 'press', 'influencer',
                 'partner')),
            contact TEXT NOT NULL DEFAULT '',
            email TEXT NOT NULL DEFAULT '',
            annual_cap_bottles INTEGER
                CHECK (annual_cap_bottles IS NULL
                       OR annual_cap_bottles BETWEEN 1 AND 10000),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'blocked')),
            block_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_sample_recipients_channel
            ON sample_recipients(channel, status);

        CREATE TABLE sample_requests (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            recipient_id INTEGER NOT NULL
                REFERENCES sample_recipients(id),
            stock_id INTEGER NOT NULL REFERENCES finished_stock(id),
            bottles INTEGER NOT NULL CHECK (bottles BETWEEN 1 AND 24),
            purpose TEXT NOT NULL DEFAULT '',
            repeat_reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'requested' CHECK (status IN
                ('requested', 'approved', 'dispatched', 'declined',
                 'cancelled')),
            requested_on TEXT NOT NULL,
            approved_on TEXT,
            dispatched_on TEXT,
            follow_up_due TEXT,
            bottle_cost_cents INTEGER
                CHECK (bottle_cost_cents IS NULL
                       OR bottle_cost_cents >= 0),
            shipping_cents INTEGER
                CHECK (shipping_cents IS NULL OR shipping_cents >= 0),
            cases_broken INTEGER NOT NULL DEFAULT 0
                CHECK (cases_broken >= 0),
            outcome TEXT NOT NULL DEFAULT 'pending' CHECK (outcome IN
                ('pending', 'listed', 'ordered', 'reviewed',
                 'rejected', 'no_response')),
            outcome_on TEXT,
            score INTEGER CHECK (score IS NULL
                                 OR score BETWEEN 0 AND 100),
            outcome_notes TEXT NOT NULL DEFAULT '',
            close_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (status != 'dispatched' OR dispatched_on IS NOT NULL),
            CHECK (outcome = 'pending' OR status = 'dispatched')
        );
        CREATE INDEX idx_sample_requests_recipient
            ON sample_requests(recipient_id, status, requested_on);
        CREATE INDEX idx_sample_requests_stock
            ON sample_requests(stock_id, requested_on);
        CREATE INDEX idx_sample_requests_follow_up
            ON sample_requests(status, outcome, follow_up_due);
        """,
    ),
    (
        67,
        """
        CREATE TABLE wildlife_deterrents (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            kind TEXT NOT NULL CHECK (kind IN
                ('gas_cannon', 'acoustic', 'kite', 'falconry',
                 'electric_fence', 'mesh_fence', 'guard_dogs',
                 'reflective_tape', 'scarecrow', 'other')),
            name TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            installed_on TEXT NOT NULL,
            service_interval_days INTEGER
                CHECK (service_interval_days IS NULL
                       OR service_interval_days BETWEEN 1 AND 3650),
            last_serviced_on TEXT,
            cost_cents INTEGER
                CHECK (cost_cents IS NULL OR cost_cents >= 0),
            retire_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE wildlife_deployments (
            id INTEGER PRIMARY KEY,
            deterrent_id INTEGER NOT NULL
                REFERENCES wildlife_deterrents(id),
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            deployed_from TEXT NOT NULL,
            deployed_to TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (deployed_to IS NULL
                   OR deployed_to >= deployed_from)
        );
        CREATE INDEX idx_wildlife_deployments_deterrent
            ON wildlife_deployments(deterrent_id, deployed_from);
        CREATE INDEX idx_wildlife_deployments_block
            ON wildlife_deployments(block_id, deployed_from);

        CREATE TABLE wildlife_observations (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            observed_on TEXT NOT NULL,
            species TEXT NOT NULL CHECK (species IN
                ('starling', 'blackbird', 'pigeon', 'parrot', 'deer',
                 'rabbit', 'hare', 'boar', 'possum', 'kangaroo',
                 'badger', 'fox', 'other')),
            animal_count INTEGER NOT NULL
                CHECK (animal_count BETWEEN 0 AND 1000000),
            clusters_sampled INTEGER NOT NULL
                CHECK (clusters_sampled BETWEEN 1 AND 1000000),
            clusters_damaged INTEGER NOT NULL
                CHECK (clusters_damaged BETWEEN 0 AND 1000000),
            expected_yield_g INTEGER
                CHECK (expected_yield_g IS NULL
                       OR expected_yield_g > 0),
            grape_price_cents_per_kg INTEGER
                CHECK (grape_price_cents_per_kg IS NULL
                       OR grape_price_cents_per_kg >= 0),
            observer TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (clusters_damaged <= clusters_sampled)
        );
        CREATE INDEX idx_wildlife_observations_block
            ON wildlife_observations(block_id, observed_on);
        CREATE INDEX idx_wildlife_observations_species
            ON wildlife_observations(species, observed_on);

        CREATE TABLE wildlife_actions (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            kind TEXT NOT NULL CHECK (kind IN
                ('fence_repair', 'habitat_work', 'extra_patrol',
                 'deterrent_move', 'trapping', 'shooting', 'other')),
            species TEXT NOT NULL DEFAULT '',
            done_on TEXT NOT NULL,
            permit_ref TEXT NOT NULL DEFAULT '',
            animals_removed INTEGER
                CHECK (animals_removed IS NULL
                       OR animals_removed BETWEEN 0 AND 1000000),
            cost_cents INTEGER
                CHECK (cost_cents IS NULL OR cost_cents >= 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (kind NOT IN ('trapping', 'shooting')
                   OR permit_ref != '')
        );
        CREATE INDEX idx_wildlife_actions_block
            ON wildlife_actions(block_id, done_on);
        """,
    ),
    (
        68,
        """
        CREATE TABLE trellis_systems (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            kind TEXT NOT NULL CHECK (kind IN
                ('vsp', 'gdc', 'lyre', 'pergola', 'bush',
                 'scott_henry', 'smart_dyson', 'other')),
            rows_covered INTEGER NOT NULL CHECK (rows_covered > 0),
            row_length_cm INTEGER NOT NULL CHECK (row_length_cm >= 100),
            posts_total INTEGER NOT NULL CHECK (posts_total >= 0),
            wires_per_row INTEGER NOT NULL
                CHECK (wires_per_row BETWEEN 0 AND 50),
            wire_material TEXT NOT NULL DEFAULT 'galvanised'
                CHECK (wire_material IN
                    ('stainless', 'galvanised', 'corten', 'plastic', 'other')),
            installed_on TEXT NOT NULL,
            expected_life_years INTEGER
                CHECK (expected_life_years IS NULL
                       OR expected_life_years BETWEEN 1 AND 100),
            cost_cents INTEGER CHECK (cost_cents IS NULL OR cost_cents >= 0),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            retire_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (kind != 'bush' OR wires_per_row = 0),
            CHECK (kind = 'bush' OR wires_per_row > 0)
        );
        CREATE INDEX idx_trellis_systems_block
            ON trellis_systems(block_id, status);

        CREATE TABLE trellis_inspections (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            system_id INTEGER NOT NULL REFERENCES trellis_systems(id),
            inspected_on TEXT NOT NULL,
            posts_checked INTEGER NOT NULL CHECK (posts_checked >= 0),
            posts_failed INTEGER NOT NULL CHECK (posts_failed >= 0),
            wires_checked INTEGER NOT NULL CHECK (wires_checked >= 0),
            wires_sagging INTEGER NOT NULL CHECK (wires_sagging >= 0),
            anchors_checked INTEGER NOT NULL CHECK (anchors_checked >= 0),
            anchors_failed INTEGER NOT NULL CHECK (anchors_failed >= 0),
            inspector TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (posts_failed <= posts_checked),
            CHECK (wires_sagging <= wires_checked),
            CHECK (anchors_failed <= anchors_checked),
            CHECK (posts_checked + wires_checked + anchors_checked > 0)
        );
        CREATE INDEX idx_trellis_inspections_system
            ON trellis_inspections(system_id, inspected_on);

        CREATE TABLE trellis_repairs (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            system_id INTEGER NOT NULL REFERENCES trellis_systems(id),
            inspection_id INTEGER REFERENCES trellis_inspections(id),
            kind TEXT NOT NULL CHECK (kind IN
                ('post_replace', 'wire_replace', 'wire_tension',
                 'anchor_reset', 'clip_replace', 'end_assembly', 'other')),
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            unit_cost_cents INTEGER NOT NULL CHECK (unit_cost_cents >= 0),
            planned_on TEXT NOT NULL,
            due_on TEXT,
            done_on TEXT,
            actual_cost_cents INTEGER
                CHECK (actual_cost_cents IS NULL OR actual_cost_cents >= 0),
            contractor TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'done', 'cancelled')),
            cancel_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (due_on IS NULL OR due_on >= planned_on),
            CHECK (status != 'done' OR done_on IS NOT NULL),
            CHECK (status != 'cancelled' OR cancel_reason != '')
        );
        CREATE INDEX idx_trellis_repairs_system
            ON trellis_repairs(system_id, status, due_on);
        """,
    ),
    (
        69,
        """
        CREATE TABLE erosion_features (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            kind TEXT NOT NULL CHECK (kind IN
                ('gully', 'rill', 'sheet_wash', 'bank_slip', 'track_wash',
                 'blocked_drain', 'sediment', 'other')),
            discovered_on TEXT NOT NULL,
            length_cm INTEGER NOT NULL CHECK (length_cm > 0),
            width_cm INTEGER CHECK (width_cm IS NULL OR width_cm > 0),
            depth_cm INTEGER CHECK (depth_cm IS NULL OR depth_cm > 0),
            area_centi_ha INTEGER NOT NULL CHECK (area_centi_ha > 0),
            location TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'monitored', 'remediated', 'closed')),
            close_override TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK ((width_cm IS NULL) = (depth_cm IS NULL))
        );
        CREATE INDEX idx_erosion_features_block
            ON erosion_features(block_id, status);

        CREATE TABLE erosion_assessments (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            feature_id INTEGER NOT NULL REFERENCES erosion_features(id),
            assessed_on TEXT NOT NULL,
            r_factor INTEGER NOT NULL CHECK (r_factor BETWEEN 1 AND 2000),
            k_milli INTEGER NOT NULL CHECK (k_milli BETWEEN 1 AND 700),
            ls_centi INTEGER NOT NULL CHECK (ls_centi BETWEEN 1 AND 5000),
            c_centi INTEGER NOT NULL CHECK (c_centi BETWEEN 1 AND 100),
            p_centi INTEGER NOT NULL CHECK (p_centi BETWEEN 1 AND 100),
            assessor TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_erosion_assessments_feature
            ON erosion_assessments(feature_id, assessed_on);

        CREATE TABLE erosion_works (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            feature_id INTEGER NOT NULL REFERENCES erosion_features(id),
            kind TEXT NOT NULL CHECK (kind IN
                ('cover_crop', 'mulching', 'drain_cut', 'check_dam',
                 'regrading', 'riprap', 'silt_fence', 'grassed_waterway',
                 'other')),
            planned_on TEXT NOT NULL,
            due_on TEXT,
            done_on TEXT,
            budget_cents INTEGER
                CHECK (budget_cents IS NULL OR budget_cents >= 0),
            actual_cost_cents INTEGER
                CHECK (actual_cost_cents IS NULL OR actual_cost_cents >= 0),
            contractor TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'done', 'cancelled')),
            cancel_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (due_on IS NULL OR due_on >= planned_on),
            CHECK (status != 'done' OR done_on IS NOT NULL),
            CHECK (status != 'cancelled' OR cancel_reason != '')
        );
        CREATE INDEX idx_erosion_works_feature
            ON erosion_works(feature_id, status, due_on);
        """,
    ),
    (
        70,
        """
        CREATE TABLE covercrop_stands (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            species_mix TEXT NOT NULL,
            purpose TEXT NOT NULL CHECK (purpose IN
                ('erosion_control', 'nitrogen', 'weed_suppression',
                 'soil_structure', 'pollinator', 'compaction_relief')),
            area_centi_ha INTEGER NOT NULL CHECK (area_centi_ha > 0),
            sown_on TEXT NOT NULL,
            seed_rate_centi_kg_ha INTEGER NOT NULL
                CHECK (seed_rate_centi_kg_ha BETWEEN 1 AND 50000),
            seed_cost_cents INTEGER
                CHECK (seed_cost_cents IS NULL OR seed_cost_cents >= 0),
            status TEXT NOT NULL DEFAULT 'sown'
                CHECK (status IN ('sown', 'established', 'mown',
                                  'terminated', 'failed')),
            terminated_on TEXT,
            termination_method TEXT NOT NULL DEFAULT '',
            status_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (terminated_on IS NULL OR terminated_on >= sown_on),
            CHECK (status != 'terminated' OR terminated_on IS NOT NULL)
        );
        CREATE INDEX idx_covercrop_stands_block
            ON covercrop_stands(block_id, status);

        CREATE TABLE covercrop_assessments (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            stand_id INTEGER NOT NULL REFERENCES covercrop_stands(id),
            assessed_on TEXT NOT NULL,
            ground_cover_pct INTEGER NOT NULL
                CHECK (ground_cover_pct BETWEEN 0 AND 100),
            biomass_centi_t_ha INTEGER NOT NULL
                CHECK (biomass_centi_t_ha BETWEEN 0 AND 3000),
            legume_pct INTEGER NOT NULL
                CHECK (legume_pct BETWEEN 0 AND 100),
            weed_pct INTEGER NOT NULL DEFAULT 0
                CHECK (weed_pct BETWEEN 0 AND 100),
            height_cm INTEGER
                CHECK (height_cm IS NULL OR height_cm BETWEEN 0 AND 400),
            assessor TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (legume_pct + weed_pct <= 100)
        );
        CREATE INDEX idx_covercrop_assessments_stand
            ON covercrop_assessments(stand_id, assessed_on);

        CREATE TABLE covercrop_operations (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            stand_id INTEGER NOT NULL REFERENCES covercrop_stands(id),
            kind TEXT NOT NULL CHECK (kind IN
                ('mow', 'roll_crimp', 'graze', 'incorporate',
                 'spray_out', 'reseed', 'irrigate', 'other')),
            planned_on TEXT NOT NULL,
            due_on TEXT,
            done_on TEXT,
            budget_cents INTEGER
                CHECK (budget_cents IS NULL OR budget_cents >= 0),
            actual_cost_cents INTEGER
                CHECK (actual_cost_cents IS NULL OR actual_cost_cents >= 0),
            contractor TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'done', 'cancelled')),
            cancel_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (due_on IS NULL OR due_on >= planned_on),
            CHECK (status != 'done' OR done_on IS NOT NULL),
            CHECK (status != 'cancelled' OR cancel_reason != '')
        );
        CREATE INDEX idx_covercrop_operations_stand
            ON covercrop_operations(stand_id, status, due_on);
        """,
    ),
    (
        71,
        """
        CREATE TABLE tissue_samples (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            planting_id INTEGER REFERENCES plantings(id),
            tissue TEXT NOT NULL CHECK (tissue IN
                ('petiole', 'leaf_blade')),
            stage TEXT NOT NULL CHECK (stage IN
                ('flowering', 'veraison', 'pre_harvest',
                 'dormant_cane')),
            sampled_on TEXT NOT NULL,
            vines_sampled INTEGER NOT NULL CHECK (vines_sampled > 0),
            units_taken INTEGER NOT NULL CHECK (units_taken > 0),
            lab TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (status != 'void' OR void_reason != '')
        );
        CREATE INDEX idx_tissue_samples_block
            ON tissue_samples(block_id, tissue, stage, sampled_on);

        CREATE TABLE tissue_results (
            id INTEGER PRIMARY KEY,
            sample_id INTEGER NOT NULL REFERENCES tissue_samples(id),
            nutrient TEXT NOT NULL CHECK (nutrient IN
                ('N', 'P', 'K', 'Ca', 'Mg', 'S', 'Zn', 'Mn', 'Fe',
                 'B', 'Cu', 'Na', 'Cl')),
            value_milli INTEGER NOT NULL CHECK (value_milli >= 0),
            created_at TEXT NOT NULL,
            UNIQUE (sample_id, nutrient)
        );
        CREATE INDEX idx_tissue_results_sample
            ON tissue_results(sample_id, nutrient);
        """,
    ),
    (
        72,
        """
        CREATE TABLE topwork_projects (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            planting_id INTEGER NOT NULL REFERENCES plantings(id),
            to_variety_id INTEGER NOT NULL REFERENCES varieties(id),
            method TEXT NOT NULL CHECK (method IN
                ('chip_bud', 't_bud', 'cleft_graft', 'whip_tongue')),
            vines_target INTEGER NOT NULL CHECK (vines_target > 0),
            vines_grafted INTEGER NOT NULL DEFAULT 0
                CHECK (vines_grafted >= 0),
            grafted_on TEXT,
            mature_yield_centi_kg_vine INTEGER
                CHECK (mature_yield_centi_kg_vine IS NULL
                       OR mature_yield_centi_kg_vine BETWEEN 1 AND 5000),
            budget_cents INTEGER
                CHECK (budget_cents IS NULL OR budget_cents >= 0),
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'grafted', 'retraining',
                                  'producing', 'abandoned')),
            status_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (vines_grafted <= vines_target),
            CHECK (status NOT IN ('grafted', 'retraining', 'producing')
                   OR grafted_on IS NOT NULL)
        );
        CREATE INDEX idx_topwork_projects_planting
            ON topwork_projects(planting_id, status);

        CREATE TABLE topwork_assessments (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            project_id INTEGER NOT NULL
                REFERENCES topwork_projects(id),
            assessed_on TEXT NOT NULL,
            vines_checked INTEGER NOT NULL CHECK (vines_checked > 0),
            takes INTEGER NOT NULL CHECK (takes >= 0),
            weak INTEGER NOT NULL DEFAULT 0 CHECK (weak >= 0),
            dead INTEGER NOT NULL DEFAULT 0 CHECK (dead >= 0),
            assessor TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (takes + weak + dead <= vines_checked)
        );
        CREATE INDEX idx_topwork_assessments_project
            ON topwork_assessments(project_id, assessed_on);

        CREATE TABLE topwork_operations (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            project_id INTEGER NOT NULL
                REFERENCES topwork_projects(id),
            kind TEXT NOT NULL CHECK (kind IN
                ('cutback', 'grafting', 'sucker_removal', 'training',
                 're_graft', 'guard_removal', 'other')),
            planned_on TEXT NOT NULL,
            due_on TEXT,
            done_on TEXT,
            vines_done INTEGER
                CHECK (vines_done IS NULL OR vines_done >= 0),
            budget_cents INTEGER
                CHECK (budget_cents IS NULL OR budget_cents >= 0),
            actual_cost_cents INTEGER
                CHECK (actual_cost_cents IS NULL
                       OR actual_cost_cents >= 0),
            contractor TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'done', 'cancelled')),
            cancel_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (due_on IS NULL OR due_on >= planned_on),
            CHECK (status != 'done' OR done_on IS NOT NULL),
            CHECK (status != 'cancelled' OR cancel_reason != '')
        );
        CREATE INDEX idx_topwork_operations_project
            ON topwork_operations(project_id, status, due_on);
        """,
    ),
    (
        73,
        """
        CREATE TABLE trunk_surveys (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    planting_id INTEGER NOT NULL REFERENCES plantings(id),
                    kind TEXT NOT NULL DEFAULT 'baseline'
                        CHECK (kind IN ('baseline', 'follow_up')),
                    disease TEXT NOT NULL DEFAULT 'unknown'
                        CHECK (disease IN ('esca', 'eutypa', 'botryosphaeria',
                                           'phomopsis', 'black_foot', 'mixed',
                                           'unknown')),
                    surveyed_on TEXT NOT NULL,
                    vines_inspected INTEGER NOT NULL CHECK (vines_inspected > 0),
                    mild INTEGER NOT NULL DEFAULT 0 CHECK (mild >= 0),
                    severe INTEGER NOT NULL DEFAULT 0 CHECK (severe >= 0),
                    dead INTEGER NOT NULL DEFAULT 0 CHECK (dead >= 0),
                    recovered INTEGER NOT NULL DEFAULT 0 CHECK (recovered >= 0),
                    surveyor TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'recorded'
                        CHECK (status IN ('recorded', 'void')),
                    void_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK (mild + severe + dead + recovered <= vines_inspected),
                    CHECK (kind != 'baseline' OR recovered = 0),
                    CHECK (status != 'void' OR void_reason != '')
                );
                CREATE INDEX idx_trunk_surveys_planting
                    ON trunk_surveys(planting_id, status, surveyed_on);

                CREATE TABLE trunk_treatments (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    planting_id INTEGER NOT NULL REFERENCES plantings(id),
                    survey_id INTEGER REFERENCES trunk_surveys(id),
                    kind TEXT NOT NULL
                        CHECK (kind IN ('curettage', 'trunk_renewal',
                                        'sucker_retraining', 'vine_removal',
                                        'wound_protection', 'biocontrol',
                                        'other')),
                    planned_on TEXT NOT NULL,
                    due_on TEXT,
                    done_on TEXT,
                    vines_treated INTEGER
                        CHECK (vines_treated IS NULL OR vines_treated >= 0),
                    budget_cents INTEGER
                        CHECK (budget_cents IS NULL OR budget_cents >= 0),
                    actual_cost_cents INTEGER
                        CHECK (actual_cost_cents IS NULL
                               OR actual_cost_cents >= 0),
                    contractor TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'planned'
                        CHECK (status IN ('planned', 'done', 'cancelled')),
                    cancel_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK (due_on IS NULL OR due_on >= planned_on),
                    CHECK (done_on IS NULL OR done_on >= planned_on),
                    CHECK (status != 'done' OR done_on IS NOT NULL),
                    CHECK (status != 'done' OR vines_treated IS NOT NULL),
                    CHECK (status != 'cancelled' OR cancel_reason != '')
                );
                CREATE INDEX idx_trunk_treatments_planting
                    ON trunk_treatments(planting_id, status, due_on);
        """,
    ),
    (
        74,
        """
        -- Schema migration v74: berry maturity sampling (maturity.py).
        -- Brix x10, pH x100, titratable acidity centi-g/L, berry weight
        -- centi-g, matching the scaled-integer convention elsewhere.

        CREATE TABLE maturity_targets (
            id INTEGER PRIMARY KEY,
            planting_id INTEGER NOT NULL REFERENCES plantings(id),
            season_year INTEGER NOT NULL
                CHECK (season_year BETWEEN 1900 AND 2100),
            target_brix_x10 INTEGER NOT NULL
                CHECK (target_brix_x10 BETWEEN 50 AND 350),
            target_ph_x100 INTEGER
                CHECK (target_ph_x100 IS NULL
                       OR target_ph_x100 BETWEEN 250 AND 450),
            window_start TEXT,
            window_end TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (planting_id, season_year),
            CHECK (window_start IS NULL OR window_end IS NULL
                   OR window_end >= window_start)
        );
        CREATE INDEX idx_maturity_targets_planting
            ON maturity_targets(planting_id, season_year);

        CREATE TABLE maturity_samples (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            planting_id INTEGER NOT NULL REFERENCES plantings(id),
            sampled_on TEXT NOT NULL,
            berries_count INTEGER NOT NULL CHECK (berries_count > 0),
            brix_x10 INTEGER NOT NULL
                CHECK (brix_x10 BETWEEN 50 AND 350),
            ph_x100 INTEGER
                CHECK (ph_x100 IS NULL OR ph_x100 BETWEEN 250 AND 450),
            ta_centi_g_l INTEGER
                CHECK (ta_centi_g_l IS NULL
                       OR ta_centi_g_l BETWEEN 100 AND 2500),
            berry_weight_centi_g INTEGER
                CHECK (berry_weight_centi_g IS NULL
                       OR berry_weight_centi_g BETWEEN 20 AND 600),
            sampler TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (status != 'void' OR void_reason != '')
        );
        CREATE INDEX idx_maturity_samples_planting
            ON maturity_samples(planting_id, sampled_on);
        CREATE INDEX idx_maturity_samples_status
            ON maturity_samples(status, sampled_on);
        """,
    ),
    (
        75,
        """
        CREATE TABLE tartrate_tests (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
                    tested_on TEXT NOT NULL,
                    method TEXT NOT NULL CHECK (method IN
                        ('conductivity', 'cold_test', 'freeze_test')),
                    conductivity_before_us INTEGER
                        CHECK (conductivity_before_us IS NULL
                               OR conductivity_before_us > 0),
                    conductivity_after_us INTEGER
                        CHECK (conductivity_after_us IS NULL
                               OR conductivity_after_us > 0),
                    test_temp_deci_c INTEGER
                        CHECK (test_temp_deci_c IS NULL
                               OR test_temp_deci_c BETWEEN -200 AND 100),
                    duration_hours INTEGER
                        CHECK (duration_hours IS NULL OR duration_hours > 0),
                    crystals_observed INTEGER
                        CHECK (crystals_observed IS NULL
                               OR crystals_observed IN (0, 1)),
                    verdict TEXT NOT NULL CHECK (verdict IN
                        ('stable', 'unstable', 'borderline')),
                    tester TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'recorded'
                        CHECK (status IN ('recorded', 'void')),
                    void_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK (method != 'conductivity'
                           OR (conductivity_before_us IS NOT NULL
                               AND conductivity_after_us IS NOT NULL
                               AND conductivity_after_us
                                   <= conductivity_before_us
                               AND crystals_observed IS NULL)),
                    CHECK (method = 'conductivity'
                           OR (conductivity_before_us IS NULL
                               AND conductivity_after_us IS NULL
                               AND crystals_observed IS NOT NULL
                               AND test_temp_deci_c IS NOT NULL)),
                    CHECK (method != 'cold_test'
                           OR (test_temp_deci_c <= 0
                               AND duration_hours IS NOT NULL
                               AND duration_hours >= 24)),
                    CHECK (method != 'freeze_test' OR test_temp_deci_c <= -40),
                    CHECK (status != 'void' OR void_reason != '')
                );
                CREATE INDEX idx_tartrate_tests_lot
                    ON tartrate_tests(lot_id, status, tested_on);

                CREATE TABLE tartrate_treatments (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
                    test_id INTEGER REFERENCES tartrate_tests(id),
                    kind TEXT NOT NULL CHECK (kind IN
                        ('cold_stabilisation', 'contact_process', 'cmc',
                         'metatartaric', 'mannoprotein', 'electrodialysis',
                         'ion_exchange', 'other')),
                    planned_on TEXT NOT NULL,
                    due_on TEXT,
                    done_on TEXT,
                    temp_deci_c INTEGER
                        CHECK (temp_deci_c IS NULL
                               OR temp_deci_c BETWEEN -200 AND 100),
                    dose_centi_g_l INTEGER
                        CHECK (dose_centi_g_l IS NULL OR dose_centi_g_l >= 0),
                    volume_ml INTEGER
                        CHECK (volume_ml IS NULL OR volume_ml > 0),
                    budget_cents INTEGER
                        CHECK (budget_cents IS NULL OR budget_cents >= 0),
                    actual_cost_cents INTEGER
                        CHECK (actual_cost_cents IS NULL
                               OR actual_cost_cents >= 0),
                    contractor TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'planned'
                        CHECK (status IN ('planned', 'done', 'cancelled')),
                    cancel_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK (due_on IS NULL OR due_on >= planned_on),
                    CHECK (status != 'done' OR done_on IS NOT NULL),
                    CHECK (status != 'cancelled' OR cancel_reason != '')
                );
                CREATE INDEX idx_tartrate_treatments_lot
                    ON tartrate_treatments(lot_id, status, due_on);
                CREATE INDEX idx_tartrate_treatments_test
                    ON tartrate_treatments(test_id);
        """,
    ),
    (
        76,
        """
        -- Schema migration v76: winter pruning programmes and vine balance.
                CREATE TABLE pruning_programmes (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    planting_id INTEGER NOT NULL REFERENCES plantings(id),
                    season_year INTEGER NOT NULL
                        CHECK (season_year BETWEEN 1900 AND 2100),
                    system TEXT NOT NULL CHECK (system IN
                        ('spur', 'cane', 'minimal', 'mechanical', 'mixed')),
                    target_buds_per_vine INTEGER NOT NULL
                        CHECK (target_buds_per_vine BETWEEN 1 AND 200),
                    target_vines INTEGER NOT NULL CHECK (target_vines > 0),
                    budget_cents INTEGER
                        CHECK (budget_cents IS NULL OR budget_cents >= 0),
                    status TEXT NOT NULL DEFAULT 'planned'
                        CHECK (status IN ('planned', 'in_progress',
                                          'complete', 'abandoned')),
                    status_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    UNIQUE (planting_id, season_year),
                    CHECK (status != 'abandoned' OR status_reason != '')
                );
                CREATE INDEX idx_pruning_programmes_planting
                    ON pruning_programmes(planting_id, season_year);
                CREATE INDEX idx_pruning_programmes_status
                    ON pruning_programmes(status, season_year);

                CREATE TABLE pruning_passes (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    programme_id INTEGER NOT NULL
                        REFERENCES pruning_programmes(id),
                    kind TEXT NOT NULL CHECK (kind IN
                        ('pre_prune', 'final_prune', 'cane_selection',
                         'tying_down', 'wound_protection', 'sucker_removal',
                         'other')),
                    pass_on TEXT NOT NULL,
                    vines_done INTEGER NOT NULL DEFAULT 0
                        CHECK (vines_done >= 0),
                    crew_size INTEGER
                        CHECK (crew_size IS NULL OR crew_size > 0),
                    hours_centi INTEGER
                        CHECK (hours_centi IS NULL OR hours_centi > 0),
                    actual_cost_cents INTEGER
                        CHECK (actual_cost_cents IS NULL
                               OR actual_cost_cents >= 0),
                    contractor TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'recorded'
                        CHECK (status IN ('recorded', 'void')),
                    void_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK (kind NOT IN ('pre_prune', 'final_prune')
                           OR vines_done > 0),
                    CHECK (status != 'void' OR void_reason != '')
                );
                CREATE INDEX idx_pruning_passes_programme
                    ON pruning_passes(programme_id, kind, status, pass_on);

                CREATE TABLE pruning_samples (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    programme_id INTEGER NOT NULL
                        REFERENCES pruning_programmes(id),
                    sampled_on TEXT NOT NULL,
                    vines_sampled INTEGER NOT NULL CHECK (vines_sampled > 0),
                    pruning_weight_centi_kg_vine INTEGER NOT NULL
                        CHECK (pruning_weight_centi_kg_vine
                               BETWEEN 10 AND 2000),
                    buds_retained_x10 INTEGER NOT NULL
                        CHECK (buds_retained_x10 BETWEEN 10 AND 2000),
                    cane_count_x10 INTEGER
                        CHECK (cane_count_x10 IS NULL
                               OR cane_count_x10 BETWEEN 1 AND 1000),
                    yield_centi_kg_vine INTEGER
                        CHECK (yield_centi_kg_vine IS NULL
                               OR yield_centi_kg_vine BETWEEN 1 AND 5000),
                    sampler TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'recorded'
                        CHECK (status IN ('recorded', 'void')),
                    void_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK (status != 'void' OR void_reason != '')
                );
                CREATE INDEX idx_pruning_samples_programme
                    ON pruning_samples(programme_id, status, sampled_on);
        """,
    ),
    (
        77,
        """
        -- Schema migration v77: protein stability and bentonite fining.
                CREATE TABLE protein_tests (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
                    tested_on TEXT NOT NULL,
                    method TEXT NOT NULL CHECK (method IN
                        ('heat_test', 'tca_test')),
                    turbidity_before_deci_ntu INTEGER
                        CHECK (turbidity_before_deci_ntu IS NULL
                               OR turbidity_before_deci_ntu
                                   BETWEEN 0 AND 10000),
                    turbidity_after_deci_ntu INTEGER
                        CHECK (turbidity_after_deci_ntu IS NULL
                               OR turbidity_after_deci_ntu
                                   BETWEEN 0 AND 10000),
                    heat_temp_deci_c INTEGER
                        CHECK (heat_temp_deci_c IS NULL
                               OR heat_temp_deci_c BETWEEN 700 AND 1000),
                    duration_hours INTEGER
                        CHECK (duration_hours IS NULL
                               OR duration_hours BETWEEN 1 AND 48),
                    precipitate_observed INTEGER
                        CHECK (precipitate_observed IS NULL
                               OR precipitate_observed IN (0, 1)),
                    verdict TEXT NOT NULL CHECK (verdict IN
                        ('stable', 'borderline', 'unstable')),
                    tester TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'recorded'
                        CHECK (status IN ('recorded', 'void')),
                    void_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK (method != 'heat_test'
                           OR (turbidity_before_deci_ntu IS NOT NULL
                               AND turbidity_after_deci_ntu IS NOT NULL
                               AND turbidity_after_deci_ntu
                                   >= turbidity_before_deci_ntu
                               AND heat_temp_deci_c IS NOT NULL
                               AND duration_hours IS NOT NULL
                               AND precipitate_observed IS NULL)),
                    CHECK (method != 'tca_test'
                           OR (turbidity_before_deci_ntu IS NULL
                               AND turbidity_after_deci_ntu IS NULL
                               AND heat_temp_deci_c IS NULL
                               AND duration_hours IS NULL
                               AND precipitate_observed IS NOT NULL)),
                    CHECK (status != 'void' OR void_reason != '')
                );
                CREATE INDEX idx_protein_tests_lot
                    ON protein_tests(lot_id, status, tested_on);

                CREATE TABLE bentonite_trials (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
                    test_id INTEGER REFERENCES protein_tests(id),
                    trialled_on TEXT NOT NULL,
                    dose_centi_g_l INTEGER NOT NULL
                        CHECK (dose_centi_g_l BETWEEN 1 AND 200),
                    turbidity_delta_deci_ntu INTEGER NOT NULL
                        CHECK (turbidity_delta_deci_ntu
                               BETWEEN 0 AND 10000),
                    verdict TEXT NOT NULL CHECK (verdict IN
                        ('stable', 'borderline', 'unstable')),
                    tester TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'recorded'
                        CHECK (status IN ('recorded', 'void')),
                    void_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK (status != 'void' OR void_reason != '')
                );
                CREATE INDEX idx_bentonite_trials_lot
                    ON bentonite_trials(lot_id, status, dose_centi_g_l);
                CREATE INDEX idx_bentonite_trials_test
                    ON bentonite_trials(test_id);

                CREATE TABLE protein_treatments (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
                    trial_id INTEGER REFERENCES bentonite_trials(id),
                    kind TEXT NOT NULL CHECK (kind IN
                        ('bentonite', 'bentonite_silica', 'casein',
                         'gelatin', 'isinglass', 'pea_protein', 'other')),
                    planned_on TEXT NOT NULL,
                    due_on TEXT,
                    done_on TEXT,
                    dose_centi_g_l INTEGER NOT NULL
                        CHECK (dose_centi_g_l BETWEEN 1 AND 200),
                    budget_cents INTEGER
                        CHECK (budget_cents IS NULL OR budget_cents >= 0),
                    actual_cost_cents INTEGER
                        CHECK (actual_cost_cents IS NULL
                               OR actual_cost_cents >= 0),
                    override_reason TEXT NOT NULL DEFAULT '',
                    contractor TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'planned'
                        CHECK (status IN ('planned', 'done', 'cancelled')),
                    cancel_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK (due_on IS NULL OR due_on >= planned_on),
                    CHECK (status != 'done' OR done_on IS NOT NULL),
                    CHECK (status != 'cancelled' OR cancel_reason != '')
                );
                CREATE INDEX idx_protein_treatments_lot
                    ON protein_treatments(lot_id, status, due_on);
                CREATE INDEX idx_protein_treatments_trial
                    ON protein_treatments(trial_id);
        """,
    ),
    (
        78,
        """
        -- Schema migration v78: dissolved oxygen management.
                CREATE TABLE oxygen_readings (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
                    measured_on TEXT NOT NULL,
                    context TEXT NOT NULL CHECK (context IN
                        ('tank', 'barrel', 'racking', 'transfer',
                         'bottling', 'other')),
                    do_centi_mg_l INTEGER NOT NULL
                        CHECK (do_centi_mg_l BETWEEN 0 AND 2000),
                    temp_deci_c INTEGER
                        CHECK (temp_deci_c IS NULL
                               OR temp_deci_c BETWEEN -50 AND 400),
                    verdict TEXT NOT NULL CHECK (verdict IN
                        ('protected', 'watch', 'elevated', 'excessive')),
                    instrument TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'recorded'
                        CHECK (status IN ('recorded', 'void')),
                    void_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK (status != 'void' OR void_reason != '')
                );
                CREATE INDEX idx_oxygen_readings_lot
                    ON oxygen_readings(lot_id, status, measured_on);

                CREATE TABLE oxygen_events (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
                    occurred_on TEXT NOT NULL,
                    operation TEXT NOT NULL CHECK (operation IN
                        ('racking', 'transfer', 'filtration', 'pumping',
                         'barrel_topping', 'bottling', 'other')),
                    protected INTEGER NOT NULL DEFAULT 0
                        CHECK (protected IN (0, 1)),
                    gas TEXT CHECK (gas IS NULL OR gas IN
                        ('nitrogen', 'argon', 'co2', 'mixed')),
                    before_reading_id INTEGER
                        REFERENCES oxygen_readings(id),
                    after_reading_id INTEGER
                        REFERENCES oxygen_readings(id),
                    status TEXT NOT NULL DEFAULT 'recorded'
                        CHECK (status IN ('recorded', 'void')),
                    void_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK ((protected = 1 AND gas IS NOT NULL)
                           OR (protected = 0 AND gas IS NULL)),
                    CHECK (before_reading_id IS NULL
                           OR after_reading_id IS NULL
                           OR before_reading_id != after_reading_id),
                    CHECK (status != 'void' OR void_reason != '')
                );
                CREATE INDEX idx_oxygen_events_lot
                    ON oxygen_events(lot_id, status, occurred_on);
                CREATE INDEX idx_oxygen_events_before
                    ON oxygen_events(before_reading_id);
                CREATE INDEX idx_oxygen_events_after
                    ON oxygen_events(after_reading_id);

                CREATE TABLE oxygen_treatments (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
                    reading_id INTEGER REFERENCES oxygen_readings(id),
                    result_reading_id INTEGER
                        REFERENCES oxygen_readings(id),
                    kind TEXT NOT NULL CHECK (kind IN
                        ('sparging', 'blanketing', 'headspace_flush',
                         'vacuum_degas', 'membrane_contact')),
                    gas TEXT CHECK (gas IS NULL OR gas IN
                        ('nitrogen', 'argon', 'co2', 'mixed')),
                    planned_on TEXT NOT NULL,
                    due_on TEXT,
                    done_on TEXT,
                    duration_minutes INTEGER NOT NULL
                        CHECK (duration_minutes BETWEEN 1 AND 1440),
                    target_do_centi_mg_l INTEGER
                        CHECK (target_do_centi_mg_l IS NULL
                               OR target_do_centi_mg_l
                                   BETWEEN 0 AND 2000),
                    budget_cents INTEGER
                        CHECK (budget_cents IS NULL OR budget_cents >= 0),
                    actual_cost_cents INTEGER
                        CHECK (actual_cost_cents IS NULL
                               OR actual_cost_cents >= 0),
                    override_reason TEXT NOT NULL DEFAULT '',
                    contractor TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'planned'
                        CHECK (status IN ('planned', 'done', 'cancelled')),
                    cancel_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK ((kind IN ('sparging', 'blanketing',
                                     'headspace_flush')
                            AND gas IS NOT NULL)
                           OR (kind IN ('vacuum_degas',
                                        'membrane_contact')
                               AND gas IS NULL)),
                    CHECK (due_on IS NULL OR due_on >= planned_on),
                    CHECK (status != 'done' OR done_on IS NOT NULL),
                    CHECK (status != 'cancelled' OR cancel_reason != '')
                );
                CREATE INDEX idx_oxygen_treatments_lot
                    ON oxygen_treatments(lot_id, status, due_on);
                CREATE INDEX idx_oxygen_treatments_reading
                    ON oxygen_treatments(reading_id);
                CREATE INDEX idx_oxygen_treatments_result
                    ON oxygen_treatments(result_reading_id);
        """,
    ),
    (
        79,
        """
        -- Schema migration v79: sulfur dioxide management.
                CREATE TABLE sulfur_readings (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
                    measured_on TEXT NOT NULL,
                    context TEXT NOT NULL CHECK (context IN
                        ('tank', 'barrel', 'racking', 'transfer',
                         'bottling', 'other')),
                    method TEXT NOT NULL CHECK (method IN
                        ('aeration_oxidation', 'ripper',
                         'enzymatic', 'titration')),
                    free_deci_mg_l INTEGER NOT NULL
                        CHECK (free_deci_mg_l BETWEEN 0 AND 3000),
                    total_deci_mg_l INTEGER NOT NULL
                        CHECK (total_deci_mg_l BETWEEN 0 AND 5000),
                    ph_centi INTEGER NOT NULL
                        CHECK (ph_centi BETWEEN 250 AND 450),
                    verdict TEXT NOT NULL CHECK (verdict IN
                        ('unprotected', 'marginal', 'protected',
                         'excessive')),
                    instrument TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'recorded'
                        CHECK (status IN ('recorded', 'void')),
                    void_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK (total_deci_mg_l >= free_deci_mg_l),
                    CHECK (status != 'void' OR void_reason != '')
                );
                CREATE INDEX idx_sulfur_readings_lot
                    ON sulfur_readings(lot_id, status, measured_on);

                CREATE TABLE sulfur_additions (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
                    baseline_reading_id INTEGER
                        REFERENCES sulfur_readings(id),
                    result_reading_id INTEGER
                        REFERENCES sulfur_readings(id),
                    form TEXT NOT NULL CHECK (form IN
                        ('potassium_metabisulfite',
                         'sulfur_dioxide_gas', 'liquid_solution',
                         'effervescent_tablet')),
                    planned_on TEXT NOT NULL,
                    due_on TEXT,
                    done_on TEXT,
                    target_increase_deci_mg_l INTEGER NOT NULL
                        CHECK (target_increase_deci_mg_l
                               BETWEEN 1 AND 1000),
                    target_free_deci_mg_l INTEGER
                        CHECK (target_free_deci_mg_l IS NULL
                               OR target_free_deci_mg_l
                                   BETWEEN 0 AND 3000),
                    planned_product_centi INTEGER NOT NULL
                        CHECK (planned_product_centi > 0),
                    planned_so2_milli_g INTEGER NOT NULL
                        CHECK (planned_so2_milli_g > 0),
                    actual_product_centi INTEGER
                        CHECK (actual_product_centi IS NULL
                               OR actual_product_centi > 0),
                    actual_so2_milli_g INTEGER
                        CHECK (actual_so2_milli_g IS NULL
                               OR actual_so2_milli_g > 0),
                    budget_cents INTEGER
                        CHECK (budget_cents IS NULL OR budget_cents >= 0),
                    actual_cost_cents INTEGER
                        CHECK (actual_cost_cents IS NULL
                               OR actual_cost_cents >= 0),
                    override_reason TEXT NOT NULL DEFAULT '',
                    contractor TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'planned'
                        CHECK (status IN ('planned', 'done', 'cancelled')),
                    cancel_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK (baseline_reading_id IS NULL
                           OR result_reading_id IS NULL
                           OR baseline_reading_id != result_reading_id),
                    CHECK (form != 'effervescent_tablet'
                           OR planned_product_centi % 200 = 0),
                    CHECK (form != 'effervescent_tablet'
                           OR actual_product_centi IS NULL
                           OR actual_product_centi % 200 = 0),
                    CHECK (due_on IS NULL OR due_on >= planned_on),
                    CHECK (status != 'done' OR done_on IS NOT NULL),
                    CHECK (status != 'done'
                           OR actual_product_centi IS NOT NULL),
                    CHECK (status != 'done'
                           OR actual_so2_milli_g IS NOT NULL),
                    CHECK (status != 'cancelled' OR cancel_reason != '')
                );
                CREATE INDEX idx_sulfur_additions_lot
                    ON sulfur_additions(lot_id, status, due_on);
                CREATE INDEX idx_sulfur_additions_baseline
                    ON sulfur_additions(baseline_reading_id);
                CREATE INDEX idx_sulfur_additions_result
                    ON sulfur_additions(result_reading_id);
        """,
    ),
    (
        80,
        """
        -- Schema migration v80: wine acid management.
                CREATE TABLE acidity_readings (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
                    measured_on TEXT NOT NULL,
                    context TEXT NOT NULL CHECK (context IN
                        ('must', 'fermenting', 'ageing', 'pre_blend',
                         'pre_bottling', 'other')),
                    method TEXT NOT NULL CHECK (method IN
                        ('titration', 'ftir', 'enzymatic', 'hplc',
                         'cash_still', 'other')),
                    ta_centi_g_l INTEGER NOT NULL
                        CHECK (ta_centi_g_l BETWEEN 1 AND 2000),
                    ph_centi INTEGER NOT NULL
                        CHECK (ph_centi BETWEEN 250 AND 450),
                    malic_centi_g_l INTEGER
                        CHECK (malic_centi_g_l IS NULL
                               OR malic_centi_g_l BETWEEN 0 AND 1500),
                    va_milli_g_l INTEGER
                        CHECK (va_milli_g_l IS NULL
                               OR va_milli_g_l BETWEEN 0 AND 3000),
                    rs_deci_g_l INTEGER
                        CHECK (rs_deci_g_l IS NULL
                               OR rs_deci_g_l BETWEEN 0 AND 4000),
                    assessment TEXT NOT NULL CHECK (assessment IN
                        ('balanced', 'flat', 'sharp', 'conflicting')),
                    instrument TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'recorded'
                        CHECK (status IN ('recorded', 'void')),
                    void_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK (status != 'void' OR void_reason != '')
                );
                CREATE INDEX idx_acidity_readings_lot
                    ON acidity_readings(lot_id, status, measured_on);

                CREATE TABLE acidity_adjustments (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
                    baseline_reading_id INTEGER
                        REFERENCES acidity_readings(id),
                    result_reading_id INTEGER
                        REFERENCES acidity_readings(id),
                    agent TEXT NOT NULL CHECK (agent IN
                        ('tartaric', 'malic', 'citric', 'lactic',
                         'calcium_carbonate', 'potassium_bicarbonate',
                         'potassium_tartrate')),
                    direction TEXT NOT NULL CHECK (direction IN
                        ('acidify', 'deacidify')),
                    planned_on TEXT NOT NULL,
                    due_on TEXT,
                    approved_on TEXT,
                    done_on TEXT,
                    delta_centi_g_l INTEGER NOT NULL
                        CHECK (delta_centi_g_l BETWEEN -250 AND 250
                               AND delta_centi_g_l != 0),
                    target_ta_centi_g_l INTEGER
                        CHECK (target_ta_centi_g_l IS NULL
                               OR target_ta_centi_g_l
                                   BETWEEN 0 AND 2000),
                    planned_product_centi_g INTEGER NOT NULL
                        CHECK (planned_product_centi_g > 0),
                    actual_product_centi_g INTEGER
                        CHECK (actual_product_centi_g IS NULL
                               OR actual_product_centi_g > 0),
                    bench_trial_on TEXT,
                    bench_trial_ta_centi_g_l INTEGER
                        CHECK (bench_trial_ta_centi_g_l IS NULL
                               OR bench_trial_ta_centi_g_l
                                   BETWEEN 0 AND 2000),
                    planned_by TEXT NOT NULL,
                    approved_by TEXT NOT NULL DEFAULT '',
                    approval_note TEXT NOT NULL DEFAULT '',
                    budget_cents INTEGER
                        CHECK (budget_cents IS NULL OR budget_cents >= 0),
                    actual_cost_cents INTEGER
                        CHECK (actual_cost_cents IS NULL
                               OR actual_cost_cents >= 0),
                    override_reason TEXT NOT NULL DEFAULT '',
                    contractor TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'planned'
                        CHECK (status IN ('planned', 'approved',
                                          'done', 'cancelled')),
                    cancel_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK ((direction = 'acidify' AND agent IN
                            ('tartaric', 'malic', 'citric', 'lactic')
                            AND delta_centi_g_l > 0)
                           OR (direction = 'deacidify' AND agent IN
                            ('calcium_carbonate',
                             'potassium_bicarbonate',
                             'potassium_tartrate')
                            AND delta_centi_g_l < 0)),
                    CHECK (baseline_reading_id IS NULL
                           OR result_reading_id IS NULL
                           OR baseline_reading_id != result_reading_id),
                    CHECK ((bench_trial_on IS NULL)
                           = (bench_trial_ta_centi_g_l IS NULL)),
                    CHECK (due_on IS NULL OR due_on >= planned_on),
                    CHECK (approved_on IS NULL
                           OR approved_on >= planned_on),
                    CHECK (status NOT IN ('approved', 'done')
                           OR (approved_on IS NOT NULL
                               AND approved_by != '')),
                    CHECK (status != 'done' OR done_on IS NOT NULL),
                    CHECK (status != 'done'
                           OR actual_product_centi_g IS NOT NULL),
                    CHECK (status != 'cancelled' OR cancel_reason != '')
                );
                CREATE INDEX idx_acidity_adjustments_lot
                    ON acidity_adjustments(lot_id, status, due_on);
                CREATE INDEX idx_acidity_adjustments_baseline
                    ON acidity_adjustments(baseline_reading_id);
                CREATE INDEX idx_acidity_adjustments_result
                    ON acidity_adjustments(result_reading_id);
        """,
    ),
    (
        81,
        """
        -- Schema migration v81: phenolics and colour management.
                CREATE TABLE phenolics_readings (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
                    measured_on TEXT NOT NULL,
                    context TEXT NOT NULL CHECK (context IN
                        ('crush', 'fermenting', 'pressing', 'ageing',
                         'pre_blend', 'pre_bottling', 'other')),
                    method TEXT NOT NULL CHECK (method IN
                        ('spectrophotometry', 'hplc',
                         'folin_ciocalteu', 'mcp_tannin', 'other')),
                    a420_milli INTEGER NOT NULL
                        CHECK (a420_milli BETWEEN 0 AND 3000),
                    a520_milli INTEGER NOT NULL
                        CHECK (a520_milli BETWEEN 0 AND 3000),
                    a620_milli INTEGER NOT NULL
                        CHECK (a620_milli BETWEEN 0 AND 3000),
                    anthocyanins_mg_l INTEGER
                        CHECK (anthocyanins_mg_l IS NULL
                               OR anthocyanins_mg_l
                                   BETWEEN 0 AND 2000),
                    total_phenolics_mg_l INTEGER
                        CHECK (total_phenolics_mg_l IS NULL
                               OR total_phenolics_mg_l
                                   BETWEEN 0 AND 6000),
                    tannin_centi_g_l INTEGER
                        CHECK (tannin_centi_g_l IS NULL
                               OR tannin_centi_g_l
                                   BETWEEN 0 AND 1000),
                    polymeric_pigment_deci_pct INTEGER
                        CHECK (polymeric_pigment_deci_pct IS NULL
                               OR polymeric_pigment_deci_pct
                                   BETWEEN 0 AND 1000),
                    assessment TEXT NOT NULL CHECK (assessment IN
                        ('pale', 'balanced', 'deep')),
                    instrument TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'recorded'
                        CHECK (status IN ('recorded', 'void')),
                    void_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK (a420_milli + a520_milli + a620_milli > 0),
                    CHECK (status != 'void' OR void_reason != '')
                );
                CREATE INDEX idx_phenolics_readings_lot
                    ON phenolics_readings(lot_id, status, measured_on);

                CREATE TABLE phenolics_treatments (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
                    baseline_reading_id INTEGER
                        REFERENCES phenolics_readings(id),
                    result_reading_id INTEGER
                        REFERENCES phenolics_readings(id),
                    agent TEXT NOT NULL CHECK (agent IN
                        ('pvpp', 'gelatin', 'egg_white', 'casein',
                         'activated_carbon', 'isinglass',
                         'oenological_tannin', 'gum_arabic')),
                    purpose TEXT NOT NULL CHECK (purpose IN
                        ('colour_reduction', 'browning_removal',
                         'tannin_softening', 'tannin_addition',
                         'colour_stabilisation', 'mouthfeel',
                         'clarification')),
                    direction TEXT NOT NULL CHECK (direction IN
                        ('reduce', 'add', 'stabilise')),
                    planned_on TEXT NOT NULL,
                    due_on TEXT,
                    approved_on TEXT,
                    done_on TEXT,
                    dose_centi_g_per_hl INTEGER NOT NULL
                        CHECK (dose_centi_g_per_hl BETWEEN 1 AND 30000),
                    planned_product_centi_g INTEGER NOT NULL
                        CHECK (planned_product_centi_g > 0),
                    actual_product_centi_g INTEGER
                        CHECK (actual_product_centi_g IS NULL
                               OR actual_product_centi_g > 0),
                    bench_trial_on TEXT,
                    bench_trial_intensity_milli INTEGER
                        CHECK (bench_trial_intensity_milli IS NULL
                               OR bench_trial_intensity_milli
                                   BETWEEN 0 AND 9000),
                    bench_trial_tannin_centi_g_l INTEGER
                        CHECK (bench_trial_tannin_centi_g_l IS NULL
                               OR bench_trial_tannin_centi_g_l
                                   BETWEEN 0 AND 1000),
                    allergen_declared INTEGER NOT NULL DEFAULT 0
                        CHECK (allergen_declared IN (0, 1)),
                    planned_by TEXT NOT NULL,
                    approved_by TEXT NOT NULL DEFAULT '',
                    approval_note TEXT NOT NULL DEFAULT '',
                    budget_cents INTEGER
                        CHECK (budget_cents IS NULL OR budget_cents >= 0),
                    actual_cost_cents INTEGER
                        CHECK (actual_cost_cents IS NULL
                               OR actual_cost_cents >= 0),
                    override_reason TEXT NOT NULL DEFAULT '',
                    contractor TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'planned'
                        CHECK (status IN ('planned', 'approved',
                                          'done', 'cancelled')),
                    cancel_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK ((direction = 'reduce' AND agent IN
                            ('pvpp', 'gelatin', 'egg_white', 'casein',
                             'activated_carbon', 'isinglass'))
                           OR (direction = 'add'
                               AND agent = 'oenological_tannin')
                           OR (direction = 'stabilise'
                               AND agent = 'gum_arabic')),
                    CHECK (baseline_reading_id IS NULL
                           OR result_reading_id IS NULL
                           OR baseline_reading_id != result_reading_id),
                    CHECK (bench_trial_on IS NOT NULL
                           OR (bench_trial_intensity_milli IS NULL
                               AND bench_trial_tannin_centi_g_l
                                   IS NULL)),
                    CHECK (bench_trial_on IS NULL
                           OR bench_trial_intensity_milli IS NOT NULL
                           OR bench_trial_tannin_centi_g_l
                               IS NOT NULL),
                    CHECK (agent NOT IN ('egg_white', 'casein')
                           OR allergen_declared = 1),
                    CHECK (due_on IS NULL OR due_on >= planned_on),
                    CHECK (approved_on IS NULL
                           OR approved_on >= planned_on),
                    CHECK (status NOT IN ('approved', 'done')
                           OR (approved_on IS NOT NULL
                               AND approved_by != '')),
                    CHECK (status != 'done' OR done_on IS NOT NULL),
                    CHECK (status != 'done'
                           OR actual_product_centi_g IS NOT NULL),
                    CHECK (status != 'cancelled' OR cancel_reason != '')
                );
                CREATE INDEX idx_phenolics_treatments_lot
                    ON phenolics_treatments(lot_id, status, due_on);
                CREATE INDEX idx_phenolics_treatments_baseline
                    ON phenolics_treatments(baseline_reading_id);
                CREATE INDEX idx_phenolics_treatments_result
                    ON phenolics_treatments(result_reading_id);
        """,
    ),
    (
        82,
        """
        -- Schema migration v82: microbial stability management.
                CREATE TABLE microbial_tests (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
                    organism TEXT NOT NULL CHECK (organism IN
                        ('brettanomyces', 'acetobacter',
                         'lactobacillus', 'pediococcus',
                         'saccharomyces', 'zygosaccharomyces',
                         'oenococcus', 'other')),
                    measured_on TEXT NOT NULL,
                    context TEXT NOT NULL CHECK (context IN
                        ('fermenting', 'ageing', 'pre_blend',
                         'pre_bottling', 'bottled_check', 'other')),
                    method TEXT NOT NULL CHECK (method IN
                        ('pcr', 'culture_plate', 'microscopy',
                         'atp_swab', 'other')),
                    cfu_per_ml INTEGER
                        CHECK (cfu_per_ml IS NULL
                               OR cfu_per_ml
                                   BETWEEN 0 AND 1000000000),
                    detected INTEGER NOT NULL
                        CHECK (detected IN (0, 1)),
                    ethylphenol_ug_l INTEGER
                        CHECK (ethylphenol_ug_l IS NULL
                               OR ethylphenol_ug_l
                                   BETWEEN 0 AND 10000),
                    ethylguaiacol_ug_l INTEGER
                        CHECK (ethylguaiacol_ug_l IS NULL
                               OR ethylguaiacol_ug_l
                                   BETWEEN 0 AND 10000),
                    acetic_milli_g_l INTEGER
                        CHECK (acetic_milli_g_l IS NULL
                               OR acetic_milli_g_l
                                   BETWEEN 0 AND 3000),
                    rs_deci_g_l INTEGER
                        CHECK (rs_deci_g_l IS NULL
                               OR rs_deci_g_l BETWEEN 0 AND 4000),
                    verdict TEXT NOT NULL CHECK (verdict IN
                        ('not_detected', 'low', 'established',
                         'spoilage_risk')),
                    lab TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'recorded'
                        CHECK (status IN ('recorded', 'void')),
                    void_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK (cfu_per_ml IS NULL
                           OR (cfu_per_ml = 0) = (detected = 0)),
                    CHECK (method != 'atp_swab'
                           OR cfu_per_ml IS NULL),
                    CHECK (detected = 1
                           OR verdict = 'not_detected'
                           OR organism = 'brettanomyces'),
                    CHECK (status != 'void' OR void_reason != '')
                );
                CREATE INDEX idx_microbial_tests_lot
                    ON microbial_tests(lot_id, organism, status,
                                       measured_on);

                CREATE TABLE microbial_treatments (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
                    baseline_test_id INTEGER
                        REFERENCES microbial_tests(id),
                    result_test_id INTEGER
                        REFERENCES microbial_tests(id),
                    kind TEXT NOT NULL CHECK (kind IN
                        ('sterile_filtration', 'chitosan', 'dmdc',
                         'lysozyme', 'so2_shock', 'heat_flash',
                         'uv_treatment')),
                    organism TEXT NOT NULL CHECK (organism IN
                        ('brettanomyces', 'acetobacter',
                         'lactobacillus', 'pediococcus',
                         'saccharomyces', 'zygosaccharomyces',
                         'oenococcus', 'other')),
                    planned_on TEXT NOT NULL,
                    due_on TEXT,
                    approved_on TEXT,
                    done_on TEXT,
                    pore_centi_um INTEGER
                        CHECK (pore_centi_um IS NULL
                               OR pore_centi_um BETWEEN 10 AND 100),
                    dose_centi_g_hl INTEGER
                        CHECK (dose_centi_g_hl IS NULL
                               OR dose_centi_g_hl BETWEEN 1 AND 10000),
                    dose_mg_l INTEGER
                        CHECK (dose_mg_l IS NULL
                               OR dose_mg_l BETWEEN 1 AND 200),
                    target_free_so2_deci_mg_l INTEGER
                        CHECK (target_free_so2_deci_mg_l IS NULL
                               OR target_free_so2_deci_mg_l
                                   BETWEEN 1 AND 2000),
                    ph_centi INTEGER
                        CHECK (ph_centi IS NULL
                               OR ph_centi BETWEEN 250 AND 450),
                    temp_deci_c INTEGER
                        CHECK (temp_deci_c IS NULL
                               OR temp_deci_c BETWEEN 400 AND 950),
                    duration_seconds INTEGER
                        CHECK (duration_seconds IS NULL
                               OR duration_seconds
                                   BETWEEN 1 AND 3600),
                    uv_dose_deci_mj_cm2 INTEGER
                        CHECK (uv_dose_deci_mj_cm2 IS NULL
                               OR uv_dose_deci_mj_cm2
                                   BETWEEN 1 AND 10000),
                    planned_product_centi_g INTEGER
                        CHECK (planned_product_centi_g IS NULL
                               OR planned_product_centi_g > 0),
                    actual_product_centi_g INTEGER
                        CHECK (actual_product_centi_g IS NULL
                               OR actual_product_centi_g > 0),
                    planned_by TEXT NOT NULL,
                    approved_by TEXT NOT NULL DEFAULT '',
                    approval_note TEXT NOT NULL DEFAULT '',
                    budget_cents INTEGER
                        CHECK (budget_cents IS NULL OR budget_cents >= 0),
                    actual_cost_cents INTEGER
                        CHECK (actual_cost_cents IS NULL
                               OR actual_cost_cents >= 0),
                    override_reason TEXT NOT NULL DEFAULT '',
                    contractor TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'planned'
                        CHECK (status IN ('planned', 'approved',
                                          'done', 'cancelled')),
                    cancel_reason TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK ((kind = 'sterile_filtration'
                            AND pore_centi_um IS NOT NULL
                            AND dose_centi_g_hl IS NULL
                            AND dose_mg_l IS NULL
                            AND target_free_so2_deci_mg_l IS NULL
                            AND ph_centi IS NULL
                            AND temp_deci_c IS NULL
                            AND duration_seconds IS NULL
                            AND uv_dose_deci_mj_cm2 IS NULL)
                           OR (kind IN ('chitosan', 'lysozyme')
                               AND dose_centi_g_hl IS NOT NULL
                               AND pore_centi_um IS NULL
                               AND dose_mg_l IS NULL
                               AND target_free_so2_deci_mg_l IS NULL
                               AND ph_centi IS NULL
                               AND temp_deci_c IS NULL
                               AND duration_seconds IS NULL
                               AND uv_dose_deci_mj_cm2 IS NULL)
                           OR (kind = 'dmdc'
                               AND dose_mg_l IS NOT NULL
                               AND pore_centi_um IS NULL
                               AND dose_centi_g_hl IS NULL
                               AND target_free_so2_deci_mg_l IS NULL
                               AND ph_centi IS NULL
                               AND temp_deci_c IS NULL
                               AND duration_seconds IS NULL
                               AND uv_dose_deci_mj_cm2 IS NULL)
                           OR (kind = 'so2_shock'
                               AND target_free_so2_deci_mg_l
                                   IS NOT NULL
                               AND ph_centi IS NOT NULL
                               AND pore_centi_um IS NULL
                               AND dose_centi_g_hl IS NULL
                               AND dose_mg_l IS NULL
                               AND temp_deci_c IS NULL
                               AND duration_seconds IS NULL
                               AND uv_dose_deci_mj_cm2 IS NULL)
                           OR (kind = 'heat_flash'
                               AND temp_deci_c IS NOT NULL
                               AND duration_seconds IS NOT NULL
                               AND pore_centi_um IS NULL
                               AND dose_centi_g_hl IS NULL
                               AND dose_mg_l IS NULL
                               AND target_free_so2_deci_mg_l IS NULL
                               AND ph_centi IS NULL
                               AND uv_dose_deci_mj_cm2 IS NULL)
                           OR (kind = 'uv_treatment'
                               AND uv_dose_deci_mj_cm2 IS NOT NULL
                               AND pore_centi_um IS NULL
                               AND dose_centi_g_hl IS NULL
                               AND dose_mg_l IS NULL
                               AND target_free_so2_deci_mg_l IS NULL
                               AND ph_centi IS NULL
                               AND temp_deci_c IS NULL
                               AND duration_seconds IS NULL)),
                    CHECK (kind != 'chitosan'
                           OR dose_centi_g_hl <= 2000),
                    CHECK (kind != 'lysozyme'
                           OR organism IN ('lactobacillus',
                                           'pediococcus',
                                           'oenococcus')),
                    CHECK (baseline_test_id IS NULL
                           OR result_test_id IS NULL
                           OR baseline_test_id != result_test_id),
                    CHECK (due_on IS NULL OR due_on >= planned_on),
                    CHECK (approved_on IS NULL
                           OR approved_on >= planned_on),
                    CHECK (status NOT IN ('approved', 'done')
                           OR (approved_on IS NOT NULL
                               AND approved_by != '')),
                    CHECK (status != 'done' OR done_on IS NOT NULL),
                    CHECK (status != 'cancelled' OR cancel_reason != '')
                );
                CREATE INDEX idx_microbial_treatments_lot
                    ON microbial_treatments(lot_id, organism, status,
                                            due_on);
                CREATE INDEX idx_microbial_treatments_baseline
                    ON microbial_treatments(baseline_test_id);
                CREATE INDEX idx_microbial_treatments_result
                    ON microbial_treatments(result_test_id);
        """,
    ),
    (
        83,
        """
        CREATE TABLE frost_assets (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            kind TEXT NOT NULL CHECK (kind IN (
                'wind_machine', 'heater', 'sprinkler', 'candle',
                'fogger', 'helicopter_service')),
            coverage_centi_ha INTEGER NOT NULL
                CHECK (coverage_centi_ha BETWEEN 1 AND 10000),
            fuel_type TEXT NOT NULL DEFAULT ''
                CHECK (fuel_type IN ('', 'diesel', 'propane',
                                     'paraffin', 'petrol',
                                     'electric')),
            application_rate_centi_mm_h INTEGER
                CHECK (application_rate_centi_mm_h IS NULL
                       OR application_rate_centi_mm_h
                           BETWEEN 50 AND 1000),
            rated_lift_deci_c INTEGER NOT NULL
                CHECK (rated_lift_deci_c BETWEEN 1 AND 60),
            install_year INTEGER
                CHECK (install_year IS NULL
                       OR install_year BETWEEN 1950 AND 2100),
            last_serviced_on TEXT,
            service_interval_months INTEGER NOT NULL DEFAULT 12
                CHECK (service_interval_months BETWEEN 1 AND 60),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            retired_on TEXT,
            retire_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK ((kind = 'sprinkler'
                    AND application_rate_centi_mm_h IS NOT NULL
                    AND fuel_type = '')
                   OR (kind = 'helicopter_service'
                       AND application_rate_centi_mm_h IS NULL
                       AND fuel_type = '')
                   OR (kind IN ('wind_machine', 'heater',
                                'candle', 'fogger')
                       AND application_rate_centi_mm_h IS NULL
                       AND fuel_type != '')),
            CHECK (kind != 'candle' OR fuel_type = 'paraffin'),
            CHECK (kind NOT IN ('heater')
                   OR fuel_type IN ('diesel', 'propane')),
            CHECK (kind != 'wind_machine'
                   OR coverage_centi_ha >= 200),
            CHECK (status != 'retired'
                   OR (retired_on IS NOT NULL
                       AND retire_reason != ''))
        );
        CREATE INDEX idx_frost_assets_block
            ON frost_assets(block_id, status, kind);

        CREATE TABLE frost_events (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            event_on TEXT NOT NULL,
            stage TEXT NOT NULL CHECK (stage IN (
                'dormant', 'budburst', 'shoot_growth',
                'flowering', 'fruit_set', 'other')),
            forecast_min_deci_c INTEGER NOT NULL
                CHECK (forecast_min_deci_c BETWEEN -300 AND 200),
            actual_min_deci_c INTEGER
                CHECK (actual_min_deci_c IS NULL
                       OR actual_min_deci_c BETWEEN -300 AND 200),
            dew_point_deci_c INTEGER
                CHECK (dew_point_deci_c IS NULL
                       OR dew_point_deci_c BETWEEN -300 AND 200),
            inversion_deci_c INTEGER
                CHECK (inversion_deci_c IS NULL
                       OR inversion_deci_c BETWEEN 0 AND 150),
            minutes_below_zero INTEGER
                CHECK (minutes_below_zero IS NULL
                       OR minutes_below_zero BETWEEN 0 AND 1440),
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'closed', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (dew_point_deci_c IS NULL
                   OR actual_min_deci_c IS NULL
                   OR dew_point_deci_c <= actual_min_deci_c),
            CHECK (status != 'closed'
                   OR (actual_min_deci_c IS NOT NULL
                       AND minutes_below_zero IS NOT NULL)),
            CHECK (status != 'void' OR void_reason != '')
        );
        CREATE UNIQUE INDEX idx_frost_events_block_night
            ON frost_events(block_id, event_on)
            WHERE status != 'void';
        CREATE INDEX idx_frost_events_date
            ON frost_events(event_on, status);

        CREATE TABLE frost_runs (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            asset_id INTEGER NOT NULL REFERENCES frost_assets(id),
            event_id INTEGER NOT NULL REFERENCES frost_events(id),
            started_minutes INTEGER NOT NULL
                CHECK (started_minutes BETWEEN 720 AND 2159),
            ended_minutes INTEGER NOT NULL
                CHECK (ended_minutes BETWEEN 735 AND 2879),
            fuel_deci_litres INTEGER
                CHECK (fuel_deci_litres IS NULL
                       OR fuel_deci_litres BETWEEN 1 AND 1000000),
            water_deci_kl INTEGER
                CHECK (water_deci_kl IS NULL
                       OR water_deci_kl BETWEEN 1 AND 1000000),
            measured_lift_deci_c INTEGER
                CHECK (measured_lift_deci_c IS NULL
                       OR measured_lift_deci_c BETWEEN -20 AND 80),
            stop_temp_deci_c INTEGER
                CHECK (stop_temp_deci_c IS NULL
                       OR stop_temp_deci_c BETWEEN -300 AND 200),
            cost_cents INTEGER NOT NULL DEFAULT 0
                CHECK (cost_cents >= 0),
            override_reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (ended_minutes - started_minutes
                   BETWEEN 15 AND 960),
            CHECK (status != 'void' OR void_reason != '')
        );
        CREATE INDEX idx_frost_runs_event
            ON frost_runs(event_id, status);
        CREATE INDEX idx_frost_runs_asset
            ON frost_runs(asset_id, status);

        CREATE TABLE frost_damage (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            event_id INTEGER NOT NULL REFERENCES frost_events(id),
            assessed_on TEXT NOT NULL,
            buds_sampled INTEGER NOT NULL
                CHECK (buds_sampled BETWEEN 1 AND 1000000),
            buds_damaged INTEGER NOT NULL
                CHECK (buds_damaged BETWEEN 0 AND 1000000),
            yield_loss_deci_pct INTEGER
                CHECK (yield_loss_deci_pct IS NULL
                       OR yield_loss_deci_pct BETWEEN 0 AND 1000),
            status TEXT NOT NULL DEFAULT 'live'
                CHECK (status IN ('live', 'superseded')),
            superseded_by_id INTEGER REFERENCES frost_damage(id),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (buds_damaged <= buds_sampled),
            CHECK (superseded_by_id IS NULL
                   OR superseded_by_id != id)
        );
        CREATE UNIQUE INDEX idx_frost_damage_live
            ON frost_damage(event_id) WHERE status = 'live';
        CREATE INDEX idx_frost_damage_event
            ON frost_damage(event_id, status);
        """,
    ),
    (
        84,
        """
        CREATE TABLE vigor_scans (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            scanned_on TEXT NOT NULL,
            source TEXT NOT NULL CHECK (source IN (
                'satellite', 'drone', 'proximal_sensor',
                'manual_survey')),
            index_kind TEXT NOT NULL CHECK (index_kind IN (
                'ndvi', 'ndre', 'evi', 'lai')),
            stage TEXT NOT NULL CHECK (stage IN (
                'budburst', 'shoot_growth', 'flowering',
                'fruit_set', 'veraison', 'pre_harvest',
                'post_harvest')),
            mean_index INTEGER NOT NULL,
            min_index INTEGER NOT NULL,
            max_index INTEGER NOT NULL,
            cv_centi_pct INTEGER NOT NULL
                CHECK (cv_centi_pct BETWEEN 0 AND 20000),
            resolution_cm INTEGER NOT NULL
                CHECK (resolution_cm BETWEEN 1 AND 5000),
            cloud_cover_centi_pct INTEGER
                CHECK (cloud_cover_centi_pct IS NULL
                       OR cloud_cover_centi_pct
                           BETWEEN 0 AND 10000),
            override_reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'live'
                CHECK (status IN ('live', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (min_index <= mean_index
                   AND mean_index <= max_index),
            CHECK ((index_kind = 'lai'
                    AND min_index BETWEEN 0 AND 800
                    AND max_index BETWEEN 0 AND 800)
                   OR (index_kind != 'lai'
                       AND min_index BETWEEN -1000 AND 1000
                       AND max_index BETWEEN -1000 AND 1000)),
            CHECK ((source IN ('satellite', 'drone')
                    AND cloud_cover_centi_pct IS NOT NULL)
                   OR (source IN ('proximal_sensor',
                                   'manual_survey')
                       AND cloud_cover_centi_pct IS NULL)),
            CHECK (source != 'satellite'
                   OR cloud_cover_centi_pct <= 3000
                   OR override_reason != ''),
            CHECK (status != 'void' OR void_reason != '')
        );
        CREATE UNIQUE INDEX idx_vigor_scans_block_date_index
            ON vigor_scans(block_id, scanned_on, index_kind)
            WHERE status = 'live';
        CREATE INDEX idx_vigor_scans_block
            ON vigor_scans(block_id, status, scanned_on);

        CREATE TABLE vigor_zones (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            scan_id INTEGER NOT NULL REFERENCES vigor_scans(id),
            zone_class TEXT NOT NULL CHECK (zone_class IN (
                'low', 'medium', 'high')),
            share_centi_pct INTEGER NOT NULL
                CHECK (share_centi_pct BETWEEN 1 AND 10000),
            mean_index INTEGER NOT NULL
                CHECK (mean_index BETWEEN -1000 AND 1000),
            yield_centi_t_ha INTEGER
                CHECK (yield_centi_t_ha IS NULL
                       OR yield_centi_t_ha BETWEEN 0 AND 4000),
            status TEXT NOT NULL DEFAULT 'live'
                CHECK (status IN ('live', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (status != 'void' OR void_reason != '')
        );
        CREATE UNIQUE INDEX idx_vigor_zones_scan_class
            ON vigor_zones(scan_id, zone_class)
            WHERE status = 'live';
        CREATE INDEX idx_vigor_zones_scan
            ON vigor_zones(scan_id, status);

        CREATE TABLE vigor_prescriptions (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            scan_id INTEGER NOT NULL REFERENCES vigor_scans(id),
            input_kind TEXT NOT NULL CHECK (input_kind IN (
                'nitrogen', 'potassium', 'irrigation', 'compost',
                'cover_crop_seed', 'leaf_removal')),
            rate_low INTEGER NOT NULL CHECK (rate_low >= 0),
            rate_medium INTEGER NOT NULL CHECK (rate_medium >= 0),
            rate_high INTEGER NOT NULL CHECK (rate_high >= 0),
            planned_on TEXT NOT NULL,
            planned_by TEXT NOT NULL,
            planned_total_milli INTEGER NOT NULL
                CHECK (planned_total_milli >= 0),
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'approved',
                                  'applied', 'cancelled')),
            approved_by TEXT NOT NULL DEFAULT '',
            approved_on TEXT,
            applied_on TEXT,
            actual_total_milli INTEGER
                CHECK (actual_total_milli IS NULL
                       OR actual_total_milli >= 0),
            cancel_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (NOT (rate_low = rate_medium
                        AND rate_medium = rate_high)),
            CHECK ((input_kind = 'leaf_removal'
                    AND rate_low <= rate_medium
                    AND rate_medium <= rate_high)
                   OR (input_kind != 'leaf_removal'
                       AND rate_low >= rate_medium
                       AND rate_medium >= rate_high)),
            CHECK (rate_low <= CASE input_kind
                       WHEN 'nitrogen' THEN 1500
                       WHEN 'potassium' THEN 2000
                       WHEN 'irrigation' THEN 1000
                       WHEN 'compost' THEN 4000
                       WHEN 'cover_crop_seed' THEN 1500
                       ELSE 800 END),
            CHECK (status NOT IN ('approved', 'applied')
                   OR (approved_on IS NOT NULL
                       AND approved_by != '')),
            CHECK (status != 'applied'
                   OR (applied_on IS NOT NULL
                       AND actual_total_milli IS NOT NULL)),
            CHECK (status != 'cancelled' OR cancel_reason != '')
        );
        CREATE UNIQUE INDEX idx_vigor_prescriptions_live
            ON vigor_prescriptions(scan_id, input_kind)
            WHERE status IN ('planned', 'approved');
        CREATE INDEX idx_vigor_prescriptions_scan
            ON vigor_prescriptions(scan_id, status, planned_on);
        """,
    ),
    (
        85,
        """
        CREATE TABLE canopy_assessments (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            assessed_on TEXT NOT NULL,
            stage TEXT NOT NULL CHECK (stage IN (
                'budburst', 'shoot_growth', 'flowering',
                'fruit_set', 'veraison', 'pre_harvest',
                'post_harvest')),
            method TEXT NOT NULL CHECK (method IN (
                'point_quadrat', 'ceptometer', 'visual',
                'destructive')),
            vines_sampled INTEGER NOT NULL
                CHECK (vines_sampled BETWEEN 1 AND 100000),
            shoots_per_vine_deci INTEGER NOT NULL
                CHECK (shoots_per_vine_deci BETWEEN 1 AND 800),
            leaf_layers_centi INTEGER NOT NULL
                CHECK (leaf_layers_centi BETWEEN 0 AND 400),
            interior_leaves_deci_pct INTEGER NOT NULL
                CHECK (interior_leaves_deci_pct BETWEEN 0 AND 1000),
            interior_clusters_deci_pct INTEGER NOT NULL
                CHECK (interior_clusters_deci_pct
                       BETWEEN 0 AND 1000),
            fruit_exposure_deci_pct INTEGER NOT NULL
                CHECK (fruit_exposure_deci_pct BETWEEN 0 AND 1000),
            gaps_deci_pct INTEGER NOT NULL
                CHECK (gaps_deci_pct BETWEEN 0 AND 1000),
            canopy_height_cm INTEGER NOT NULL
                CHECK (canopy_height_cm BETWEEN 10 AND 400),
            canopy_width_cm INTEGER NOT NULL
                CHECK (canopy_width_cm BETWEEN 10 AND 400),
            clusters_per_shoot_deci INTEGER
                CHECK (clusters_per_shoot_deci IS NULL
                       OR clusters_per_shoot_deci BETWEEN 0 AND 80),
            status TEXT NOT NULL DEFAULT 'live'
                CHECK (status IN ('live', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (fruit_exposure_deci_pct
                   + interior_clusters_deci_pct <= 1000),
            CHECK (status != 'void' OR void_reason != ''),
            CHECK ((method = 'point_quadrat' AND vines_sampled >= 10)
                   OR (method = 'ceptometer' AND vines_sampled >= 5)
                   OR (method = 'visual' AND vines_sampled >= 20)
                   OR (method = 'destructive'
                       AND vines_sampled >= 3))
        );
        CREATE UNIQUE INDEX idx_canopy_assessments_block_date
            ON canopy_assessments(block_id, assessed_on)
            WHERE status = 'live';
        CREATE INDEX idx_canopy_assessments_block
            ON canopy_assessments(block_id, status, assessed_on);

        CREATE TABLE canopy_passes (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            kind TEXT NOT NULL CHECK (kind IN (
                'shoot_thinning', 'leaf_removal', 'hedging',
                'crop_thinning', 'shoot_positioning')),
            planned_on TEXT NOT NULL,
            planned_stage TEXT NOT NULL CHECK (planned_stage IN (
                'dormant', 'budburst', 'shoot_growth', 'flowering',
                'fruit_set', 'veraison', 'pre_harvest',
                'post_harvest')),
            method TEXT NOT NULL
                CHECK (method IN ('hand', 'machine')),
            side TEXT NOT NULL DEFAULT ''
                CHECK (side IN ('', 'east', 'west', 'both')),
            target_value INTEGER NOT NULL CHECK (target_value >= 0),
            area_centi_ha INTEGER NOT NULL
                CHECK (area_centi_ha BETWEEN 1 AND 100000),
            crew_size INTEGER NOT NULL
                CHECK (crew_size BETWEEN 1 AND 200),
            est_hours_deci INTEGER NOT NULL
                CHECK (est_hours_deci BETWEEN 1 AND 100000),
            labour_rate_cents INTEGER NOT NULL
                CHECK (labour_rate_cents > 0),
            est_cost_cents INTEGER NOT NULL
                CHECK (est_cost_cents >= 0),
            basis_assessment_id INTEGER
                REFERENCES canopy_assessments(id),
            planned_by TEXT NOT NULL,
            override_reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'approved',
                                  'in_progress', 'completed',
                                  'cancelled')),
            approved_by TEXT NOT NULL DEFAULT '',
            approved_on TEXT,
            started_on TEXT,
            actual_stage TEXT CHECK (actual_stage IS NULL
                OR actual_stage IN (
                    'dormant', 'budburst', 'shoot_growth',
                    'flowering', 'fruit_set', 'veraison',
                    'pre_harvest', 'post_harvest')),
            completed_on TEXT,
            actual_hours_deci INTEGER
                CHECK (actual_hours_deci IS NULL
                       OR actual_hours_deci BETWEEN 1 AND 100000),
            actual_cost_cents INTEGER
                CHECK (actual_cost_cents IS NULL
                       OR actual_cost_cents >= 0),
            post_assessment_id INTEGER
                REFERENCES canopy_assessments(id),
            cancel_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK ((kind = 'leaf_removal' AND side != '')
                   OR (kind != 'leaf_removal' AND side = '')),
            CHECK (kind NOT IN ('shoot_thinning', 'crop_thinning')
                   OR method = 'hand'),
            CHECK ((kind = 'shoot_thinning'
                    AND planned_stage IN ('shoot_growth',
                                          'flowering')
                    AND target_value BETWEEN 10 AND 600)
                   OR (kind = 'leaf_removal'
                       AND planned_stage IN ('fruit_set',
                                             'veraison')
                       AND target_value BETWEEN 100 AND 1000)
                   OR (kind = 'hedging'
                       AND planned_stage IN ('fruit_set',
                                             'veraison',
                                             'pre_harvest')
                       AND target_value BETWEEN 50 AND 300)
                   OR (kind = 'crop_thinning'
                       AND planned_stage IN ('fruit_set',
                                             'veraison')
                       AND target_value BETWEEN 5 AND 60)
                   OR (kind = 'shoot_positioning'
                       AND planned_stage IN ('shoot_growth',
                                             'flowering',
                                             'fruit_set')
                       AND target_value BETWEEN 0 AND 500)),
            CHECK (status = 'planned' OR status = 'cancelled'
                   OR (approved_by != '' AND approved_on IS NOT NULL)),
            CHECK (status NOT IN ('in_progress', 'completed')
                   OR (started_on IS NOT NULL
                       AND actual_stage IS NOT NULL)),
            CHECK (status != 'completed'
                   OR (completed_on IS NOT NULL
                       AND actual_hours_deci IS NOT NULL
                       AND actual_cost_cents IS NOT NULL)),
            CHECK (status != 'cancelled' OR cancel_reason != '')
        );
        CREATE UNIQUE INDEX idx_canopy_passes_live
            ON canopy_passes(block_id, kind)
            WHERE status IN ('planned', 'approved', 'in_progress');
        CREATE INDEX idx_canopy_passes_block
            ON canopy_passes(block_id, status, planned_on);
        """,
    ),
    (
        86,
        """
        CREATE TABLE yeast_strains (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            species TEXT NOT NULL CHECK (species IN (
                'saccharomyces_cerevisiae',
                'saccharomyces_bayanus',
                'torulaspora_delbrueckii',
                'metschnikowia_pulcherrima',
                'lachancea_thermotolerans',
                'schizosaccharomyces_pombe')),
            form TEXT NOT NULL CHECK (form IN (
                'active_dry', 'liquid', 'frozen', 'fresh')),
            temp_min_deci_c INTEGER NOT NULL
                CHECK (temp_min_deci_c BETWEEN -100 AND 500),
            temp_max_deci_c INTEGER NOT NULL
                CHECK (temp_max_deci_c BETWEEN -100 AND 500),
            alcohol_tolerance_deci_pct INTEGER NOT NULL
                CHECK (alcohol_tolerance_deci_pct
                       BETWEEN 10 AND 200),
            nitrogen_demand TEXT NOT NULL CHECK (nitrogen_demand IN (
                'low', 'medium', 'high')),
            so2_tolerance_mg_l INTEGER NOT NULL
                CHECK (so2_tolerance_mg_l BETWEEN 0 AND 500),
            killer_factor TEXT NOT NULL CHECK (killer_factor IN (
                'killer', 'neutral', 'sensitive')),
            dose_min_deci_g_hl INTEGER NOT NULL
                CHECK (dose_min_deci_g_hl BETWEEN 10 AND 1000),
            dose_max_deci_g_hl INTEGER NOT NULL
                CHECK (dose_max_deci_g_hl BETWEEN 10 AND 1000),
            flocculation TEXT NOT NULL CHECK (flocculation IN (
                'low', 'medium', 'high')),
            supplier TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            retire_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (temp_min_deci_c < temp_max_deci_c),
            CHECK (dose_min_deci_g_hl <= dose_max_deci_g_hl),
            CHECK ((species IN ('saccharomyces_cerevisiae',
                                'saccharomyces_bayanus')
                    AND alcohol_tolerance_deci_pct <= 180)
                   OR (species = 'schizosaccharomyces_pombe'
                       AND alcohol_tolerance_deci_pct <= 120)
                   OR (species NOT IN ('saccharomyces_cerevisiae',
                                       'saccharomyces_bayanus',
                                       'schizosaccharomyces_pombe')
                       AND alcohol_tolerance_deci_pct <= 100)),
            CHECK (status != 'retired' OR retire_reason != '')
        );
        CREATE INDEX idx_yeast_strains_species
            ON yeast_strains(species, status);

        CREATE TABLE yeast_inoculations (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            strain_id INTEGER REFERENCES yeast_strains(id),
            kind TEXT NOT NULL CHECK (kind IN (
                'cultured', 'wild', 'pied_de_cuve')),
            role TEXT NOT NULL CHECK (role IN (
                'primary', 'sequential', 'restart')),
            planned_on TEXT NOT NULL,
            dose_deci_g_hl INTEGER
                CHECK (dose_deci_g_hl IS NULL
                       OR dose_deci_g_hl BETWEEN 1 AND 2000),
            must_temp_deci_c INTEGER
                CHECK (must_temp_deci_c IS NULL
                       OR must_temp_deci_c BETWEEN -100 AND 500),
            must_brix_deci INTEGER
                CHECK (must_brix_deci IS NULL
                       OR must_brix_deci BETWEEN 0 AND 400),
            must_so2_mg_l INTEGER
                CHECK (must_so2_mg_l IS NULL
                       OR must_so2_mg_l BETWEEN 0 AND 500),
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'rehydrated',
                                  'inoculated', 'established',
                                  'failed', 'cancelled')),
            rehydration_water_deci_c INTEGER
                CHECK (rehydration_water_deci_c IS NULL
                       OR rehydration_water_deci_c
                           BETWEEN 350 AND 420),
            rehydration_minutes INTEGER
                CHECK (rehydration_minutes IS NULL
                       OR rehydration_minutes BETWEEN 10 AND 30),
            protectant TEXT NOT NULL DEFAULT ''
                CHECK (protectant IN ('', 'none', 'goferm',
                                      'nutrient')),
            acclimatisation_steps INTEGER
                CHECK (acclimatisation_steps IS NULL
                       OR acclimatisation_steps BETWEEN 0 AND 10),
            rehydrated_on TEXT,
            inoculated_on TEXT,
            viability_deci_pct INTEGER
                CHECK (viability_deci_pct IS NULL
                       OR viability_deci_pct BETWEEN 0 AND 1000),
            established_on TEXT,
            established_brix_deci INTEGER
                CHECK (established_brix_deci IS NULL
                       OR established_brix_deci BETWEEN -20 AND 400),
            fail_reason TEXT NOT NULL DEFAULT '',
            override_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK ((kind = 'wild' AND strain_id IS NULL
                    AND dose_deci_g_hl IS NULL AND role = 'primary')
                   OR (kind != 'wild' AND strain_id IS NOT NULL
                       AND dose_deci_g_hl IS NOT NULL)),
            CHECK (status NOT IN ('inoculated', 'established')
                   OR inoculated_on IS NOT NULL),
            CHECK (status != 'established'
                   OR established_on IS NOT NULL),
            CHECK (status NOT IN ('failed', 'cancelled')
                   OR fail_reason != '')
        );
        CREATE UNIQUE INDEX idx_yeast_inoculations_live_role
            ON yeast_inoculations(lot_id, role)
            WHERE status IN ('planned', 'rehydrated',
                             'inoculated', 'established');
        CREATE INDEX idx_yeast_inoculations_lot
            ON yeast_inoculations(lot_id, status, planned_on);

        CREATE TABLE yeast_yan_assessments (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            assessed_on TEXT NOT NULL,
            yan_mg_l INTEGER NOT NULL
                CHECK (yan_mg_l BETWEEN 0 AND 1000),
            brix_deci INTEGER NOT NULL
                CHECK (brix_deci BETWEEN 50 AND 400),
            demand_class TEXT NOT NULL CHECK (demand_class IN (
                'low', 'medium', 'high')),
            status TEXT NOT NULL DEFAULT 'live'
                CHECK (status IN ('live', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (status != 'void' OR void_reason != '')
        );
        CREATE UNIQUE INDEX idx_yeast_yan_lot_date
            ON yeast_yan_assessments(lot_id, assessed_on)
            WHERE status = 'live';
        CREATE INDEX idx_yeast_yan_lot
            ON yeast_yan_assessments(lot_id, status, assessed_on);

        CREATE TABLE yeast_nutrient_additions (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            product TEXT NOT NULL CHECK (product IN (
                'dap', 'ammonium_sulfate', 'fermaid_k',
                'fermaid_o', 'complex_nutrient', 'yeast_hulls')),
            dose_deci_g_hl INTEGER NOT NULL
                CHECK (dose_deci_g_hl BETWEEN 1 AND 2000),
            yan_contribution_deci_mg_l INTEGER NOT NULL
                CHECK (yan_contribution_deci_mg_l >= 0),
            timing TEXT NOT NULL CHECK (timing IN (
                'at_inoculation', 'one_third_depletion',
                'half_depletion', 'late')),
            brix_at_addition_deci INTEGER
                CHECK (brix_at_addition_deci IS NULL
                       OR brix_at_addition_deci BETWEEN -20 AND 400),
            added_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            override_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (status != 'void' OR void_reason != ''),
            CHECK (timing != 'late'
                   OR product NOT IN ('dap', 'ammonium_sulfate')
                   OR override_reason != '')
        );
        CREATE INDEX idx_yeast_nutrients_lot
            ON yeast_nutrient_additions(lot_id, status, added_on);

        CREATE TABLE yeast_interventions (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            cause TEXT NOT NULL CHECK (cause IN (
                'nitrogen_deficiency', 'temperature',
                'alcohol_toxicity', 'volatile_acidity',
                'so2_inhibition', 'fructose', 'unknown')),
            diagnosed_on TEXT NOT NULL,
            residual_sugar_deci_g_l INTEGER NOT NULL
                CHECK (residual_sugar_deci_g_l BETWEEN 50 AND 4000),
            current_alcohol_deci_pct INTEGER NOT NULL
                CHECK (current_alcohol_deci_pct BETWEEN 0 AND 200),
            current_brix_deci INTEGER
                CHECK (current_brix_deci IS NULL
                       OR current_brix_deci BETWEEN -20 AND 400),
            va_centi_g_l INTEGER
                CHECK (va_centi_g_l IS NULL
                       OR va_centi_g_l BETWEEN 0 AND 500),
            status TEXT NOT NULL DEFAULT 'diagnosed'
                CHECK (status IN ('diagnosed', 'treating',
                                  'restarted', 'resolved',
                                  'abandoned')),
            treatment_plan TEXT NOT NULL DEFAULT '',
            detox_hulls_deci_g_hl INTEGER
                CHECK (detox_hulls_deci_g_hl IS NULL
                       OR detox_hulls_deci_g_hl BETWEEN 1 AND 1000),
            treating_on TEXT,
            restart_strain_id INTEGER REFERENCES yeast_strains(id),
            pied_de_cuve_deci_pct INTEGER
                CHECK (pied_de_cuve_deci_pct IS NULL
                       OR pied_de_cuve_deci_pct BETWEEN 1 AND 1000),
            restarted_on TEXT,
            final_residual_deci_g_l INTEGER
                CHECK (final_residual_deci_g_l IS NULL
                       OR final_residual_deci_g_l BETWEEN 0 AND 4000),
            resolved_on TEXT,
            abandon_reason TEXT NOT NULL DEFAULT '',
            override_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (status = 'diagnosed' OR status = 'abandoned'
                   OR treatment_plan != ''),
            CHECK (status NOT IN ('restarted', 'resolved')
                   OR (restart_strain_id IS NOT NULL
                       AND pied_de_cuve_deci_pct IS NOT NULL
                       AND restarted_on IS NOT NULL)),
            CHECK (status != 'resolved'
                   OR (final_residual_deci_g_l IS NOT NULL
                       AND resolved_on IS NOT NULL)),
            CHECK (status != 'abandoned' OR abandon_reason != '')
        );
        CREATE UNIQUE INDEX idx_yeast_interventions_live
            ON yeast_interventions(lot_id)
            WHERE status IN ('diagnosed', 'treating', 'restarted');
        CREATE INDEX idx_yeast_interventions_lot
            ON yeast_interventions(lot_id, status, diagnosed_on);
        """,
    ),
    (
        87,
        """
        CREATE TABLE lees_programmes (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            vessel_id INTEGER REFERENCES vessels(id),
            lees_kind TEXT NOT NULL CHECK (lees_kind IN ('fine', 'gross')),
            style TEXT NOT NULL CHECK (style IN (
                'sur_lie_white', 'barrel_fermented', 'sparkling_base',
                'rose_on_lees', 'red_on_lees')),
            stir_interval_days INTEGER NOT NULL
                CHECK (stir_interval_days BETWEEN 1 AND 90),
            min_months INTEGER NOT NULL CHECK (min_months BETWEEN 0 AND 60),
            target_months INTEGER NOT NULL
                CHECK (target_months BETWEEN 1 AND 60),
            planned_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'active', 'paused',
                                  'completed', 'abandoned')),
            started_on TEXT,
            initial_volume_ml INTEGER
                CHECK (initial_volume_ml IS NULL OR initial_volume_ml > 0),
            lees_volume_ml INTEGER
                CHECK (lees_volume_ml IS NULL OR lees_volume_ml >= 0),
            lees_depth_mm INTEGER
                CHECK (lees_depth_mm IS NULL
                       OR lees_depth_mm BETWEEN 0 AND 2000),
            start_free_so2_mg_l INTEGER
                CHECK (start_free_so2_mg_l IS NULL
                       OR start_free_so2_mg_l BETWEEN 0 AND 500),
            pause_reason TEXT NOT NULL DEFAULT '',
            completed_on TEXT,
            recovered_ml INTEGER
                CHECK (recovered_ml IS NULL OR recovered_ml > 0),
            lees_loss_ml INTEGER
                CHECK (lees_loss_ml IS NULL OR lees_loss_ml >= 0),
            abandoned_on TEXT,
            abandon_reason TEXT NOT NULL DEFAULT '',
            override_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (target_months >= min_months),
            CHECK (lees_kind != 'gross' OR target_months <= 3
                   OR override_reason != ''),
            CHECK (status = 'planned' OR started_on IS NOT NULL
                   OR status = 'abandoned'),
            CHECK (status != 'completed'
                   OR (completed_on IS NOT NULL
                       AND recovered_ml IS NOT NULL
                       AND lees_loss_ml IS NOT NULL)),
            CHECK (status != 'abandoned' OR abandon_reason != ''),
            CHECK (status != 'paused' OR pause_reason != '')
        );
        CREATE UNIQUE INDEX idx_lees_programmes_live_lot
            ON lees_programmes(lot_id)
            WHERE status IN ('planned', 'active', 'paused');
        CREATE INDEX idx_lees_programmes_lot
            ON lees_programmes(lot_id, status, planned_on);

        CREATE TABLE lees_stirrings (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            programme_id INTEGER NOT NULL
                REFERENCES lees_programmes(id),
            stirred_on TEXT NOT NULL,
            method TEXT NOT NULL CHECK (method IN (
                'batonnage_rod', 'barrel_roll', 'chain', 'pump_over',
                'inert_gas')),
            minutes INTEGER NOT NULL CHECK (minutes BETWEEN 1 AND 480),
            turbidity_deci_ntu INTEGER
                CHECK (turbidity_deci_ntu IS NULL
                       OR turbidity_deci_ntu BETWEEN 0 AND 100000),
            temp_deci_c INTEGER
                CHECK (temp_deci_c IS NULL
                       OR temp_deci_c BETWEEN -100 AND 500),
            free_so2_mg_l INTEGER
                CHECK (free_so2_mg_l IS NULL
                       OR free_so2_mg_l BETWEEN 0 AND 500),
            aroma TEXT NOT NULL CHECK (aroma IN (
                'clean', 'fruity', 'yeasty', 'reductive', 'faulty')),
            aroma_note TEXT NOT NULL DEFAULT '',
            gap_days INTEGER NOT NULL CHECK (gap_days >= 0),
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (aroma NOT IN ('reductive', 'faulty')
                   OR aroma_note != ''),
            CHECK (status != 'void' OR void_reason != '')
        );
        CREATE INDEX idx_lees_stirrings_programme
            ON lees_stirrings(programme_id, status, stirred_on);

        CREATE TABLE lees_assessments (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            programme_id INTEGER NOT NULL
                REFERENCES lees_programmes(id),
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            assessed_on TEXT NOT NULL,
            turbidity_deci_ntu INTEGER
                CHECK (turbidity_deci_ntu IS NULL
                       OR turbidity_deci_ntu BETWEEN 0 AND 100000),
            free_so2_mg_l INTEGER NOT NULL
                CHECK (free_so2_mg_l BETWEEN 0 AND 500),
            temp_deci_c INTEGER
                CHECK (temp_deci_c IS NULL
                       OR temp_deci_c BETWEEN -100 AND 500),
            dissolved_o2_deci_mg_l INTEGER
                CHECK (dissolved_o2_deci_mg_l IS NULL
                       OR dissolved_o2_deci_mg_l BETWEEN 0 AND 200),
            reductive_score INTEGER NOT NULL
                CHECK (reductive_score BETWEEN 0 AND 5),
            status TEXT NOT NULL DEFAULT 'live'
                CHECK (status IN ('live', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (status != 'void' OR void_reason != '')
        );
        CREATE UNIQUE INDEX idx_lees_assessments_date
            ON lees_assessments(programme_id, assessed_on)
            WHERE status = 'live';
        CREATE INDEX idx_lees_assessments_programme
            ON lees_assessments(programme_id, status, assessed_on);

        CREATE TABLE lees_rackings (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            programme_id INTEGER NOT NULL
                REFERENCES lees_programmes(id),
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            racked_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('partial', 'final')),
            volume_before_ml INTEGER NOT NULL
                CHECK (volume_before_ml > 0),
            recovered_ml INTEGER NOT NULL CHECK (recovered_ml > 0),
            lees_loss_ml INTEGER NOT NULL CHECK (lees_loss_ml >= 0),
            destination_vessel_id INTEGER REFERENCES vessels(id),
            so2_added_mg_l INTEGER
                CHECK (so2_added_mg_l IS NULL
                       OR so2_added_mg_l BETWEEN 0 AND 500),
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            override_reason TEXT NOT NULL DEFAULT '',
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (recovered_ml + lees_loss_ml <= volume_before_ml),
            CHECK (status != 'void' OR void_reason != '')
        );
        CREATE INDEX idx_lees_rackings_programme
            ON lees_rackings(programme_id, status, racked_on);
        """,
    ),
    (
        88,
        """
        CREATE TABLE energy_assets (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN (
                'solar', 'battery', 'generator', 'grid', 'wind',
                'hydro')),
            capacity_deci_kw INTEGER NOT NULL
                CHECK (capacity_deci_kw > 0),
            capacity_deci_kwh INTEGER
                CHECK (capacity_deci_kwh IS NULL
                       OR capacity_deci_kwh > 0),
            max_charge_deci_kw INTEGER
                CHECK (max_charge_deci_kw IS NULL
                       OR max_charge_deci_kw > 0),
            max_discharge_deci_kw INTEGER
                CHECK (max_discharge_deci_kw IS NULL
                       OR max_discharge_deci_kw > 0),
            fuel TEXT NOT NULL DEFAULT ''
                CHECK (fuel IN ('', 'diesel', 'petrol', 'gas',
                                'biodiesel')),
            installed_on TEXT,
            location TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'maintenance', 'retired')),
            retire_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK ((kind = 'battery'
                    AND capacity_deci_kwh IS NOT NULL
                    AND max_charge_deci_kw IS NOT NULL
                    AND max_discharge_deci_kw IS NOT NULL
                    AND fuel = '')
                   OR (kind = 'generator'
                       AND capacity_deci_kwh IS NULL AND fuel != '')
                   OR (kind NOT IN ('battery', 'generator')
                       AND capacity_deci_kwh IS NULL AND fuel = '')),
            CHECK (status != 'retired' OR retire_reason != '')
        );
        CREATE INDEX idx_energy_assets_kind
            ON energy_assets(kind, status);

        CREATE TABLE energy_tariffs (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            effective_from TEXT NOT NULL,
            base_rate_deci_cents INTEGER NOT NULL
                CHECK (base_rate_deci_cents BETWEEN 0 AND 100000),
            tier_threshold_deci_kwh INTEGER
                CHECK (tier_threshold_deci_kwh IS NULL
                       OR tier_threshold_deci_kwh > 0),
            tier_rate_deci_cents INTEGER
                CHECK (tier_rate_deci_cents IS NULL
                       OR tier_rate_deci_cents BETWEEN 0 AND 100000),
            export_rate_deci_cents INTEGER NOT NULL
                CHECK (export_rate_deci_cents BETWEEN 0 AND 100000),
            demand_rate_cents_per_kw INTEGER NOT NULL
                CHECK (demand_rate_cents_per_kw BETWEEN 0 AND 1000000),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK ((tier_threshold_deci_kwh IS NULL)
                   = (tier_rate_deci_cents IS NULL))
        );

        CREATE TABLE energy_readings (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            tariff_id INTEGER NOT NULL REFERENCES energy_tariffs(id),
            period_start TEXT NOT NULL,
            period_end TEXT NOT NULL,
            generated_deci_kwh INTEGER NOT NULL
                CHECK (generated_deci_kwh >= 0),
            consumed_deci_kwh INTEGER NOT NULL
                CHECK (consumed_deci_kwh >= 0),
            exported_deci_kwh INTEGER NOT NULL
                CHECK (exported_deci_kwh >= 0),
            imported_deci_kwh INTEGER NOT NULL
                CHECK (imported_deci_kwh >= 0),
            battery_charged_deci_kwh INTEGER NOT NULL DEFAULT 0
                CHECK (battery_charged_deci_kwh >= 0),
            battery_discharged_deci_kwh INTEGER NOT NULL DEFAULT 0
                CHECK (battery_discharged_deci_kwh >= 0),
            peak_deci_kw INTEGER NOT NULL DEFAULT 0
                CHECK (peak_deci_kw >= 0),
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            override_reason TEXT NOT NULL DEFAULT '',
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (period_end >= period_start),
            CHECK (exported_deci_kwh
                   <= generated_deci_kwh
                      + battery_discharged_deci_kwh),
            CHECK (status != 'void' OR void_reason != '')
        );
        CREATE INDEX idx_energy_readings_period
            ON energy_readings(status, period_start, period_end);

        CREATE TABLE energy_loads (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            reading_id INTEGER NOT NULL
                REFERENCES energy_readings(id),
            category TEXT NOT NULL CHECK (category IN (
                'refrigeration', 'fermentation_cooling',
                'cellar_hvac', 'pumps', 'lighting', 'office',
                'vineyard', 'other')),
            kwh_deci INTEGER NOT NULL CHECK (kwh_deci > 0),
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (status != 'void' OR void_reason != '')
        );
        CREATE UNIQUE INDEX idx_energy_loads_category
            ON energy_loads(reading_id, category)
            WHERE status = 'recorded';
        CREATE INDEX idx_energy_loads_reading
            ON energy_loads(reading_id, status);

        CREATE TABLE energy_battery_cycles (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            asset_id INTEGER NOT NULL REFERENCES energy_assets(id),
            cycled_on TEXT NOT NULL,
            charged_deci_kwh INTEGER NOT NULL
                CHECK (charged_deci_kwh > 0),
            discharged_deci_kwh INTEGER NOT NULL
                CHECK (discharged_deci_kwh >= 0),
            soc_start_deci_pct INTEGER NOT NULL
                CHECK (soc_start_deci_pct BETWEEN 0 AND 1000),
            soc_end_deci_pct INTEGER NOT NULL
                CHECK (soc_end_deci_pct BETWEEN 0 AND 1000),
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            override_reason TEXT NOT NULL DEFAULT '',
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (discharged_deci_kwh <= charged_deci_kwh),
            CHECK (status != 'void' OR void_reason != '')
        );
        CREATE UNIQUE INDEX idx_energy_cycles_day
            ON energy_battery_cycles(asset_id, cycled_on)
            WHERE status = 'recorded';
        CREATE INDEX idx_energy_cycles_asset
            ON energy_battery_cycles(asset_id, status, cycled_on);

        CREATE TABLE energy_generator_runs (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            asset_id INTEGER NOT NULL REFERENCES energy_assets(id),
            ran_on TEXT NOT NULL,
            reason TEXT NOT NULL CHECK (reason IN (
                'outage', 'peak_shaving', 'test', 'harvest_load',
                'other')),
            hours_deci INTEGER NOT NULL
                CHECK (hours_deci BETWEEN 1 AND 240),
            fuel_deci_l INTEGER NOT NULL CHECK (fuel_deci_l >= 0),
            generated_deci_kwh INTEGER NOT NULL
                CHECK (generated_deci_kwh >= 0),
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (generated_deci_kwh = 0 OR fuel_deci_l > 0),
            CHECK (status != 'void' OR void_reason != '')
        );
        CREATE INDEX idx_energy_runs_asset
            ON energy_generator_runs(asset_id, status, ran_on);
        """,
    ),
    (
        89,
        """
        CREATE TABLE distributors (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            territory TEXT NOT NULL,
            country TEXT NOT NULL,
            contact_email TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'suspended',
                                  'terminated')),
            suspend_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (status = 'active' OR suspend_reason != '')
        );
        CREATE INDEX idx_distributors_status
            ON distributors(status, country);

        CREATE TABLE distribution_agreements (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            distributor_id INTEGER NOT NULL
                REFERENCES distributors(id),
            territory TEXT NOT NULL,
            exclusive INTEGER NOT NULL DEFAULT 0
                CHECK (exclusive IN (0, 1)),
            starts_on TEXT NOT NULL,
            ends_on TEXT NOT NULL,
            margin_deci_pct INTEGER NOT NULL
                CHECK (margin_deci_pct BETWEEN 0 AND 1000),
            discount_deci_pct INTEGER NOT NULL
                CHECK (discount_deci_pct BETWEEN 0 AND 1000),
            min_annual_cases INTEGER NOT NULL DEFAULT 0
                CHECK (min_annual_cases >= 0),
            rebate_tier1_cases INTEGER
                CHECK (rebate_tier1_cases IS NULL
                       OR rebate_tier1_cases > 0),
            rebate_tier1_deci_pct INTEGER
                CHECK (rebate_tier1_deci_pct IS NULL
                       OR rebate_tier1_deci_pct BETWEEN 0 AND 1000),
            rebate_tier2_cases INTEGER
                CHECK (rebate_tier2_cases IS NULL
                       OR rebate_tier2_cases > 0),
            rebate_tier2_deci_pct INTEGER
                CHECK (rebate_tier2_deci_pct IS NULL
                       OR rebate_tier2_deci_pct BETWEEN 0 AND 1000),
            status TEXT NOT NULL DEFAULT 'draft'
                CHECK (status IN ('draft', 'active', 'suspended',
                                  'expired', 'terminated')),
            suspend_reason TEXT NOT NULL DEFAULT '',
            end_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (ends_on > starts_on),
            CHECK (margin_deci_pct + discount_deci_pct <= 600),
            CHECK (exclusive = 0 OR min_annual_cases > 0),
            CHECK ((rebate_tier1_cases IS NULL)
                   = (rebate_tier1_deci_pct IS NULL)),
            CHECK ((rebate_tier2_cases IS NULL)
                   = (rebate_tier2_deci_pct IS NULL)),
            CHECK (rebate_tier2_cases IS NULL
                   OR (rebate_tier1_cases IS NOT NULL
                       AND rebate_tier2_cases > rebate_tier1_cases
                       AND rebate_tier2_deci_pct
                           > rebate_tier1_deci_pct)),
            CHECK (status != 'suspended' OR suspend_reason != ''),
            CHECK (status NOT IN ('expired', 'terminated')
                   OR end_reason != '')
        );
        CREATE INDEX idx_distribution_agreements_distributor
            ON distribution_agreements(distributor_id, status,
                                       starts_on);
        CREATE INDEX idx_distribution_agreements_territory
            ON distribution_agreements(territory, status);

        CREATE TABLE distribution_shipments (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            agreement_id INTEGER NOT NULL
                REFERENCES distribution_agreements(id),
            stock_id INTEGER NOT NULL REFERENCES finished_stock(id),
            cases INTEGER NOT NULL CHECK (cases > 0),
            planned_on TEXT NOT NULL,
            list_price_per_case_cents INTEGER NOT NULL
                CHECK (list_price_per_case_cents > 0),
            gross_value_cents INTEGER NOT NULL
                CHECK (gross_value_cents >= 0),
            discount_cents INTEGER NOT NULL
                CHECK (discount_cents >= 0),
            net_value_cents INTEGER NOT NULL
                CHECK (net_value_cents >= 0),
            margin_value_cents INTEGER NOT NULL
                CHECK (margin_value_cents >= 0),
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'shipped', 'delivered',
                                  'cancelled')),
            shipped_on TEXT,
            delivered_on TEXT,
            cancel_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (gross_value_cents
                   = cases * list_price_per_case_cents),
            CHECK (net_value_cents
                   = gross_value_cents - discount_cents),
            CHECK (status NOT IN ('shipped', 'delivered')
                   OR shipped_on IS NOT NULL),
            CHECK (status != 'delivered'
                   OR delivered_on IS NOT NULL),
            CHECK (status != 'cancelled' OR cancel_reason != '')
        );
        CREATE INDEX idx_distribution_shipments_agreement
            ON distribution_shipments(agreement_id, status,
                                      planned_on);
        CREATE INDEX idx_distribution_shipments_stock
            ON distribution_shipments(stock_id, status);

        CREATE TABLE distribution_depletions (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            agreement_id INTEGER NOT NULL
                REFERENCES distribution_agreements(id),
            stock_id INTEGER REFERENCES finished_stock(id),
            period_start TEXT NOT NULL,
            period_end TEXT NOT NULL,
            cases_depleted INTEGER NOT NULL
                CHECK (cases_depleted >= 0),
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (period_end >= period_start),
            CHECK (status != 'void' OR void_reason != '')
        );
        CREATE UNIQUE INDEX idx_distribution_depletions_period
            ON distribution_depletions(
                agreement_id, period_start, period_end,
                COALESCE(stock_id, -1))
            WHERE status = 'recorded';
        CREATE INDEX idx_distribution_depletions_agreement
            ON distribution_depletions(agreement_id, status,
                                        period_start);

        CREATE TABLE distribution_rebates (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            agreement_id INTEGER NOT NULL
                REFERENCES distribution_agreements(id),
            year INTEGER NOT NULL CHECK (year BETWEEN 1900 AND 2100),
            tier INTEGER NOT NULL CHECK (tier IN (1, 2)),
            delivered_cases INTEGER NOT NULL
                CHECK (delivered_cases > 0),
            basis_cents INTEGER NOT NULL CHECK (basis_cents >= 0),
            rebate_deci_pct INTEGER NOT NULL
                CHECK (rebate_deci_pct BETWEEN 0 AND 1000),
            amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
            status TEXT NOT NULL DEFAULT 'earned'
                CHECK (status IN ('earned', 'approved', 'paid',
                                  'void')),
            payment_reference TEXT NOT NULL DEFAULT '',
            paid_on TEXT,
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (status != 'paid'
                   OR (payment_reference != ''
                       AND paid_on IS NOT NULL)),
            CHECK (status != 'void' OR void_reason != '')
        );
        CREATE UNIQUE INDEX idx_distribution_rebates_year
            ON distribution_rebates(agreement_id, year)
            WHERE status IN ('earned', 'approved', 'paid');
        CREATE INDEX idx_distribution_rebates_agreement
            ON distribution_rebates(agreement_id, status, year);
        """,
    ),
    (
        90,
        """
        CREATE TABLE filter_media (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN (
                'pad_sheet', 'lenticular', 'membrane_cartridge',
                'crossflow_membrane', 'diatomaceous_earth',
                'perlite', 'cellulose')),
            pore_centi_micron INTEGER
                CHECK (pore_centi_micron IS NULL
                       OR pore_centi_micron BETWEEN 10 AND 1000),
            area_centi_m2 INTEGER
                CHECK (area_centi_m2 IS NULL OR area_centi_m2 > 0),
            max_dp_centi_bar INTEGER NOT NULL
                CHECK (max_dp_centi_bar BETWEEN 1 AND 1000),
            material TEXT NOT NULL DEFAULT '',
            supplier TEXT NOT NULL DEFAULT '',
            unit_cost_cents INTEGER
                CHECK (unit_cost_cents IS NULL OR unit_cost_cents >= 0),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            retire_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK ((kind IN ('diatomaceous_earth', 'perlite',
                              'cellulose')
                    AND pore_centi_micron IS NULL
                    AND area_centi_m2 IS NULL)
                   OR (kind IN ('pad_sheet', 'lenticular',
                                'membrane_cartridge',
                                'crossflow_membrane')
                       AND pore_centi_micron IS NOT NULL
                       AND area_centi_m2 IS NOT NULL)),
            CHECK (kind != 'membrane_cartridge'
                   OR pore_centi_micron <= 120),
            CHECK (status != 'retired' OR retire_reason != '')
        );
        CREATE INDEX idx_filter_media_kind
            ON filter_media(kind, status);

        CREATE TABLE filterability_tests (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            tested_on TEXT NOT NULL,
            pore_centi_micron INTEGER NOT NULL
                CHECK (pore_centi_micron BETWEEN 10 AND 1000),
            sample_ml INTEGER NOT NULL CHECK (sample_ml > 0),
            first_half_sec INTEGER NOT NULL
                CHECK (first_half_sec > 0),
            second_half_sec INTEGER NOT NULL
                CHECK (second_half_sec >= first_half_sec),
            ntu_centi INTEGER
                CHECK (ntu_centi IS NULL
                       OR ntu_centi BETWEEN 0 AND 100000),
            tester TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (status != 'void' OR void_reason != '')
        );
        CREATE INDEX idx_filterability_tests_lot
            ON filterability_tests(lot_id, status, tested_on);

        CREATE TABLE filtration_runs (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            media_id INTEGER NOT NULL REFERENCES filter_media(id),
            purpose TEXT NOT NULL CHECK (purpose IN (
                'clarification', 'polish', 'sterile_bottling',
                'microbial_stabilisation', 'lees_recovery',
                'juice_clarification')),
            planned_on TEXT NOT NULL,
            started_on TEXT,
            completed_on TEXT,
            target_volume_ml INTEGER
                CHECK (target_volume_ml IS NULL
                       OR target_volume_ml > 0),
            volume_ml INTEGER
                CHECK (volume_ml IS NULL OR volume_ml >= 0),
            duration_min INTEGER
                CHECK (duration_min IS NULL OR duration_min > 0),
            pre_ntu_centi INTEGER
                CHECK (pre_ntu_centi IS NULL
                       OR pre_ntu_centi BETWEEN 0 AND 100000),
            post_ntu_centi INTEGER
                CHECK (post_ntu_centi IS NULL
                       OR post_ntu_centi BETWEEN 0 AND 100000),
            start_dp_centi_bar INTEGER
                CHECK (start_dp_centi_bar IS NULL
                       OR start_dp_centi_bar BETWEEN 0 AND 1000),
            end_dp_centi_bar INTEGER
                CHECK (end_dp_centi_bar IS NULL
                       OR end_dp_centi_bar BETWEEN 0 AND 1000),
            loss_ml INTEGER
                CHECK (loss_ml IS NULL OR loss_ml >= 0),
            integrity_kind TEXT
                CHECK (integrity_kind IS NULL OR integrity_kind IN (
                    'bubble_point', 'water_flow', 'diffusive_flow',
                    'none')),
            integrity_result TEXT
                CHECK (integrity_result IS NULL
                       OR integrity_result IN ('pass', 'fail')),
            actual_cost_cents INTEGER
                CHECK (actual_cost_cents IS NULL
                       OR actual_cost_cents >= 0),
            override_reason TEXT NOT NULL DEFAULT '',
            abort_reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'running', 'completed',
                                  'aborted', 'cancelled')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (status NOT IN ('running', 'completed', 'aborted')
                   OR started_on IS NOT NULL),
            CHECK (status NOT IN ('completed', 'aborted')
                   OR completed_on IS NOT NULL),
            CHECK (status != 'completed'
                   OR (volume_ml > 0 AND duration_min IS NOT NULL
                       AND post_ntu_centi IS NOT NULL
                       AND end_dp_centi_bar IS NOT NULL)),
            CHECK (status NOT IN ('aborted', 'cancelled')
                   OR abort_reason != ''),
            CHECK ((integrity_kind IS NULL
                    OR integrity_kind = 'none')
                   = (integrity_result IS NULL)),
            CHECK (loss_ml IS NULL OR volume_ml IS NULL
                   OR loss_ml <= volume_ml)
        );
        CREATE UNIQUE INDEX idx_filtration_runs_live_lot
            ON filtration_runs(lot_id)
            WHERE status IN ('planned', 'running');
        CREATE INDEX idx_filtration_runs_lot
            ON filtration_runs(lot_id, status, planned_on);
        CREATE INDEX idx_filtration_runs_media
            ON filtration_runs(media_id, status);
        """,
    ),
    (
        91,
        """
        CREATE TABLE irrigation_zones (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            name TEXT NOT NULL,
            method TEXT NOT NULL CHECK (method IN (
                'drip', 'subsurface_drip', 'micro_sprinkler',
                'sprinkler', 'furrow')),
            emitter_flow_centi_lph INTEGER
                CHECK (emitter_flow_centi_lph IS NULL
                       OR emitter_flow_centi_lph BETWEEN 10 AND 10000),
            emitters_per_vine_x10 INTEGER
                CHECK (emitters_per_vine_x10 IS NULL
                       OR emitters_per_vine_x10 BETWEEN 1 AND 100),
            application_rate_centi_mm_h INTEGER
                CHECK (application_rate_centi_mm_h IS NULL
                       OR application_rate_centi_mm_h
                          BETWEEN 10 AND 10000),
            wetted_fraction_pct INTEGER NOT NULL
                CHECK (wetted_fraction_pct BETWEEN 10 AND 100),
            efficiency_pct INTEGER NOT NULL
                CHECK (efficiency_pct BETWEEN 40 AND 100),
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'suspended', 'retired')),
            status_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK ((method IN ('drip', 'subsurface_drip',
                               'micro_sprinkler')
                    AND emitter_flow_centi_lph IS NOT NULL
                    AND emitters_per_vine_x10 IS NOT NULL
                    AND application_rate_centi_mm_h IS NULL)
                   OR (method IN ('sprinkler', 'furrow')
                       AND emitter_flow_centi_lph IS NULL
                       AND emitters_per_vine_x10 IS NULL
                       AND application_rate_centi_mm_h IS NOT NULL)),
            CHECK ((method IN ('drip', 'subsurface_drip')
                    AND wetted_fraction_pct BETWEEN 10 AND 70)
                   OR (method = 'micro_sprinkler'
                       AND wetted_fraction_pct BETWEEN 30 AND 95)
                   OR (method = 'sprinkler'
                       AND wetted_fraction_pct BETWEEN 80 AND 100)
                   OR (method = 'furrow'
                       AND wetted_fraction_pct BETWEEN 40 AND 100)),
            CHECK (status = 'active' OR status_reason != '')
        );
        CREATE UNIQUE INDEX idx_irrigation_zones_active_method
            ON irrigation_zones(block_id, method)
            WHERE status = 'active';
        CREATE INDEX idx_irrigation_zones_block
            ON irrigation_zones(block_id, status, method);

        CREATE TABLE water_status_readings (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            read_on TEXT NOT NULL,
            method TEXT NOT NULL CHECK (method IN (
                'capacitance_probe', 'tensiometer',
                'pressure_chamber', 'neutron_probe', 'visual')),
            depth_cm INTEGER
                CHECK (depth_cm IS NULL
                       OR depth_cm BETWEEN 10 AND 200),
            value_centi INTEGER NOT NULL,
            tester TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'recorded'
                CHECK (status IN ('recorded', 'void')),
            void_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK ((method IN ('capacitance_probe', 'tensiometer',
                               'neutron_probe')
                    AND depth_cm IS NOT NULL)
                   OR (method IN ('pressure_chamber', 'visual')
                       AND depth_cm IS NULL)),
            CHECK ((method IN ('capacitance_probe', 'neutron_probe')
                    AND value_centi BETWEEN 0 AND 6000)
                   OR (method = 'tensiometer'
                       AND value_centi BETWEEN 0 AND 20000)
                   OR (method = 'pressure_chamber'
                       AND value_centi BETWEEN -300 AND 0)
                   OR (method = 'visual'
                       AND value_centi BETWEEN 100 AND 500
                       AND value_centi % 100 = 0)),
            CHECK (status != 'void' OR void_reason != '')
        );
        CREATE UNIQUE INDEX idx_water_status_readings_unique
            ON water_status_readings(
                block_id, method, read_on, COALESCE(depth_cm, -1))
            WHERE status = 'recorded';
        CREATE INDEX idx_water_status_readings_block
            ON water_status_readings(block_id, status, read_on);

        CREATE TABLE irrigation_events (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            zone_id INTEGER NOT NULL REFERENCES irrigation_zones(id),
            source_id INTEGER REFERENCES water_sources(id),
            purpose TEXT NOT NULL CHECK (purpose IN (
                'establishment', 'deficit_regulated',
                'full_replacement', 'frost_protection',
                'fertigation', 'leaching')),
            product TEXT NOT NULL DEFAULT '',
            planned_on TEXT NOT NULL,
            started_on TEXT,
            completed_on TEXT,
            planned_depth_centi_mm INTEGER NOT NULL
                CHECK (planned_depth_centi_mm BETWEEN 50 AND 15000),
            planned_duration_centi_h INTEGER NOT NULL
                CHECK (planned_duration_centi_h BETWEEN 10 AND 7200),
            planned_volume_l INTEGER NOT NULL
                CHECK (planned_volume_l > 0),
            rate_centi_mm_h INTEGER NOT NULL
                CHECK (rate_centi_mm_h > 0),
            actual_duration_centi_h INTEGER
                CHECK (actual_duration_centi_h IS NULL
                       OR actual_duration_centi_h
                          BETWEEN 1 AND 16800),
            metered_volume_l INTEGER
                CHECK (metered_volume_l IS NULL
                       OR metered_volume_l > 0),
            actual_cost_cents INTEGER
                CHECK (actual_cost_cents IS NULL
                       OR actual_cost_cents >= 0),
            override_reason TEXT NOT NULL DEFAULT '',
            abort_reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'running', 'completed',
                                  'aborted', 'cancelled')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK ((purpose = 'fertigation' AND product != '')
                   OR (purpose != 'fertigation' AND product = '')),
            CHECK (started_on IS NULL OR started_on >= planned_on),
            CHECK (completed_on IS NULL OR started_on IS NULL
                   OR completed_on >= started_on),
            CHECK (status NOT IN ('running', 'completed', 'aborted')
                   OR started_on IS NOT NULL),
            CHECK (status NOT IN ('completed', 'aborted')
                   OR completed_on IS NOT NULL),
            CHECK (status != 'completed'
                   OR (actual_duration_centi_h IS NOT NULL
                       AND metered_volume_l IS NOT NULL)),
            CHECK (status NOT IN ('aborted', 'cancelled')
                   OR abort_reason != '')
        );
        CREATE UNIQUE INDEX idx_irrigation_events_live_zone
            ON irrigation_events(zone_id)
            WHERE status IN ('planned', 'running');
        CREATE INDEX idx_irrigation_events_zone
            ON irrigation_events(zone_id, status, planned_on);
        CREATE INDEX idx_irrigation_events_source
            ON irrigation_events(source_id, status);
        """,
    ),
    (
        92,
        """
        CREATE TABLE addition_agents (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            category TEXT NOT NULL CHECK (category IN (
                'fining_protein', 'fining_mineral',
                'fining_synthetic', 'adsorbent', 'tannin', 'enzyme',
                'nutrient', 'acidulant', 'deacidifier',
                'antioxidant', 'preservative', 'colour', 'other')),
            form TEXT NOT NULL CHECK (form IN (
                'powder', 'liquid', 'granule', 'sheet')),
            allergen_source TEXT NOT NULL DEFAULT 'none'
                CHECK (allergen_source IN (
                    'none', 'egg', 'milk', 'fish', 'crustacean',
                    'soy')),
            purposes TEXT NOT NULL CHECK (purposes != ''),
            max_dose_centi_g_hl INTEGER NOT NULL
                CHECK (max_dose_centi_g_hl BETWEEN 1 AND 100000),
            typical_min_centi_g_hl INTEGER
                CHECK (typical_min_centi_g_hl IS NULL
                       OR typical_min_centi_g_hl
                          BETWEEN 1 AND 100000),
            typical_max_centi_g_hl INTEGER
                CHECK (typical_max_centi_g_hl IS NULL
                       OR typical_max_centi_g_hl
                          BETWEEN 1 AND 100000),
            unit_cost_cents_per_kg INTEGER
                CHECK (unit_cost_cents_per_kg IS NULL
                       OR unit_cost_cents_per_kg >= 0),
            supplier TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            retire_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK ((category = 'fining_protein'
                    AND allergen_source IN ('egg', 'milk', 'fish',
                                            'crustacean', 'soy'))
                   OR (category = 'nutrient'
                       AND allergen_source IN ('none', 'soy'))
                   OR (category = 'other')
                   OR (category NOT IN ('fining_protein', 'nutrient',
                                        'other')
                       AND allergen_source = 'none')),
            CHECK (form != 'sheet' OR category IN (
                'fining_protein', 'fining_mineral',
                'fining_synthetic')),
            CHECK ((typical_min_centi_g_hl IS NULL)
                   = (typical_max_centi_g_hl IS NULL)),
            CHECK (typical_min_centi_g_hl IS NULL
                   OR (typical_min_centi_g_hl
                           <= typical_max_centi_g_hl
                       AND typical_max_centi_g_hl
                           <= max_dose_centi_g_hl)),
            CHECK (status != 'retired' OR retire_reason != '')
        );
        CREATE INDEX idx_addition_agents_category
            ON addition_agents(category, status, code);

        CREATE TABLE bench_trial_sets (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            agent_id INTEGER NOT NULL REFERENCES addition_agents(id),
            purpose TEXT NOT NULL CHECK (purpose IN (
                'protein_stability', 'clarity',
                'phenolic_softening', 'colour_stripping', 'aroma',
                'microbial', 'oxidation', 'acidity_up',
                'acidity_down', 'fermentation_nutrition', 'other')),
            target_score INTEGER NOT NULL DEFAULT 4
                CHECK (target_score BETWEEN 1 AND 5),
            status TEXT NOT NULL DEFAULT 'open'
                CHECK (status IN ('open', 'concluded', 'abandoned')),
            opened_on TEXT NOT NULL,
            closed_on TEXT,
            chosen_dose_centi_g_hl INTEGER
                CHECK (chosen_dose_centi_g_hl IS NULL
                       OR chosen_dose_centi_g_hl
                          BETWEEN 1 AND 100000),
            assessor TEXT NOT NULL DEFAULT '',
            override_reason TEXT NOT NULL DEFAULT '',
            abandon_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (closed_on IS NULL OR closed_on >= opened_on),
            CHECK ((status = 'open' AND closed_on IS NULL
                    AND chosen_dose_centi_g_hl IS NULL)
                   OR (status = 'concluded' AND closed_on IS NOT NULL
                       AND chosen_dose_centi_g_hl IS NOT NULL)
                   OR (status = 'abandoned' AND closed_on IS NOT NULL
                       AND abandon_reason != ''))
        );
        CREATE UNIQUE INDEX idx_bench_trial_sets_open_lot_agent
            ON bench_trial_sets(lot_id, agent_id)
            WHERE status = 'open';
        CREATE INDEX idx_bench_trial_sets_lot
            ON bench_trial_sets(lot_id, status, opened_on);
        CREATE INDEX idx_bench_trial_sets_agent
            ON bench_trial_sets(agent_id, status);

        CREATE TABLE bench_trial_doses (
            id INTEGER PRIMARY KEY,
            set_id INTEGER NOT NULL REFERENCES bench_trial_sets(id),
            dose_centi_g_hl INTEGER NOT NULL
                CHECK (dose_centi_g_hl BETWEEN 1 AND 100000),
            score INTEGER NOT NULL CHECK (score BETWEEN 0 AND 5),
            assessed_on TEXT NOT NULL,
            assessor TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (set_id, dose_centi_g_hl)
        );
        CREATE INDEX idx_bench_trial_doses_set
            ON bench_trial_doses(set_id, dose_centi_g_hl);

        CREATE TABLE addition_records (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            agent_id INTEGER NOT NULL REFERENCES addition_agents(id),
            bench_trial_set_id INTEGER
                REFERENCES bench_trial_sets(id),
            purpose TEXT NOT NULL CHECK (purpose IN (
                'protein_stability', 'clarity',
                'phenolic_softening', 'colour_stripping', 'aroma',
                'microbial', 'oxidation', 'acidity_up',
                'acidity_down', 'fermentation_nutrition', 'other')),
            dose_centi_g_hl INTEGER NOT NULL
                CHECK (dose_centi_g_hl BETWEEN 1 AND 100000),
            planned_mg INTEGER NOT NULL CHECK (planned_mg > 0),
            planned_on TEXT NOT NULL,
            applied_on TEXT,
            racked_on TEXT,
            actual_mg INTEGER
                CHECK (actual_mg IS NULL OR actual_mg > 0),
            preparation_note TEXT NOT NULL DEFAULT '',
            settling_days INTEGER
                CHECK (settling_days IS NULL
                       OR settling_days BETWEEN 1 AND 60),
            actual_cost_cents INTEGER
                CHECK (actual_cost_cents IS NULL
                       OR actual_cost_cents >= 0),
            override_reason TEXT NOT NULL DEFAULT '',
            cancel_reason TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'planned'
                CHECK (status IN ('planned', 'applied', 'racked',
                                  'cancelled')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (applied_on IS NULL OR applied_on >= planned_on),
            CHECK (racked_on IS NULL OR applied_on IS NULL
                   OR racked_on >= applied_on),
            CHECK (status NOT IN ('applied', 'racked')
                   OR (applied_on IS NOT NULL
                       AND actual_mg IS NOT NULL)),
            CHECK (status != 'racked' OR racked_on IS NOT NULL),
            CHECK (status != 'cancelled' OR cancel_reason != '')
        );
        CREATE INDEX idx_addition_records_lot
            ON addition_records(lot_id, status, planned_on);
        CREATE INDEX idx_addition_records_agent
            ON addition_records(agent_id, status);
        CREATE INDEX idx_addition_records_trial
            ON addition_records(bench_trial_set_id);
        """,
    ),
    (
        93,
        """
        CREATE TABLE drying_rooms (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN (
                'fruttaio', 'loft', 'tunnel', 'greenhouse',
                'straw_mats')),
            capacity_grams INTEGER NOT NULL CHECK (capacity_grams > 0),
            ventilated INTEGER NOT NULL DEFAULT 0
                CHECK (ventilated IN (0, 1)),
            dehumidified INTEGER NOT NULL DEFAULT 0
                CHECK (dehumidified IN (0, 1)),
            location TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            retire_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (kind NOT IN ('tunnel', 'greenhouse')
                   OR ventilated = 1),
            CHECK (kind != 'straw_mats' OR dehumidified = 0)
        );
        CREATE TABLE drying_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            room_id INTEGER NOT NULL REFERENCES drying_rooms(id),
            block_id INTEGER REFERENCES blocks(id),
            variety_id INTEGER REFERENCES varieties(id),
            target_style TEXT NOT NULL CHECK (target_style IN (
                'passito', 'straw_wine', 'vin_santo', 'recioto',
                'amarone_style', 'sweet')),
            intake_grams INTEGER NOT NULL CHECK (intake_grams > 0),
            intake_brix_centi INTEGER NOT NULL
                CHECK (intake_brix_centi BETWEEN 500 AND 6000),
            target_loss_centi_pct INTEGER NOT NULL
                CHECK (target_loss_centi_pct BETWEEN 100 AND 9000),
            target_brix_centi INTEGER
                CHECK (target_brix_centi IS NULL
                       OR target_brix_centi BETWEEN 500 AND 6000),
            intake_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'drying'
                CHECK (status IN ('drying', 'pressed', 'discarded')),
            closed_on TEXT,
            must_ml INTEGER CHECK (must_ml IS NULL OR must_ml > 0),
            must_brix_centi INTEGER
                CHECK (must_brix_centi IS NULL
                       OR must_brix_centi BETWEEN 500 AND 6000),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_drying_lots_room
            ON drying_lots(room_id, status, intake_on);
        CREATE TABLE drying_weighings (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES drying_lots(id),
            weighed_on TEXT NOT NULL,
            current_grams INTEGER NOT NULL CHECK (current_grams > 0),
            mould_centi_pct INTEGER NOT NULL
                CHECK (mould_centi_pct BETWEEN 0 AND 10000),
            sorted_grams INTEGER NOT NULL DEFAULT 0
                CHECK (sorted_grams >= 0),
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN -200 AND 600),
            humidity_centi_pct INTEGER
                CHECK (humidity_centi_pct IS NULL
                       OR humidity_centi_pct BETWEEN 0 AND 10000),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (lot_id, weighed_on)
        );
        CREATE TABLE drying_events (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES drying_lots(id),
            kind TEXT NOT NULL CHECK (kind IN (
                'turn', 'inspect', 'sort', 'fan_run', 'fumigate')),
            event_on TEXT NOT NULL,
            crew TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_drying_events_lot
            ON drying_events(lot_id, event_on);
        """,
    ),
    (
        94,
        """
        CREATE TABLE botanicals (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            role TEXT NOT NULL CHECK (role IN (
                'bitter', 'aromatic', 'citrus', 'spice', 'floral',
                'root', 'fruit', 'other')),
            is_artemisia INTEGER NOT NULL DEFAULT 0
                CHECK (is_artemisia IN (0, 1)),
            max_dose_centi_g_l INTEGER NOT NULL
                CHECK (max_dose_centi_g_l BETWEEN 1 AND 10000),
            thujone_mg_per_g_centi INTEGER
                CHECK (thujone_mg_per_g_centi IS NULL
                       OR thujone_mg_per_g_centi BETWEEN 0 AND 100000),
            origin TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            retire_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (is_artemisia = 0 OR role = 'bitter')
        );
        CREATE TABLE vermouth_recipes (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            style TEXT NOT NULL CHECK (style IN (
                'dry', 'semi_dry', 'semi_sweet', 'sweet')),
            target_abv_centi INTEGER NOT NULL
                CHECK (target_abv_centi BETWEEN 1450 AND 2200),
            target_sugar_centi_g_l INTEGER NOT NULL
                CHECK (target_sugar_centi_g_l BETWEEN 0 AND 40000),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE vermouth_recipe_lines (
            recipe_id INTEGER NOT NULL REFERENCES vermouth_recipes(id),
            botanical_id INTEGER NOT NULL REFERENCES botanicals(id),
            dose_centi_g_l INTEGER NOT NULL
                CHECK (dose_centi_g_l BETWEEN 1 AND 10000),
            PRIMARY KEY (recipe_id, botanical_id)
        );
        CREATE TABLE vermouth_batches (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            recipe_id INTEGER NOT NULL REFERENCES vermouth_recipes(id),
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            maceration_method TEXT NOT NULL CHECK (maceration_method IN (
                'cold', 'warm', 'vacuum', 'percolation')),
            maceration_started_on TEXT NOT NULL,
            base_ml INTEGER NOT NULL CHECK (base_ml > 0),
            base_abv_centi INTEGER NOT NULL
                CHECK (base_abv_centi BETWEEN 1 AND 4000),
            base_sugar_centi_g_l INTEGER NOT NULL DEFAULT 0
                CHECK (base_sugar_centi_g_l BETWEEN 0 AND 40000),
            spirit_ml INTEGER CHECK (spirit_ml IS NULL OR spirit_ml > 0),
            spirit_abv_centi INTEGER
                CHECK (spirit_abv_centi IS NULL
                       OR spirit_abv_centi BETWEEN 1 AND 10000),
            sweetener_kind TEXT CHECK (sweetener_kind IS NULL
                OR sweetener_kind IN (
                    'mistelle', 'sugar_syrup', 'concentrated_must')),
            sweetener_ml INTEGER
                CHECK (sweetener_ml IS NULL OR sweetener_ml > 0),
            sweetener_sugar_centi_g_l INTEGER
                CHECK (sweetener_sugar_centi_g_l IS NULL
                       OR sweetener_sugar_centi_g_l
                          BETWEEN 1 AND 100000),
            sweetener_abv_centi INTEGER
                CHECK (sweetener_abv_centi IS NULL
                       OR sweetener_abv_centi BETWEEN 0 AND 4000),
            status TEXT NOT NULL DEFAULT 'macerating' CHECK (status IN (
                'macerating', 'strained', 'resting', 'bottled',
                'discarded')),
            strained_on TEXT,
            resting_started_on TEXT,
            bottled_on TEXT,
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_vermouth_batches_status
            ON vermouth_batches(status, maceration_started_on);
        """,
    ),
    (
        95,
        """
        CREATE TABLE acetators (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN (
                'orleans_barrel', 'submerged', 'trickling',
                'surface_vat')),
            capacity_ml INTEGER NOT NULL CHECK (capacity_ml > 0),
            aerated INTEGER NOT NULL DEFAULT 0
                CHECK (aerated IN (0, 1)),
            location TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            retire_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (kind NOT IN ('submerged', 'trickling')
                   OR aerated = 1)
        );
        CREATE TABLE vinegar_cultures (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT '',
            generation INTEGER NOT NULL DEFAULT 1
                CHECK (generation BETWEEN 1 AND 1000),
            status TEXT NOT NULL DEFAULT 'viable'
                CHECK (status IN ('viable', 'tired', 'dead')),
            status_reason TEXT,
            started_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE vinegar_batches (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            acetator_id INTEGER NOT NULL REFERENCES acetators(id),
            culture_id INTEGER NOT NULL
                REFERENCES vinegar_cultures(id),
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            starting_abv_centi INTEGER NOT NULL
                CHECK (starting_abv_centi BETWEEN 1 AND 2000),
            starting_acidity_centi INTEGER NOT NULL DEFAULT 0
                CHECK (starting_acidity_centi BETWEEN 0 AND 2000),
            target_acidity_centi INTEGER NOT NULL
                CHECK (target_acidity_centi BETWEEN 400 AND 2000),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'acetifying' CHECK (status IN (
                'acetifying', 'ageing', 'bottled', 'discarded')),
            ageing_started_on TEXT,
            bottled_on TEXT,
            bottled_acidity_centi INTEGER
                CHECK (bottled_acidity_centi IS NULL
                       OR bottled_acidity_centi BETWEEN 400 AND 2000),
            diluent_ml INTEGER
                CHECK (diluent_ml IS NULL OR diluent_ml >= 0),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_vinegar_batches_status
            ON vinegar_batches(status, started_on);
        CREATE TABLE vinegar_readings (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES vinegar_batches(id),
            read_on TEXT NOT NULL,
            acidity_centi INTEGER NOT NULL
                CHECK (acidity_centi BETWEEN 0 AND 2000),
            residual_alcohol_centi INTEGER
                CHECK (residual_alcohol_centi IS NULL
                       OR residual_alcohol_centi BETWEEN 0 AND 2000),
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN -200 AND 600),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (batch_id, read_on)
        );
        CREATE TABLE vinegar_infusions (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES vinegar_batches(id),
            kind TEXT NOT NULL CHECK (kind IN (
                'herb', 'fruit', 'spice', 'flower', 'other')),
            ingredient TEXT NOT NULL,
            infused_on TEXT NOT NULL,
            steep_days INTEGER NOT NULL
                CHECK (steep_days BETWEEN 1 AND 365),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        96,
        """
        CREATE TABLE carbonic_tanks (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN (
                'stainless_sealed', 'concrete_egg', 'amphora',
                'plastic_sealed')),
            capacity_ml INTEGER NOT NULL CHECK (capacity_ml > 0),
            co2_inlet INTEGER NOT NULL DEFAULT 0
                CHECK (co2_inlet IN (0, 1)),
            temperature_control INTEGER NOT NULL DEFAULT 0
                CHECK (temperature_control IN (0, 1)),
            location TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active'
                CHECK (status IN ('active', 'retired')),
            retire_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE carbonic_batches (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            tank_id INTEGER NOT NULL REFERENCES carbonic_tanks(id),
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            method TEXT NOT NULL CHECK (method IN (
                'full_carbonic', 'semi_carbonic', 'whole_cluster')),
            whole_bunch_pct INTEGER NOT NULL
                CHECK (whole_bunch_pct BETWEEN 0 AND 100),
            stem_pct INTEGER NOT NULL DEFAULT 0
                CHECK (stem_pct BETWEEN 0 AND 100),
            crushed_bottom_pct INTEGER NOT NULL DEFAULT 0
                CHECK (crushed_bottom_pct BETWEEN 0 AND 100),
            fruit_g INTEGER NOT NULL CHECK (fruit_g > 0),
            starting_brix_centi INTEGER NOT NULL
                CHECK (starting_brix_centi BETWEEN 1 AND 4000),
            malic_before_centi_g_l INTEGER
                CHECK (malic_before_centi_g_l IS NULL
                       OR malic_before_centi_g_l BETWEEN 0 AND 2000),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'sealed' CHECK (status IN (
                'sealed', 'pressed', 'finished', 'discarded')),
            pressed_on TEXT,
            press_volume_ml INTEGER
                CHECK (press_volume_ml IS NULL OR press_volume_ml > 0),
            finished_on TEXT,
            final_abv_centi INTEGER
                CHECK (final_abv_centi IS NULL
                       OR final_abv_centi BETWEEN 1 AND 2000),
            residual_sugar_centi_g_l INTEGER
                CHECK (residual_sugar_centi_g_l IS NULL
                       OR residual_sugar_centi_g_l BETWEEN 0 AND 50000),
            malic_after_centi_g_l INTEGER
                CHECK (malic_after_centi_g_l IS NULL
                       OR malic_after_centi_g_l BETWEEN 0 AND 2000),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (stem_pct <= whole_bunch_pct),
            CHECK (whole_bunch_pct + crushed_bottom_pct <= 100)
        );
        CREATE INDEX idx_carbonic_batches_status
            ON carbonic_batches(status, started_on);
        CREATE TABLE carbonic_readings (
            id INTEGER PRIMARY KEY,
            batch_id INTEGER NOT NULL REFERENCES carbonic_batches(id),
            read_on TEXT NOT NULL,
            co2_pct INTEGER
                CHECK (co2_pct IS NULL OR co2_pct BETWEEN 0 AND 100),
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN -100 AND 600),
            berry_integrity_pct INTEGER
                CHECK (berry_integrity_pct IS NULL
                       OR berry_integrity_pct BETWEEN 0 AND 100),
            juice_brix_centi INTEGER
                CHECK (juice_brix_centi IS NULL
                       OR juice_brix_centi BETWEEN 0 AND 4000),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (batch_id, read_on)
        );
        """,
    ),
    (
        97,
        """
        CREATE TABLE icewine_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            variety TEXT NOT NULL,
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2200),
            expected_g INTEGER NOT NULL CHECK (expected_g > 0),
            netted INTEGER NOT NULL DEFAULT 0 CHECK (netted IN (0, 1)),
            target_brix_centi INTEGER NOT NULL
                CHECK (target_brix_centi BETWEEN 3500 AND 6000),
            registered_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'hanging' CHECK (status IN (
                'hanging', 'picked', 'pressed', 'finished',
                'discarded')),
            picked_on TEXT,
            picked_g INTEGER CHECK (picked_g IS NULL OR picked_g > 0),
            pick_temperature_c_x10 INTEGER
                CHECK (pick_temperature_c_x10 IS NULL
                       OR pick_temperature_c_x10 BETWEEN -400 AND -80),
            pressed_on TEXT,
            press_temperature_c_x10 INTEGER
                CHECK (press_temperature_c_x10 IS NULL
                       OR press_temperature_c_x10 BETWEEN -400 AND -70),
            press_volume_ml INTEGER
                CHECK (press_volume_ml IS NULL OR press_volume_ml > 0),
            must_brix_centi INTEGER
                CHECK (must_brix_centi IS NULL
                       OR must_brix_centi BETWEEN 1 AND 6000),
            must_ta_centi_g_l INTEGER
                CHECK (must_ta_centi_g_l IS NULL
                       OR must_ta_centi_g_l BETWEEN 0 AND 5000),
            finished_on TEXT,
            final_abv_centi INTEGER
                CHECK (final_abv_centi IS NULL
                       OR final_abv_centi BETWEEN 1 AND 2000),
            residual_sugar_centi_g_l INTEGER
                CHECK (residual_sugar_centi_g_l IS NULL
                       OR residual_sugar_centi_g_l BETWEEN 0 AND 60000),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_icewine_lots_status
            ON icewine_lots(status, registered_on);
        CREATE TABLE icewine_readings (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES icewine_lots(id),
            read_on TEXT NOT NULL,
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN -400 AND 400),
            berry_brix_centi INTEGER
                CHECK (berry_brix_centi IS NULL
                       OR berry_brix_centi BETWEEN 0 AND 6000),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (lot_id, read_on)
        );
        """,
    ),
    (
        98,
        """
        CREATE TABLE skin_contact_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            variety_id INTEGER NOT NULL REFERENCES varieties(id),
            vessel_id INTEGER NOT NULL REFERENCES vessels(id),
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2200),
            style TEXT NOT NULL CHECK (style IN (
                'textured', 'amber', 'orange', 'extended')),
            target_days INTEGER NOT NULL
                CHECK (target_days BETWEEN 1 AND 365),
            fruit_g INTEGER NOT NULL CHECK (fruit_g > 0),
            starting_brix_centi INTEGER NOT NULL
                CHECK (starting_brix_centi BETWEEN 1 AND 4000),
            natural_claim INTEGER NOT NULL DEFAULT 0
                CHECK (natural_claim IN (0, 1)),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'macerating' CHECK (status IN (
                'macerating', 'pressed', 'finished', 'discarded')),
            pressed_on TEXT,
            press_volume_ml INTEGER
                CHECK (press_volume_ml IS NULL OR press_volume_ml > 0),
            finished_on TEXT,
            colour_a420_x100 INTEGER
                CHECK (colour_a420_x100 IS NULL
                       OR colour_a420_x100 BETWEEN 0 AND 300),
            tannin_mg_l INTEGER
                CHECK (tannin_mg_l IS NULL
                       OR tannin_mg_l BETWEEN 0 AND 5000),
            final_abv_centi INTEGER
                CHECK (final_abv_centi IS NULL
                       OR final_abv_centi BETWEEN 1 AND 2000),
            residual_sugar_centi_g_l INTEGER
                CHECK (residual_sugar_centi_g_l IS NULL
                       OR residual_sugar_centi_g_l BETWEEN 0 AND 50000),
            so2_added_mg_l INTEGER
                CHECK (so2_added_mg_l IS NULL
                       OR so2_added_mg_l BETWEEN 0 AND 300),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_skin_contact_lots_status
            ON skin_contact_lots(status, started_on);
        CREATE TABLE skin_contact_events (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES skin_contact_lots(id),
            event_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN (
                'punch_down', 'pump_over', 'reading')),
            times INTEGER NOT NULL DEFAULT 1
                CHECK (times BETWEEN 1 AND 12),
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN -100 AND 500),
            brix_centi INTEGER
                CHECK (brix_centi IS NULL
                       OR brix_centi BETWEEN 0 AND 4000),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (lot_id, event_on, kind)
        );
        """,
    ),
    (
        99,
        """
        CREATE TABLE petnat_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            variety_id INTEGER NOT NULL REFERENCES varieties(id),
            vessel_id INTEGER NOT NULL REFERENCES vessels(id),
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2200),
            style TEXT NOT NULL CHECK (style IN (
                'gentle', 'classic', 'full')),
            target_pressure_bar_x100 INTEGER NOT NULL
                CHECK (target_pressure_bar_x100 BETWEEN 1 AND 800),
            bottle_ml INTEGER NOT NULL CHECK (bottle_ml BETWEEN 100 AND 3000),
            bottle_rating_bar_x100 INTEGER NOT NULL
                CHECK (bottle_rating_bar_x100 BETWEEN 1 AND 1200),
            closure TEXT NOT NULL CHECK (closure IN (
                'crown', 'cork', 'agglomerate')),
            starting_brix_centi INTEGER NOT NULL
                CHECK (starting_brix_centi BETWEEN 1 AND 4000),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'fermenting' CHECK (status IN (
                'fermenting', 'bottled', 'disgorged', 'finished',
                'discarded')),
            bottled_on TEXT,
            bottling_sugar_centi_g_l INTEGER
                CHECK (bottling_sugar_centi_g_l IS NULL
                       OR bottling_sugar_centi_g_l BETWEEN 0 AND 10000),
            abv_at_bottling_centi INTEGER
                CHECK (abv_at_bottling_centi IS NULL
                       OR abv_at_bottling_centi BETWEEN 1 AND 2000),
            bottled_volume_ml INTEGER
                CHECK (bottled_volume_ml IS NULL OR bottled_volume_ml > 0),
            bottles_filled INTEGER
                CHECK (bottles_filled IS NULL OR bottles_filled > 0),
            disgorged_on TEXT,
            disgorge_loss_pct_x10 INTEGER
                CHECK (disgorge_loss_pct_x10 IS NULL
                       OR disgorge_loss_pct_x10 BETWEEN 0 AND 1000),
            dosage_centi_g_l INTEGER
                CHECK (dosage_centi_g_l IS NULL
                       OR dosage_centi_g_l BETWEEN 0 AND 10000),
            bottles_after_disgorge INTEGER
                CHECK (bottles_after_disgorge IS NULL
                       OR bottles_after_disgorge >= 0),
            finished_on TEXT,
            final_abv_centi INTEGER
                CHECK (final_abv_centi IS NULL
                       OR final_abv_centi BETWEEN 1 AND 2000),
            residual_sugar_centi_g_l INTEGER
                CHECK (residual_sugar_centi_g_l IS NULL
                       OR residual_sugar_centi_g_l BETWEEN 0 AND 10000),
            final_pressure_bar_x100 INTEGER
                CHECK (final_pressure_bar_x100 IS NULL
                       OR final_pressure_bar_x100 BETWEEN 0 AND 1200),
            sediment_declared INTEGER NOT NULL DEFAULT 0
                CHECK (sediment_declared IN (0, 1)),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_petnat_lots_status
            ON petnat_lots(status, started_on);
        CREATE TABLE petnat_events (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES petnat_lots(id),
            event_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN (
                'reading', 'pressure_check')),
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN -100 AND 500),
            brix_centi INTEGER
                CHECK (brix_centi IS NULL
                       OR brix_centi BETWEEN 0 AND 4000),
            pressure_bar_x100 INTEGER
                CHECK (pressure_bar_x100 IS NULL
                       OR pressure_bar_x100 BETWEEN 0 AND 1200),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (lot_id, event_on, kind)
        );
        """,
    ),
    (
        100,
        """
        CREATE TABLE flor_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            variety_id INTEGER NOT NULL REFERENCES varieties(id),
            vessel_id INTEGER NOT NULL REFERENCES vessels(id),
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2200),
            style TEXT NOT NULL CHECK (style IN (
                'fino', 'manzanilla', 'vin_jaune')),
            fill_volume_ml INTEGER NOT NULL CHECK (fill_volume_ml > 0),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'ageing' CHECK (status IN (
                'ageing', 'finished', 'discarded')),
            finished_on TEXT,
            final_volume_ml INTEGER
                CHECK (final_volume_ml IS NULL OR final_volume_ml > 0),
            final_abv_centi INTEGER
                CHECK (final_abv_centi IS NULL
                       OR final_abv_centi BETWEEN 1 AND 2000),
            final_acetaldehyde_mg_l INTEGER
                CHECK (final_acetaldehyde_mg_l IS NULL
                       OR final_acetaldehyde_mg_l BETWEEN 0 AND 2000),
            final_va_centi_g_l INTEGER
                CHECK (final_va_centi_g_l IS NULL
                       OR final_va_centi_g_l BETWEEN 0 AND 500),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_flor_lots_status ON flor_lots(status, started_on);
        CREATE TABLE flor_events (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES flor_lots(id),
            event_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('reading', 'top')),
            coverage_pct INTEGER
                CHECK (coverage_pct IS NULL
                       OR coverage_pct BETWEEN 0 AND 100),
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN -100 AND 500),
            humidity_pct INTEGER
                CHECK (humidity_pct IS NULL
                       OR humidity_pct BETWEEN 0 AND 100),
            acetaldehyde_mg_l INTEGER
                CHECK (acetaldehyde_mg_l IS NULL
                       OR acetaldehyde_mg_l BETWEEN 0 AND 2000),
            va_centi_g_l INTEGER
                CHECK (va_centi_g_l IS NULL
                       OR va_centi_g_l BETWEEN 0 AND 500),
            volume_ml INTEGER
                CHECK (volume_ml IS NULL OR volume_ml > 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (lot_id, event_on, kind)
        );
        """,
    ),
    (
        101,
        """
        CREATE TABLE botrytis_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            variety_id INTEGER NOT NULL REFERENCES varieties(id),
            vessel_id INTEGER NOT NULL REFERENCES vessels(id),
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2200),
            style TEXT NOT NULL CHECK (style IN (
                'late_harvest', 'noble_rot', 'sgn')),
            target_brix_centi INTEGER NOT NULL
                CHECK (target_brix_centi BETWEEN 1 AND 6000),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'hanging' CHECK (status IN (
                'hanging', 'pressed', 'finished', 'discarded')),
            pressed_on TEXT,
            press_brix_centi INTEGER
                CHECK (press_brix_centi IS NULL
                       OR press_brix_centi BETWEEN 1 AND 6000),
            press_volume_ml INTEGER
                CHECK (press_volume_ml IS NULL OR press_volume_ml > 0),
            finished_on TEXT,
            final_volume_ml INTEGER
                CHECK (final_volume_ml IS NULL OR final_volume_ml > 0),
            final_abv_centi INTEGER
                CHECK (final_abv_centi IS NULL
                       OR final_abv_centi BETWEEN 1 AND 2000),
            final_rs_centi_g_l INTEGER
                CHECK (final_rs_centi_g_l IS NULL
                       OR final_rs_centi_g_l BETWEEN 0 AND 40000),
            final_va_centi_g_l INTEGER
                CHECK (final_va_centi_g_l IS NULL
                       OR final_va_centi_g_l BETWEEN 0 AND 500),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_botrytis_lots_status
            ON botrytis_lots(status, started_on);
        CREATE TABLE botrytis_events (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES botrytis_lots(id),
            event_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('reading', 'pass')),
            noble_pct INTEGER
                CHECK (noble_pct IS NULL OR noble_pct BETWEEN 0 AND 100),
            grey_pct INTEGER
                CHECK (grey_pct IS NULL OR grey_pct BETWEEN 0 AND 100),
            brix_centi INTEGER
                CHECK (brix_centi IS NULL
                       OR brix_centi BETWEEN 0 AND 6000),
            humidity_pct INTEGER
                CHECK (humidity_pct IS NULL
                       OR humidity_pct BETWEEN 0 AND 100),
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN -100 AND 500),
            picked_g INTEGER
                CHECK (picked_g IS NULL OR picked_g > 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (lot_id, event_on, kind)
        );
        """,
    ),
    (
        102,
        """
        CREATE TABLE mistelle_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            variety_id INTEGER NOT NULL REFERENCES varieties(id),
            vessel_id INTEGER NOT NULL REFERENCES vessels(id),
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2200),
            style TEXT NOT NULL CHECK (style IN (
                'pineau', 'floc', 'ratafia')),
            must_volume_ml INTEGER NOT NULL CHECK (must_volume_ml > 0),
            must_brix_centi INTEGER NOT NULL
                CHECK (must_brix_centi BETWEEN 1 AND 6000),
            spirit_kind TEXT NOT NULL CHECK (spirit_kind IN (
                'cognac', 'armagnac', 'marc', 'grape_spirit')),
            spirit_volume_ml INTEGER NOT NULL
                CHECK (spirit_volume_ml > 0),
            spirit_abv_centi INTEGER NOT NULL
                CHECK (spirit_abv_centi BETWEEN 1 AND 9600),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'ageing' CHECK (status IN (
                'ageing', 'finished', 'discarded')),
            finished_on TEXT,
            final_volume_ml INTEGER
                CHECK (final_volume_ml IS NULL OR final_volume_ml > 0),
            final_abv_centi INTEGER
                CHECK (final_abv_centi IS NULL
                       OR final_abv_centi BETWEEN 1 AND 3000),
            final_rs_centi_g_l INTEGER
                CHECK (final_rs_centi_g_l IS NULL
                       OR final_rs_centi_g_l BETWEEN 0 AND 40000),
            final_va_centi_g_l INTEGER
                CHECK (final_va_centi_g_l IS NULL
                       OR final_va_centi_g_l BETWEEN 0 AND 500),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_mistelle_lots_status
            ON mistelle_lots(status, started_on);
        CREATE TABLE mistelle_events (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES mistelle_lots(id),
            event_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('reading')),
            abv_centi INTEGER
                CHECK (abv_centi IS NULL OR abv_centi BETWEEN 0 AND 3000),
            rs_centi_g_l INTEGER
                CHECK (rs_centi_g_l IS NULL
                       OR rs_centi_g_l BETWEEN 0 AND 40000),
            va_centi_g_l INTEGER
                CHECK (va_centi_g_l IS NULL
                       OR va_centi_g_l BETWEEN 0 AND 500),
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN -100 AND 500),
            volume_ml INTEGER
                CHECK (volume_ml IS NULL OR volume_ml > 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (lot_id, event_on, kind)
        );
        """,
    ),
    (
        103,
        """
        CREATE TABLE piquette_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            variety_id INTEGER NOT NULL REFERENCES varieties(id),
            vessel_id INTEGER NOT NULL REFERENCES vessels(id),
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2200),
            colour TEXT NOT NULL CHECK (colour IN (
                'red', 'white', 'rose')),
            pomace_mass_g INTEGER NOT NULL CHECK (pomace_mass_g > 0),
            water_volume_ml INTEGER NOT NULL CHECK (water_volume_ml > 0),
            must_brix_centi INTEGER NOT NULL
                CHECK (must_brix_centi BETWEEN 1 AND 3000),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'macerating' CHECK (status IN (
                'macerating', 'finished', 'discarded')),
            finished_on TEXT,
            final_volume_ml INTEGER
                CHECK (final_volume_ml IS NULL OR final_volume_ml > 0),
            final_abv_centi INTEGER
                CHECK (final_abv_centi IS NULL
                       OR final_abv_centi BETWEEN 1 AND 2000),
            final_rs_centi_g_l INTEGER
                CHECK (final_rs_centi_g_l IS NULL
                       OR final_rs_centi_g_l BETWEEN 0 AND 40000),
            final_va_centi_g_l INTEGER
                CHECK (final_va_centi_g_l IS NULL
                       OR final_va_centi_g_l BETWEEN 0 AND 500),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_piquette_lots_status
            ON piquette_lots(status, started_on);
        CREATE TABLE piquette_events (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES piquette_lots(id),
            event_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('reading')),
            brix_centi INTEGER
                CHECK (brix_centi IS NULL
                       OR brix_centi BETWEEN 0 AND 3000),
            va_centi_g_l INTEGER
                CHECK (va_centi_g_l IS NULL
                       OR va_centi_g_l BETWEEN 0 AND 500),
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN -100 AND 500),
            volume_ml INTEGER
                CHECK (volume_ml IS NULL OR volume_ml > 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (lot_id, event_on, kind)
        );
        """,
    ),
    (
        104,
        """
        CREATE TABLE verjus_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            variety_id INTEGER NOT NULL REFERENCES varieties(id),
            vessel_id INTEGER NOT NULL REFERENCES vessels(id),
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2200),
            colour TEXT NOT NULL CHECK (colour IN (
                'red', 'white', 'rose')),
            fruit_mass_g INTEGER NOT NULL CHECK (fruit_mass_g > 0),
            pressed_volume_ml INTEGER NOT NULL
                CHECK (pressed_volume_ml > 0),
            harvest_brix_centi INTEGER NOT NULL
                CHECK (harvest_brix_centi BETWEEN 1 AND 4000),
            acidity_centi_g_l INTEGER NOT NULL
                CHECK (acidity_centi_g_l BETWEEN 1 AND 4500),
            ph_centi INTEGER NOT NULL
                CHECK (ph_centi BETWEEN 1 AND 700),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'settling' CHECK (status IN (
                'settling', 'finished', 'discarded')),
            finished_on TEXT,
            final_volume_ml INTEGER
                CHECK (final_volume_ml IS NULL OR final_volume_ml > 0),
            final_acidity_centi_g_l INTEGER
                CHECK (final_acidity_centi_g_l IS NULL
                       OR final_acidity_centi_g_l BETWEEN 1 AND 4500),
            final_ph_centi INTEGER
                CHECK (final_ph_centi IS NULL
                       OR final_ph_centi BETWEEN 1 AND 700),
            final_brix_centi INTEGER
                CHECK (final_brix_centi IS NULL
                       OR final_brix_centi BETWEEN 1 AND 4000),
            final_va_centi_g_l INTEGER
                CHECK (final_va_centi_g_l IS NULL
                       OR final_va_centi_g_l BETWEEN 0 AND 500),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_verjus_lots_status
            ON verjus_lots(status, started_on);
        CREATE TABLE verjus_events (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES verjus_lots(id),
            event_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN (
                'reading', 'pasteurisation')),
            acidity_centi_g_l INTEGER
                CHECK (acidity_centi_g_l IS NULL
                       OR acidity_centi_g_l BETWEEN 0 AND 4500),
            ph_centi INTEGER
                CHECK (ph_centi IS NULL OR ph_centi BETWEEN 0 AND 700),
            brix_centi INTEGER
                CHECK (brix_centi IS NULL
                       OR brix_centi BETWEEN 0 AND 4000),
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN -100 AND 1200),
            hold_minutes INTEGER
                CHECK (hold_minutes IS NULL
                       OR hold_minutes BETWEEN 1 AND 240),
            volume_ml INTEGER
                CHECK (volume_ml IS NULL OR volume_ml > 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (lot_id, event_on, kind)
        );
        """,
    ),
    (
        105,
        """
        CREATE TABLE saba_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            variety_id INTEGER NOT NULL REFERENCES varieties(id),
            vessel_id INTEGER NOT NULL REFERENCES vessels(id),
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2200),
            colour TEXT NOT NULL CHECK (colour IN (
                'red', 'white', 'rose')),
            must_volume_ml INTEGER NOT NULL CHECK (must_volume_ml > 0),
            start_brix_centi INTEGER NOT NULL
                CHECK (start_brix_centi BETWEEN 1 AND 6000),
            target_brix_centi INTEGER NOT NULL
                CHECK (target_brix_centi BETWEEN 1 AND 9000),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'cooking' CHECK (status IN (
                'cooking', 'finished', 'discarded')),
            finished_on TEXT,
            cook_hours_x10 INTEGER
                CHECK (cook_hours_x10 IS NULL
                       OR cook_hours_x10 BETWEEN 1 AND 1000),
            final_volume_ml INTEGER
                CHECK (final_volume_ml IS NULL OR final_volume_ml > 0),
            final_brix_centi INTEGER
                CHECK (final_brix_centi IS NULL
                       OR final_brix_centi BETWEEN 1 AND 9000),
            final_va_centi_g_l INTEGER
                CHECK (final_va_centi_g_l IS NULL
                       OR final_va_centi_g_l BETWEEN 0 AND 500),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_saba_lots_status
            ON saba_lots(status, started_on);
        CREATE TABLE saba_events (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES saba_lots(id),
            event_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('reading')),
            brix_centi INTEGER
                CHECK (brix_centi IS NULL
                       OR brix_centi BETWEEN 0 AND 9000),
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN 1 AND 1200),
            volume_ml INTEGER
                CHECK (volume_ml IS NULL OR volume_ml > 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (lot_id, event_on, kind)
        );
        """,
    ),
    (
        106,
        """
        CREATE TABLE vinsanto_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            variety_id INTEGER NOT NULL REFERENCES varieties(id),
            vessel_id INTEGER NOT NULL REFERENCES vessels(id),
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2200),
            style TEXT NOT NULL CHECK (style IN (
                'bianco', 'occhio-di-pernice')),
            grape_kg_x10 INTEGER NOT NULL
                CHECK (grape_kg_x10 BETWEEN 1 AND 1000000),
            harvest_brix_centi INTEGER NOT NULL
                CHECK (harvest_brix_centi BETWEEN 1 AND 6000),
            weight_loss_pct_x10 INTEGER NOT NULL
                CHECK (weight_loss_pct_x10 BETWEEN 1 AND 900),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'drying' CHECK (status IN (
                'drying', 'ageing', 'finished', 'discarded')),
            pressed_on TEXT,
            pressed_volume_ml INTEGER
                CHECK (pressed_volume_ml IS NULL
                       OR pressed_volume_ml > 0),
            madre_pct_x10 INTEGER
                CHECK (madre_pct_x10 IS NULL
                       OR madre_pct_x10 BETWEEN 1 AND 900),
            finished_on TEXT,
            final_volume_ml INTEGER
                CHECK (final_volume_ml IS NULL OR final_volume_ml > 0),
            final_alcohol_centi INTEGER
                CHECK (final_alcohol_centi IS NULL
                       OR final_alcohol_centi BETWEEN 1 AND 2500),
            final_sugar_x10 INTEGER
                CHECK (final_sugar_x10 IS NULL
                       OR final_sugar_x10 BETWEEN 1 AND 5000),
            final_va_centi_g_l INTEGER
                CHECK (final_va_centi_g_l IS NULL
                       OR final_va_centi_g_l BETWEEN 0 AND 500),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_vinsanto_lots_status
            ON vinsanto_lots(status, started_on);
        CREATE TABLE vinsanto_events (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES vinsanto_lots(id),
            event_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('reading')),
            ullage_ml INTEGER
                CHECK (ullage_ml IS NULL OR ullage_ml >= 0),
            alcohol_centi INTEGER
                CHECK (alcohol_centi IS NULL
                       OR alcohol_centi BETWEEN 0 AND 2500),
            sugar_x10 INTEGER
                CHECK (sugar_x10 IS NULL
                       OR sugar_x10 BETWEEN 0 AND 5000),
            va_centi_g_l INTEGER
                CHECK (va_centi_g_l IS NULL
                       OR va_centi_g_l BETWEEN 0 AND 500),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (lot_id, event_on, kind)
        );
        """,
    ),
    (
        107,
        """
        CREATE TABLE amaro_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            vessel_id INTEGER NOT NULL REFERENCES vessels(id),
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2200),
            style TEXT NOT NULL CHECK (style IN (
                'aperitivo', 'digestivo', 'fernet', 'alpino')),
            base TEXT NOT NULL CHECK (base IN (
                'grape-spirit', 'neutral-spirit', 'wine-spirit',
                'grappa')),
            botanicals INTEGER NOT NULL
                CHECK (botanicals BETWEEN 1 AND 500),
            base_volume_ml INTEGER NOT NULL CHECK (base_volume_ml > 0),
            base_alcohol_centi INTEGER NOT NULL
                CHECK (base_alcohol_centi BETWEEN 1 AND 9600),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'macerating' CHECK (status IN (
                'macerating', 'resting', 'finished', 'discarded')),
            sweetened_on TEXT,
            sweetened_volume_ml INTEGER
                CHECK (sweetened_volume_ml IS NULL
                       OR sweetened_volume_ml > 0),
            sugar_x10 INTEGER
                CHECK (sugar_x10 IS NULL
                       OR sugar_x10 BETWEEN 0 AND 6000),
            finished_on TEXT,
            final_volume_ml INTEGER
                CHECK (final_volume_ml IS NULL OR final_volume_ml > 0),
            final_alcohol_centi INTEGER
                CHECK (final_alcohol_centi IS NULL
                       OR final_alcohol_centi BETWEEN 1 AND 9600),
            final_sugar_x10 INTEGER
                CHECK (final_sugar_x10 IS NULL
                       OR final_sugar_x10 BETWEEN 0 AND 6000),
            final_bitterness_x10 INTEGER
                CHECK (final_bitterness_x10 IS NULL
                       OR final_bitterness_x10 BETWEEN 1 AND 2000),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_amaro_lots_status
            ON amaro_lots(status, started_on);
        CREATE TABLE amaro_events (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES amaro_lots(id),
            event_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('reading')),
            bitterness_x10 INTEGER
                CHECK (bitterness_x10 IS NULL
                       OR bitterness_x10 BETWEEN 0 AND 2000),
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN 0 AND 600),
            colour INTEGER
                CHECK (colour IS NULL OR colour BETWEEN 1 AND 10),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (lot_id, event_on, kind)
        );
        """,
    ),
    (
        108,
        """
        CREATE TABLE madeira_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            vessel_id INTEGER NOT NULL REFERENCES vessels(id),
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2200),
            style TEXT NOT NULL CHECK (style IN (
                'sercial', 'verdelho', 'boal', 'malvasia')),
            route TEXT NOT NULL CHECK (route IN (
                'estufagem', 'canteiro')),
            must_volume_ml INTEGER NOT NULL CHECK (must_volume_ml > 0),
            initial_sugar_x10 INTEGER NOT NULL
                CHECK (initial_sugar_x10 BETWEEN 1500 AND 3200),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'fermenting' CHECK (status IN (
                'fermenting', 'fortified', 'heating', 'ageing',
                'finished', 'discarded')),
            fortified_on TEXT,
            wine_volume_ml INTEGER
                CHECK (wine_volume_ml IS NULL OR wine_volume_ml > 0),
            wine_alcohol_centi INTEGER
                CHECK (wine_alcohol_centi IS NULL
                       OR wine_alcohol_centi BETWEEN 1 AND 2000),
            residual_sugar_x10 INTEGER
                CHECK (residual_sugar_x10 IS NULL
                       OR residual_sugar_x10 BETWEEN 0 AND 3200),
            spirit_volume_ml INTEGER
                CHECK (spirit_volume_ml IS NULL OR spirit_volume_ml > 0),
            spirit_alcohol_centi INTEGER
                CHECK (spirit_alcohol_centi IS NULL
                       OR spirit_alcohol_centi BETWEEN 7000 AND 9600),
            fortified_volume_ml INTEGER
                CHECK (fortified_volume_ml IS NULL
                       OR fortified_volume_ml > 0),
            heating_on TEXT,
            heating_temperature_c_x10 INTEGER
                CHECK (heating_temperature_c_x10 IS NULL
                       OR heating_temperature_c_x10 BETWEEN 450 AND 500),
            ageing_on TEXT,
            finished_on TEXT,
            final_volume_ml INTEGER
                CHECK (final_volume_ml IS NULL OR final_volume_ml > 0),
            final_alcohol_centi INTEGER
                CHECK (final_alcohol_centi IS NULL
                       OR final_alcohol_centi BETWEEN 1 AND 3000),
            final_sugar_x10 INTEGER
                CHECK (final_sugar_x10 IS NULL
                       OR final_sugar_x10 BETWEEN 0 AND 3200),
            final_va_centi_g_l INTEGER
                CHECK (final_va_centi_g_l IS NULL
                       OR final_va_centi_g_l BETWEEN 0 AND 500),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_madeira_lots_status
            ON madeira_lots(status, started_on);
        CREATE TABLE madeira_events (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES madeira_lots(id),
            event_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('reading')),
            phase TEXT NOT NULL CHECK (phase IN (
                'fermenting', 'heating', 'ageing')),
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN 0 AND 700),
            sugar_x10 INTEGER
                CHECK (sugar_x10 IS NULL
                       OR sugar_x10 BETWEEN 0 AND 3200),
            va_centi_g_l INTEGER
                CHECK (va_centi_g_l IS NULL
                       OR va_centi_g_l BETWEEN 0 AND 500),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (lot_id, event_on, kind)
        );
        """,
    ),
    (
        109,
        """
        CREATE TABLE coldsoak_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            vessel_id INTEGER NOT NULL REFERENCES vessels(id),
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2200),
            purpose TEXT NOT NULL CHECK (purpose IN (
                'colour', 'aroma', 'texture')),
            must_volume_ml INTEGER NOT NULL CHECK (must_volume_ml > 0),
            initial_temperature_c_x10 INTEGER NOT NULL
                CHECK (initial_temperature_c_x10 BETWEEN 40 AND 120),
            free_so2_x10 INTEGER NOT NULL
                CHECK (free_so2_x10 BETWEEN 200 AND 600),
            ph_x100 INTEGER NOT NULL CHECK (ph_x100 BETWEEN 300 AND 400),
            initial_brix_x10 INTEGER NOT NULL
                CHECK (initial_brix_x10 BETWEEN 150 AND 320),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'soaking' CHECK (status IN (
                'soaking', 'inoculated', 'finished', 'discarded')),
            inoculated_on TEXT,
            inoculation_temperature_c_x10 INTEGER
                CHECK (inoculation_temperature_c_x10 IS NULL
                       OR inoculation_temperature_c_x10
                          BETWEEN 160 AND 240),
            yeast TEXT CHECK (yeast IS NULL OR yeast IN (
                'rc212', 'd254', 'ec1118', 'qa23', 'bm45')),
            finished_on TEXT,
            final_volume_ml INTEGER
                CHECK (final_volume_ml IS NULL OR final_volume_ml > 0),
            final_brix_x10 INTEGER
                CHECK (final_brix_x10 IS NULL
                       OR final_brix_x10 BETWEEN 0 AND 320),
            final_va_centi_g_l INTEGER
                CHECK (final_va_centi_g_l IS NULL
                       OR final_va_centi_g_l BETWEEN 0 AND 500),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_coldsoak_lots_status
            ON coldsoak_lots(status, started_on);
        CREATE TABLE coldsoak_events (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES coldsoak_lots(id),
            event_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('reading')),
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN 0 AND 400),
            anthocyanin_x10 INTEGER
                CHECK (anthocyanin_x10 IS NULL
                       OR anthocyanin_x10 BETWEEN 0 AND 20000),
            va_centi_g_l INTEGER
                CHECK (va_centi_g_l IS NULL
                       OR va_centi_g_l BETWEEN 0 AND 500),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (lot_id, event_on, kind)
        );
        """,
    ),
    (
        110,
        """
        CREATE TABLE mead_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            vessel_id INTEGER NOT NULL REFERENCES vessels(id),
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2200),
            style TEXT NOT NULL CHECK (style IN (
                'dry', 'semi-sweet', 'sweet')),
            kind TEXT NOT NULL CHECK (kind IN (
                'traditional', 'melomel', 'metheglin', 'braggot',
                'cyser')),
            honey TEXT NOT NULL CHECK (honey IN (
                'wildflower', 'orange-blossom', 'acacia', 'buckwheat',
                'heather')),
            yeast TEXT NOT NULL CHECK (yeast IN (
                'ec1118', 'k1v1116', 'd47', '71b')),
            honey_kg_x10 INTEGER NOT NULL CHECK (honey_kg_x10 > 0),
            water_ml INTEGER NOT NULL CHECK (water_ml > 0),
            must_volume_ml INTEGER NOT NULL CHECK (must_volume_ml > 0),
            sugar_x10 INTEGER NOT NULL CHECK (sugar_x10 > 0),
            potential_alcohol_centi INTEGER NOT NULL
                CHECK (potential_alcohol_centi BETWEEN 1 AND 3000),
            required_yan_mg_l INTEGER NOT NULL
                CHECK (required_yan_mg_l > 0),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'fermenting' CHECK (status IN (
                'fermenting', 'ageing', 'finished', 'discarded')),
            ageing_on TEXT,
            backsweetened_on TEXT,
            backsweeten_honey_kg_x10 INTEGER
                CHECK (backsweeten_honey_kg_x10 IS NULL
                       OR backsweeten_honey_kg_x10 > 0),
            backsweetened_volume_ml INTEGER
                CHECK (backsweetened_volume_ml IS NULL
                       OR backsweetened_volume_ml > 0),
            backsweetened_sugar_x10 INTEGER
                CHECK (backsweetened_sugar_x10 IS NULL
                       OR backsweetened_sugar_x10 BETWEEN 0 AND 6000),
            stabiliser TEXT CHECK (stabiliser IS NULL OR stabiliser IN (
                'sorbate', 'sterile-filter', 'pasteurised')),
            finished_on TEXT,
            final_volume_ml INTEGER
                CHECK (final_volume_ml IS NULL OR final_volume_ml > 0),
            final_alcohol_centi INTEGER
                CHECK (final_alcohol_centi IS NULL
                       OR final_alcohol_centi BETWEEN 1 AND 2500),
            final_sugar_x10 INTEGER
                CHECK (final_sugar_x10 IS NULL
                       OR final_sugar_x10 BETWEEN 0 AND 6000),
            final_va_centi_g_l INTEGER
                CHECK (final_va_centi_g_l IS NULL
                       OR final_va_centi_g_l BETWEEN 0 AND 500),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_mead_lots_status
            ON mead_lots(status, started_on);
        CREATE TABLE mead_events (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES mead_lots(id),
            event_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('reading', 'nutrient')),
            nutrient TEXT CHECK (nutrient IS NULL OR nutrient IN (
                'dap', 'fermaid-k', 'fermaid-o')),
            nutrient_g_x10 INTEGER
                CHECK (nutrient_g_x10 IS NULL OR nutrient_g_x10 > 0),
            brix_x10 INTEGER
                CHECK (brix_x10 IS NULL OR brix_x10 BETWEEN 0 AND 400),
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN 0 AND 400),
            ph_x100 INTEGER
                CHECK (ph_x100 IS NULL OR ph_x100 BETWEEN 200 AND 600),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (lot_id, event_on, kind)
        );
        """,
    ),
    (
        111,
        """
        CREATE TABLE cider_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            vessel_id INTEGER NOT NULL REFERENCES vessels(id),
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2200),
            fruit TEXT NOT NULL CHECK (fruit IN (
                'apple', 'perry', 'mixed')),
            fruit_class TEXT NOT NULL CHECK (fruit_class IN (
                'bittersweet', 'bittersharp', 'sharp', 'sweet')),
            style TEXT NOT NULL CHECK (style IN (
                'dry', 'medium', 'sweet')),
            carbonation TEXT NOT NULL CHECK (carbonation IN (
                'still', 'petillant', 'sparkling')),
            juice_volume_ml INTEGER NOT NULL CHECK (juice_volume_ml > 0),
            brix_x10 INTEGER NOT NULL CHECK (brix_x10 BETWEEN 1 AND 300),
            ph_x100 INTEGER NOT NULL CHECK (ph_x100 BETWEEN 250 AND 450),
            ta_x10 INTEGER NOT NULL CHECK (ta_x10 BETWEEN 1 AND 200),
            tannin_x100 INTEGER NOT NULL
                CHECK (tannin_x100 BETWEEN 0 AND 600),
            sugar_x10 INTEGER NOT NULL CHECK (sugar_x10 > 0),
            potential_alcohol_centi INTEGER NOT NULL
                CHECK (potential_alcohol_centi BETWEEN 1 AND 2000),
            chaptalised_centi INTEGER NOT NULL DEFAULT 0
                CHECK (chaptalised_centi >= 0),
            chaptalise_volume_ml INTEGER NOT NULL DEFAULT 0
                CHECK (chaptalise_volume_ml >= 0),
            pressed_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'fermenting' CHECK (status IN (
                'fermenting', 'ageing', 'finished', 'discarded')),
            keeved_on TEXT,
            keeve_cacl2_g_x10 INTEGER
                CHECK (keeve_cacl2_g_x10 IS NULL OR keeve_cacl2_g_x10 > 0),
            keeve_pme_ml INTEGER
                CHECK (keeve_pme_ml IS NULL OR keeve_pme_ml > 0),
            keeved_residual_x10 INTEGER
                CHECK (keeved_residual_x10 IS NULL
                       OR keeved_residual_x10 BETWEEN 0 AND 1000),
            ageing_on TEXT,
            mlf_on TEXT,
            mlf_malic_before_x10 INTEGER
                CHECK (mlf_malic_before_x10 IS NULL
                       OR mlf_malic_before_x10 > 0),
            mlf_malic_after_x10 INTEGER
                CHECK (mlf_malic_after_x10 IS NULL
                       OR mlf_malic_after_x10 >= 0),
            mlf_predicted_ta_x10 INTEGER
                CHECK (mlf_predicted_ta_x10 IS NULL
                       OR mlf_predicted_ta_x10 > 0),
            backsweetened_on TEXT,
            backsweeten_concentrate_kg_x10 INTEGER
                CHECK (backsweeten_concentrate_kg_x10 IS NULL
                       OR backsweeten_concentrate_kg_x10 > 0),
            backsweetened_volume_ml INTEGER
                CHECK (backsweetened_volume_ml IS NULL
                       OR backsweetened_volume_ml > 0),
            backsweetened_sugar_x10 INTEGER
                CHECK (backsweetened_sugar_x10 IS NULL
                       OR backsweetened_sugar_x10 BETWEEN 0 AND 1000),
            stabiliser TEXT CHECK (stabiliser IS NULL OR stabiliser IN (
                'sorbate', 'sterile-filter', 'pasteurised')),
            carbonated_on TEXT,
            carbonate_method TEXT CHECK (carbonate_method IS NULL
                OR carbonate_method IN ('bottle-conditioned', 'force')),
            carbonate_vol_x10 INTEGER
                CHECK (carbonate_vol_x10 IS NULL
                       OR carbonate_vol_x10 BETWEEN 1 AND 60),
            priming_sugar_g INTEGER
                CHECK (priming_sugar_g IS NULL OR priming_sugar_g >= 0),
            finished_on TEXT,
            final_volume_ml INTEGER
                CHECK (final_volume_ml IS NULL OR final_volume_ml > 0),
            final_alcohol_centi INTEGER
                CHECK (final_alcohol_centi IS NULL
                       OR final_alcohol_centi BETWEEN 1 AND 1500),
            final_sugar_x10 INTEGER
                CHECK (final_sugar_x10 IS NULL
                       OR final_sugar_x10 BETWEEN 0 AND 1000),
            final_ta_x10 INTEGER
                CHECK (final_ta_x10 IS NULL
                       OR final_ta_x10 BETWEEN 1 AND 200),
            final_va_centi_g_l INTEGER
                CHECK (final_va_centi_g_l IS NULL
                       OR final_va_centi_g_l BETWEEN 0 AND 500),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_cider_lots_status
            ON cider_lots(status, pressed_on);
        CREATE TABLE cider_events (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES cider_lots(id),
            event_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('reading', 'chaptalise')),
            sugar_kg_x10 INTEGER
                CHECK (sugar_kg_x10 IS NULL OR sugar_kg_x10 > 0),
            brix_x10 INTEGER
                CHECK (brix_x10 IS NULL OR brix_x10 BETWEEN 0 AND 300),
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN 0 AND 400),
            ph_x100 INTEGER
                CHECK (ph_x100 IS NULL OR ph_x100 BETWEEN 250 AND 450),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (lot_id, event_on, kind)
        );
        """,
    ),
    (
        112,
        """
        CREATE TABLE sake_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            vessel_id INTEGER NOT NULL REFERENCES vessels(id),
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2200),
            grade TEXT NOT NULL CHECK (grade IN (
                'daiginjo', 'ginjo', 'honjozo', 'junmai', 'futsu')),
            style TEXT NOT NULL CHECK (style IN (
                'dry', 'balanced', 'sweet')),
            seimaibuai_pct INTEGER NOT NULL
                CHECK (seimaibuai_pct BETWEEN 20 AND 100),
            rice_kg_x10 INTEGER NOT NULL CHECK (rice_kg_x10 > 0),
            koji_rice_kg_x10 INTEGER NOT NULL
                CHECK (koji_rice_kg_x10 > 0),
            moto_rice_kg_x10 INTEGER NOT NULL
                CHECK (moto_rice_kg_x10 > 0),
            water_ml INTEGER NOT NULL CHECK (water_ml > 0),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'building' CHECK (status IN (
                'building', 'fermenting', 'pressed', 'finished',
                'discarded')),
            pressed_on TEXT,
            press_method TEXT CHECK (press_method IS NULL OR press_method IN (
                'fune', 'yabuta', 'centrifuge')),
            pressed_volume_ml INTEGER
                CHECK (pressed_volume_ml IS NULL OR pressed_volume_ml > 0),
            kasu_kg_x10 INTEGER
                CHECK (kasu_kg_x10 IS NULL OR kasu_kg_x10 > 0),
            genshu_alcohol_centi INTEGER
                CHECK (genshu_alcohol_centi IS NULL
                       OR genshu_alcohol_centi BETWEEN 1 AND 2500),
            added_alcohol_ml INTEGER
                CHECK (added_alcohol_ml IS NULL OR added_alcohol_ml > 0),
            diluted_on TEXT,
            dilution_water_ml INTEGER
                CHECK (dilution_water_ml IS NULL OR dilution_water_ml > 0),
            diluted_volume_ml INTEGER
                CHECK (diluted_volume_ml IS NULL OR diluted_volume_ml > 0),
            finished_on TEXT,
            pasteurisation TEXT CHECK (pasteurisation IS NULL
                OR pasteurisation IN (
                    'nama', 'hi-ire-once', 'hi-ire-twice')),
            final_volume_ml INTEGER
                CHECK (final_volume_ml IS NULL OR final_volume_ml > 0),
            final_alcohol_centi INTEGER
                CHECK (final_alcohol_centi IS NULL
                       OR final_alcohol_centi BETWEEN 1 AND 2500),
            final_smv_x10 INTEGER
                CHECK (final_smv_x10 IS NULL
                       OR final_smv_x10 BETWEEN -100 AND 100),
            final_acidity_x10 INTEGER
                CHECK (final_acidity_x10 IS NULL
                       OR final_acidity_x10 BETWEEN 1 AND 50),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_sake_lots_status
            ON sake_lots(status, started_on);
        CREATE TABLE sake_events (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES sake_lots(id),
            event_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('addition', 'reading')),
            stage TEXT CHECK (stage IS NULL OR stage IN (
                'hatsuzoe', 'nakazoe', 'tomezoe')),
            rice_kg_x10 INTEGER
                CHECK (rice_kg_x10 IS NULL OR rice_kg_x10 > 0),
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN 0 AND 400),
            baume_x10 INTEGER
                CHECK (baume_x10 IS NULL OR baume_x10 BETWEEN 0 AND 200),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (lot_id, event_on, kind)
        );
        """,
    ),
    (
        113,
        """
        CREATE TABLE dealcohol_runs (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            method TEXT NOT NULL CHECK (method IN (
                'reverse_osmosis', 'vacuum_distillation',
                'spinning_cone')),
            claim TEXT NOT NULL CHECK (claim IN (
                'alcohol_free', 'low_alcohol', 'reduced_alcohol',
                'partial')),
            source_abv_centi INTEGER NOT NULL
                CHECK (source_abv_centi BETWEEN 500 AND 2000),
            target_abv_centi INTEGER NOT NULL
                CHECK (target_abv_centi BETWEEN 0 AND 2000),
            input_ml INTEGER NOT NULL CHECK (input_ml > 0),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'running' CHECK (status IN (
                'running', 'finished', 'discarded')),
            finished_on TEXT,
            achieved_abv_centi INTEGER
                CHECK (achieved_abv_centi IS NULL
                       OR achieved_abv_centi BETWEEN 0 AND 2000),
            label_abv_centi INTEGER
                CHECK (label_abv_centi IS NULL
                       OR label_abv_centi BETWEEN 0 AND 2000),
            final_ml INTEGER
                CHECK (final_ml IS NULL OR final_ml > 0),
            permeate_disposition TEXT
                CHECK (permeate_disposition IS NULL
                       OR permeate_disposition IN (
                           'distilled', 'blended_back', 'discarded')),
            aroma_recovery_pct INTEGER
                CHECK (aroma_recovery_pct IS NULL
                       OR aroma_recovery_pct BETWEEN 0 AND 100),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (target_abv_centi < source_abv_centi)
        );
        CREATE INDEX idx_dealcohol_runs_status
            ON dealcohol_runs(status, started_on);
        CREATE TABLE dealcohol_passes (
            id INTEGER PRIMARY KEY,
            run_id INTEGER NOT NULL REFERENCES dealcohol_runs(id),
            pass_no INTEGER NOT NULL CHECK (pass_no >= 1),
            pass_on TEXT NOT NULL,
            abv_after_centi INTEGER NOT NULL
                CHECK (abv_after_centi BETWEEN 0 AND 2000),
            volume_after_ml INTEGER NOT NULL
                CHECK (volume_after_ml > 0),
            stream_ml INTEGER NOT NULL CHECK (stream_ml >= 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (run_id, pass_no)
        );
        """,
    ),
    (
        114,
        """
        CREATE TABLE kombucha_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            vessel_id INTEGER NOT NULL REFERENCES vessels(id),
            tea TEXT NOT NULL CHECK (tea IN (
                'black', 'green', 'oolong', 'white', 'mixed')),
            claim TEXT NOT NULL CHECK (claim IN ('soft', 'hard')),
            style TEXT NOT NULL CHECK (style IN (
                'dry', 'balanced', 'sweet')),
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            sugar_g_l_x10 INTEGER NOT NULL
                CHECK (sugar_g_l_x10 BETWEEN 500 AND 900),
            tea_g_l_x10 INTEGER NOT NULL
                CHECK (tea_g_l_x10 BETWEEN 40 AND 100),
            starter_volume_ml INTEGER NOT NULL
                CHECK (starter_volume_ml > 0),
            starter_ph_x100 INTEGER NOT NULL
                CHECK (starter_ph_x100 BETWEEN 200 AND 350),
            initial_ph_x100 INTEGER NOT NULL
                CHECK (initial_ph_x100 BETWEEN 340 AND 420),
            scoby_generation INTEGER NOT NULL
                CHECK (scoby_generation BETWEEN 1 AND 50),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'brewing' CHECK (status IN (
                'brewing', 'flavouring', 'conditioning', 'finished',
                'discarded')),
            flavoured_on TEXT,
            flavour_kind TEXT CHECK (flavour_kind IS NULL
                OR flavour_kind IN (
                    'fruit', 'herb', 'spice', 'ginger', 'hops',
                    'plain')),
            flavour_name TEXT NOT NULL DEFAULT '',
            flavour_volume_ml INTEGER
                CHECK (flavour_volume_ml IS NULL
                       OR flavour_volume_ml >= 0),
            flavour_sugar_g_l_x10 INTEGER
                CHECK (flavour_sugar_g_l_x10 IS NULL
                       OR flavour_sugar_g_l_x10 BETWEEN 0 AND 1000),
            pellicle TEXT CHECK (pellicle IS NULL OR pellicle IN (
                'retained', 'hotel', 'discarded')),
            blended_volume_ml INTEGER
                CHECK (blended_volume_ml IS NULL
                       OR blended_volume_ml > 0),
            blended_sugar_g_l_x10 INTEGER
                CHECK (blended_sugar_g_l_x10 IS NULL
                       OR blended_sugar_g_l_x10 BETWEEN 0 AND 1000),
            stabiliser TEXT CHECK (stabiliser IS NULL
                OR stabiliser IN (
                    'pasteurised', 'sterile-filtered', 'sorbate')),
            stabilised_on TEXT,
            pasteurisation_temp_c_x10 INTEGER
                CHECK (pasteurisation_temp_c_x10 IS NULL
                       OR pasteurisation_temp_c_x10
                          BETWEEN 500 AND 900),
            pasteurisation_minutes INTEGER
                CHECK (pasteurisation_minutes IS NULL
                       OR pasteurisation_minutes BETWEEN 1 AND 240),
            pasteurisation_units_x10 INTEGER
                CHECK (pasteurisation_units_x10 IS NULL
                       OR pasteurisation_units_x10 >= 300),
            filter_pore_micron_x100 INTEGER
                CHECK (filter_pore_micron_x100 IS NULL
                       OR filter_pore_micron_x100 BETWEEN 1 AND 45),
            sorbate_mg_l INTEGER
                CHECK (sorbate_mg_l IS NULL
                       OR sorbate_mg_l BETWEEN 1 AND 200),
            conditioned_on TEXT,
            package TEXT CHECK (package IS NULL OR package IN (
                'glass-bottle', 'can', 'keg')),
            carbonation_method TEXT
                CHECK (carbonation_method IS NULL
                       OR carbonation_method IN ('natural', 'force')),
            carbonation TEXT CHECK (carbonation IS NULL
                OR carbonation IN (
                    'still', 'petillant', 'sparkling')),
            priming_sugar_g_l_x10 INTEGER
                CHECK (priming_sugar_g_l_x10 IS NULL
                       OR priming_sugar_g_l_x10 BETWEEN 0 AND 120),
            target_co2_vol_x100 INTEGER
                CHECK (target_co2_vol_x100 IS NULL
                       OR target_co2_vol_x100 BETWEEN 0 AND 450),
            predicted_co2_vol_x100 INTEGER
                CHECK (predicted_co2_vol_x100 IS NULL
                       OR predicted_co2_vol_x100 BETWEEN 0 AND 400),
            predicted_alcohol_centi INTEGER
                CHECK (predicted_alcohol_centi IS NULL
                       OR predicted_alcohol_centi BETWEEN 0 AND 800),
            conditioned_volume_ml INTEGER
                CHECK (conditioned_volume_ml IS NULL
                       OR conditioned_volume_ml > 0),
            finished_on TEXT,
            storage TEXT CHECK (storage IS NULL OR storage IN (
                'refrigerated', 'ambient')),
            final_volume_ml INTEGER
                CHECK (final_volume_ml IS NULL OR final_volume_ml > 0),
            final_ph_x100 INTEGER
                CHECK (final_ph_x100 IS NULL
                       OR final_ph_x100 BETWEEN 200 AND 350),
            final_ta_g_l_x10 INTEGER
                CHECK (final_ta_g_l_x10 IS NULL
                       OR final_ta_g_l_x10 BETWEEN 0 AND 200),
            final_sugar_g_l_x10 INTEGER
                CHECK (final_sugar_g_l_x10 IS NULL
                       OR final_sugar_g_l_x10 BETWEEN 0 AND 1000),
            final_alcohol_centi INTEGER
                CHECK (final_alcohol_centi IS NULL
                       OR final_alcohol_centi BETWEEN 0 AND 800),
            final_co2_vol_x100 INTEGER
                CHECK (final_co2_vol_x100 IS NULL
                       OR final_co2_vol_x100 BETWEEN 0 AND 400),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_kombucha_lots_status
            ON kombucha_lots(status, started_on);
        CREATE TABLE kombucha_events (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES kombucha_lots(id),
            event_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('reading')),
            ph_x100 INTEGER NOT NULL
                CHECK (ph_x100 BETWEEN 200 AND 600),
            ta_g_l_x10 INTEGER NOT NULL
                CHECK (ta_g_l_x10 BETWEEN 0 AND 200),
            residual_sugar_g_l_x10 INTEGER NOT NULL
                CHECK (residual_sugar_g_l_x10 BETWEEN 0 AND 1000),
            alcohol_centi INTEGER
                CHECK (alcohol_centi IS NULL
                       OR alcohol_centi BETWEEN 0 AND 1000),
            temperature_c_x10 INTEGER NOT NULL
                CHECK (temperature_c_x10 BETWEEN 0 AND 400),
            override_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (lot_id, event_on, kind)
        );
        """,
    ),
    (
        115,
        """
        CREATE TABLE grant_applications (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            programme TEXT NOT NULL CHECK (programme IN (
                'restructuring', 'sustainability', 'export-promotion',
                'innovation', 'rural-development')),
            funder TEXT NOT NULL,
            title TEXT NOT NULL,
            rate_deci_pct INTEGER NOT NULL
                CHECK (rate_deci_pct BETWEEN 1 AND 700),
            requested_cents INTEGER NOT NULL
                CHECK (requested_cents > 0),
            deadline TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN (
                'draft', 'submitted', 'approved', 'rejected',
                'claiming', 'closed', 'withdrawn', 'clawback')),
            submitted_on TEXT,
            decided_on TEXT,
            decision_reason TEXT,
            approved_cents INTEGER
                CHECK (approved_cents IS NULL OR approved_cents > 0),
            complete_by TEXT,
            closed_on TEXT,
            retention_years INTEGER NOT NULL
                CHECK (retention_years BETWEEN 1 AND 10),
            retention_until TEXT,
            clawback_cents INTEGER
                CHECK (clawback_cents IS NULL OR clawback_cents > 0),
            override_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_grant_applications_status
            ON grant_applications(status, deadline);
        CREATE TABLE grant_budget_lines (
            id INTEGER PRIMARY KEY,
            grant_id INTEGER NOT NULL
                REFERENCES grant_applications(id),
            category TEXT NOT NULL CHECK (category IN (
                'planting', 'equipment', 'construction', 'labour',
                'consultancy', 'marketing', 'training',
                'certification')),
            planned_cents INTEGER NOT NULL CHECK (planned_cents > 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (grant_id, category)
        );
        CREATE TABLE grant_spend (
            id INTEGER PRIMARY KEY,
            grant_id INTEGER NOT NULL
                REFERENCES grant_applications(id),
            category TEXT NOT NULL CHECK (category IN (
                'planting', 'equipment', 'construction', 'labour',
                'consultancy', 'marketing', 'training',
                'certification')),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            spent_on TEXT NOT NULL,
            invoice_ref TEXT NOT NULL,
            supplier TEXT NOT NULL DEFAULT '',
            eligible INTEGER NOT NULL DEFAULT 1
                CHECK (eligible IN (0, 1)),
            override_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (grant_id, invoice_ref)
        );
        CREATE TABLE grant_claims (
            id INTEGER PRIMARY KEY,
            grant_id INTEGER NOT NULL
                REFERENCES grant_applications(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            claimed_on TEXT NOT NULL,
            final INTEGER NOT NULL DEFAULT 0 CHECK (final IN (0, 1)),
            progress_note TEXT NOT NULL,
            paid_cents INTEGER
                CHECK (paid_cents IS NULL OR paid_cents > 0),
            paid_on TEXT,
            override_reason TEXT,
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        116,
        """
        CREATE TABLE coldchain_shipments (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            wine_class TEXT NOT NULL CHECK (wine_class IN (
                'fine-red', 'white-aromatic', 'sparkling',
                'fortified', 'bulk')),
            carrier TEXT NOT NULL,
            origin TEXT NOT NULL,
            destination TEXT NOT NULL,
            cases INTEGER NOT NULL CHECK (cases > 0),
            logger_id TEXT NOT NULL,
            interval_minutes INTEGER NOT NULL
                CHECK (interval_minutes BETWEEN 5 AND 240),
            declared_value_cents INTEGER NOT NULL
                CHECK (declared_value_cents > 0),
            departed_on TEXT NOT NULL,
            eta_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'in-transit' CHECK (status IN (
                'in-transit', 'arrived', 'accepted', 'quarantined',
                'rejected', 'claimed', 'closed')),
            arrived_on TEXT,
            decided_on TEXT,
            recheck_on TEXT,
            decision_reason TEXT,
            claim_cents INTEGER
                CHECK (claim_cents IS NULL OR claim_cents > 0),
            claimed_on TEXT,
            settled_cents INTEGER
                CHECK (settled_cents IS NULL OR settled_cents >= 0),
            settled_on TEXT,
            override_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_coldchain_shipments_status
            ON coldchain_shipments(status, eta_on);
        CREATE TABLE coldchain_readings (
            id INTEGER PRIMARY KEY,
            shipment_id INTEGER NOT NULL
                REFERENCES coldchain_shipments(id),
            recorded_at TEXT NOT NULL,
            temp_c_x10 INTEGER NOT NULL
                CHECK (temp_c_x10 BETWEEN -300 AND 600),
            humidity_pct INTEGER
                CHECK (humidity_pct IS NULL
                       OR humidity_pct BETWEEN 0 AND 100),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (shipment_id, recorded_at)
        );
        """,
    ),
    (
        117,
        """
        CREATE TABLE closure_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            kind TEXT NOT NULL CHECK (kind IN (
                'natural-cork', 'technical-cork', 'synthetic',
                'screwcap', 'glass-stopper', 'crown-cap')),
            supplier TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            used INTEGER NOT NULL DEFAULT 0 CHECK (used >= 0),
            unit_cost_cents INTEGER NOT NULL
                CHECK (unit_cost_cents > 0),
            received_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'quarantined'
                CHECK (status IN (
                'quarantined', 'accepted', 'rejected', 'depleted',
                'recalled', 'closed')),
            decided_on TEXT,
            recalled_on TEXT,
            decision_reason TEXT,
            claim_cents INTEGER
                CHECK (claim_cents IS NULL OR claim_cents > 0),
            claimed_on TEXT,
            settled_cents INTEGER
                CHECK (settled_cents IS NULL OR settled_cents >= 0),
            settled_on TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_closure_lots_status
            ON closure_lots(status, received_on);
        CREATE TABLE closure_inspections (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES closure_lots(id),
            inspected_on TEXT NOT NULL,
            sampled INTEGER NOT NULL CHECK (sampled > 0),
            critical_defects INTEGER NOT NULL
                CHECK (critical_defects >= 0),
            major_defects INTEGER NOT NULL
                CHECK (major_defects >= 0),
            minor_defects INTEGER NOT NULL
                CHECK (minor_defects >= 0),
            tca_ppt_x10 INTEGER
                CHECK (tca_ppt_x10 IS NULL OR tca_ppt_x10 >= 0),
            moisture_pct_x10 INTEGER
                CHECK (moisture_pct_x10 IS NULL
                       OR moisture_pct_x10 >= 0),
            torque_cnm INTEGER
                CHECK (torque_cnm IS NULL OR torque_cnm >= 0),
            verdict TEXT NOT NULL
                CHECK (verdict IN ('accepted', 'rejected')),
            failures TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE closure_draws (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES closure_lots(id),
            drawn_on TEXT NOT NULL,
            count INTEGER NOT NULL CHECK (count > 0),
            bottling_ref TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        118,
        """
        CREATE TABLE deposit_schemes (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            market TEXT NOT NULL,
            operator TEXT NOT NULL,
            material TEXT NOT NULL CHECK (material IN (
                'glass', 'pet', 'can', 'carton')),
            deposit_cents INTEGER NOT NULL
                CHECK (deposit_cents BETWEEN 5 AND 50),
            target_rate_deci_pct INTEGER NOT NULL
                CHECK (target_rate_deci_pct BETWEEN 1 AND 1000),
            handling_fee_cents INTEGER NOT NULL
                CHECK (handling_fee_cents >= 0),
            admin_fee_cents INTEGER NOT NULL
                CHECK (admin_fee_cents >= 0),
            opened_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN (
                'active', 'suspended', 'closed')),
            closed_on TEXT,
            decision_reason TEXT,
            override_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_deposit_schemes_status
            ON deposit_schemes(status, market);
        CREATE TABLE deposit_movements (
            id INTEGER PRIMARY KEY,
            scheme_id INTEGER NOT NULL
                REFERENCES deposit_schemes(id),
            kind TEXT NOT NULL
                CHECK (kind IN ('placed', 'returned')),
            containers INTEGER NOT NULL CHECK (containers > 0),
            moved_on TEXT NOT NULL,
            reference TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE deposit_settlements (
            id INTEGER PRIMARY KEY,
            scheme_id INTEGER NOT NULL
                REFERENCES deposit_schemes(id),
            settled_on TEXT NOT NULL,
            placed INTEGER NOT NULL CHECK (placed >= 0),
            returned INTEGER NOT NULL CHECK (returned >= 0),
            surrendered_cents INTEGER NOT NULL
                CHECK (surrendered_cents >= 0),
            net_cents INTEGER NOT NULL,
            reference TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        119,
        """
        CREATE TABLE pallet_contracts (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            supplier TEXT NOT NULL,
            pallet_type TEXT NOT NULL CHECK (pallet_type IN (
                'euro', 'standard', 'block', 'presswood', 'plastic')),
            hire_rate_cents INTEGER NOT NULL
                CHECK (hire_rate_cents > 0),
            issue_fee_cents INTEGER NOT NULL
                CHECK (issue_fee_cents >= 0),
            loss_charge_cents INTEGER NOT NULL
                CHECK (loss_charge_cents >= 0),
            damage_charge_cents INTEGER NOT NULL
                CHECK (damage_charge_cents >= 0),
            free_days INTEGER NOT NULL
                CHECK (free_days BETWEEN 0 AND 60),
            opened_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN (
                'active', 'suspended', 'closed')),
            closed_on TEXT,
            decision_reason TEXT NOT NULL DEFAULT '',
            override_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE pallet_movements (
            id INTEGER PRIMARY KEY,
            contract_id INTEGER NOT NULL
                REFERENCES pallet_contracts(id),
            kind TEXT NOT NULL CHECK (kind IN (
                'issue', 'return', 'loss', 'damage')),
            pallets INTEGER NOT NULL CHECK (pallets > 0),
            moved_on TEXT NOT NULL,
            reference TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE pallet_settlements (
            id INTEGER PRIMARY KEY,
            contract_id INTEGER NOT NULL
                REFERENCES pallet_contracts(id),
            settled_on TEXT NOT NULL,
            chargeable_pallet_days INTEGER NOT NULL
                CHECK (chargeable_pallet_days >= 0),
            amount_cents INTEGER NOT NULL,
            reference TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        120,
        """
        CREATE TABLE cooperage_orders (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            barrel_id INTEGER NOT NULL REFERENCES barrels(id),
            cooper TEXT NOT NULL,
            work TEXT NOT NULL CHECK (work IN (
                'retoasting', 'recoopering', 'head_replacement',
                'hoop_replacement', 'leak_repair', 'shaving')),
            new_toast TEXT CHECK (new_toast IN (
                'light', 'medium', 'medium_plus', 'heavy',
                'untoasted')),
            quoted_cents INTEGER NOT NULL CHECK (quoted_cents > 0),
            approved_cents INTEGER
                CHECK (approved_cents IS NULL OR approved_cents > 0),
            actual_cents INTEGER
                CHECK (actual_cents IS NULL OR actual_cents >= 0),
            promised_days INTEGER NOT NULL
                CHECK (promised_days BETWEEN 1 AND 365),
            warranty_months INTEGER NOT NULL DEFAULT 0
                CHECK (warranty_months BETWEEN 0 AND 60),
            quoted_on TEXT NOT NULL,
            approved_on TEXT,
            shipped_on TEXT,
            returned_on TEXT,
            closed_on TEXT,
            status TEXT NOT NULL DEFAULT 'quoted' CHECK (status IN (
                'quoted', 'approved', 'at_cooper', 'returned',
                'closed', 'cancelled')),
            decision_reason TEXT NOT NULL DEFAULT '',
            override_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE cooperage_payments (
            id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL
                REFERENCES cooperage_orders(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            paid_on TEXT NOT NULL,
            reference TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        121,
        """
        CREATE TABLE library_holdings (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            wine TEXT NOT NULL,
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2100),
            format_ml INTEGER NOT NULL
                CHECK (format_ml IN (375, 750, 1500, 3000, 6000)),
            bottles_laid INTEGER NOT NULL CHECK (bottles_laid > 0),
            bottles_released INTEGER NOT NULL DEFAULT 0
                CHECK (bottles_released >= 0),
            bottles_condemned INTEGER NOT NULL DEFAULT 0
                CHECK (bottles_condemned >= 0),
            bottles_withdrawn INTEGER NOT NULL DEFAULT 0
                CHECK (bottles_withdrawn >= 0),
            location TEXT NOT NULL,
            laid_down_on TEXT NOT NULL,
            release_not_before TEXT NOT NULL,
            estimate_cents INTEGER NOT NULL CHECK (estimate_cents > 0),
            original_estimate_cents INTEGER NOT NULL
                CHECK (original_estimate_cents > 0),
            status TEXT NOT NULL DEFAULT 'holding' CHECK (status IN (
                'holding', 'releasing', 'exhausted', 'withdrawn')),
            decision_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (bottles_released + bottles_condemned
                   + bottles_withdrawn <= bottles_laid)
        );
        CREATE TABLE library_inspections (
            id INTEGER PRIMARY KEY,
            holding_id INTEGER NOT NULL
                REFERENCES library_holdings(id),
            inspected_on TEXT NOT NULL,
            sampled INTEGER NOT NULL CHECK (sampled > 0),
            seeping INTEGER NOT NULL DEFAULT 0 CHECK (seeping >= 0),
            condemned INTEGER NOT NULL DEFAULT 0 CHECK (condemned >= 0),
            ullage_mm_x10 INTEGER NOT NULL CHECK (ullage_mm_x10 >= 0),
            verdict TEXT NOT NULL CHECK (verdict IN (
                'sound', 'watch', 'recork_due')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE library_releases (
            id INTEGER PRIMARY KEY,
            holding_id INTEGER NOT NULL
                REFERENCES library_holdings(id),
            released_on TEXT NOT NULL,
            bottles INTEGER NOT NULL CHECK (bottles > 0),
            price_cents INTEGER NOT NULL CHECK (price_cents > 0),
            channel TEXT NOT NULL CHECK (channel IN (
                'cellar_door', 'club', 'trade', 'auction',
                'restaurant')),
            buyer TEXT NOT NULL DEFAULT '',
            override_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        122,
        """
        CREATE TABLE label_designs (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            wine TEXT NOT NULL,
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2100),
            market TEXT NOT NULL CHECK (market IN (
                'eu', 'uk', 'us', 'ca', 'au', 'jp', 'domestic')),
            language TEXT NOT NULL,
            declared_abv_x10 INTEGER NOT NULL
                CHECK (declared_abv_x10 BETWEEN 0 AND 300),
            measured_abv_x10 INTEGER NOT NULL
                CHECK (measured_abv_x10 BETWEEN 0 AND 300),
            net_ml INTEGER NOT NULL CHECK (net_ml > 0),
            allergens TEXT NOT NULL DEFAULT '',
            so2_mg_l INTEGER NOT NULL DEFAULT 0 CHECK (so2_mg_l >= 0),
            elements TEXT NOT NULL DEFAULT '',
            qr_url TEXT NOT NULL DEFAULT '',
            bottler TEXT NOT NULL DEFAULT '',
            version_no INTEGER NOT NULL DEFAULT 1 CHECK (version_no > 0),
            supersedes_id INTEGER REFERENCES label_designs(id),
            status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN (
                'draft', 'in_review', 'approved', 'rejected',
                'superseded', 'retired')),
            submitted_on TEXT,
            decided_on TEXT,
            decision_reason TEXT NOT NULL DEFAULT '',
            last_unit_cost_cents INTEGER NOT NULL DEFAULT 0
                CHECK (last_unit_cost_cents >= 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE label_prints (
            id INTEGER PRIMARY KEY,
            design_id INTEGER NOT NULL REFERENCES label_designs(id),
            printed_on TEXT NOT NULL,
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            printer TEXT NOT NULL,
            unit_cost_cents INTEGER NOT NULL CHECK (unit_cost_cents >= 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE label_draws (
            id INTEGER PRIMARY KEY,
            design_id INTEGER NOT NULL REFERENCES label_designs(id),
            drawn_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN ('use', 'waste')),
            quantity INTEGER NOT NULL CHECK (quantity > 0),
            purpose TEXT NOT NULL DEFAULT '',
            reason TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        123,
        """
        CREATE TABLE allocation_offers (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            wine TEXT NOT NULL,
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2100),
            format_ml INTEGER NOT NULL
                CHECK (format_ml IN (375, 750, 1500, 3000, 6000)),
            bottles_available INTEGER NOT NULL
                CHECK (bottles_available > 0),
            price_cents INTEGER NOT NULL CHECK (price_cents > 0),
            max_per_member INTEGER NOT NULL CHECK (max_per_member > 0),
            opens_on TEXT NOT NULL,
            closes_on TEXT NOT NULL,
            claim_days INTEGER NOT NULL DEFAULT 14
                CHECK (claim_days BETWEEN 1 AND 365),
            status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN (
                'draft', 'open', 'closed', 'fulfilled', 'cancelled')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (closes_on >= opens_on),
            CHECK (max_per_member <= bottles_available)
        );
        CREATE TABLE allocation_requests (
            id INTEGER PRIMARY KEY,
            offer_id INTEGER NOT NULL REFERENCES allocation_offers(id),
            customer_id INTEGER NOT NULL REFERENCES customers(id),
            tier TEXT NOT NULL CHECK (tier IN (
                'collector', 'reserve', 'classic')),
            bottles_requested INTEGER NOT NULL
                CHECK (bottles_requested > 0),
            bottles_allocated INTEGER NOT NULL DEFAULT 0
                CHECK (bottles_allocated >= 0),
            status TEXT NOT NULL DEFAULT 'requested' CHECK (status IN (
                'requested', 'allocated', 'partially_allocated',
                'declined', 'expired', 'paid', 'fulfilled',
                'cancelled')),
            requested_on TEXT NOT NULL,
            allocated_on TEXT,
            claim_by TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (bottles_allocated <= bottles_requested)
        );
        CREATE TABLE allocation_payments (
            id INTEGER PRIMARY KEY,
            request_id INTEGER NOT NULL
                REFERENCES allocation_requests(id),
            paid_on TEXT NOT NULL,
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            method TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        124,
        """
        CREATE TABLE residue_limits (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            market TEXT NOT NULL,
            analyte TEXT NOT NULL,
            commodity TEXT NOT NULL CHECK (commodity IN ('grapes', 'wine')),
            mrl_milli INTEGER NOT NULL CHECK (mrl_milli > 0),
            effective_from TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE residue_samples (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            commodity TEXT NOT NULL CHECK (commodity IN ('grapes', 'wine')),
            block_id INTEGER REFERENCES blocks(id),
            wine TEXT NOT NULL DEFAULT '',
            vintage INTEGER CHECK (vintage IS NULL
                OR vintage BETWEEN 1900 AND 2100),
            sampled_on TEXT NOT NULL,
            lab TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'submitted' CHECK (status IN (
                'submitted', 'received', 'reported', 'void')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE residue_results (
            id INTEGER PRIMARY KEY,
            sample_id INTEGER NOT NULL REFERENCES residue_samples(id),
            analyte TEXT NOT NULL,
            measured_milli INTEGER CHECK (measured_milli IS NULL
                OR measured_milli >= 0),
            lod_milli INTEGER NOT NULL CHECK (lod_milli > 0),
            loq_milli INTEGER NOT NULL CHECK (loq_milli >= lod_milli),
            reported_on TEXT NOT NULL,
            created_at TEXT NOT NULL,
            UNIQUE (sample_id, analyte)
        );
        """,
    ),
    (
        125,
        """
        CREATE TABLE provenance_bottles (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            wine TEXT NOT NULL,
            vintage INTEGER NOT NULL CHECK (vintage BETWEEN 1900 AND 2100),
            format_ml INTEGER NOT NULL
                CHECK (format_ml IN (375, 750, 1500, 3000, 6000, 9000)),
            closure TEXT NOT NULL DEFAULT '',
            bottled_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'cellared' CHECK (status IN (
                'cellared', 'in_circulation', 'verified', 'flagged',
                'disputed', 'retired')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE provenance_events (
            id INTEGER PRIMARY KEY,
            bottle_id INTEGER NOT NULL REFERENCES provenance_bottles(id),
            kind TEXT NOT NULL CHECK (kind IN (
                'issue', 'transfer', 'storage', 'dispute', 'resolution')),
            from_party TEXT NOT NULL DEFAULT '',
            to_party TEXT NOT NULL DEFAULT '',
            location TEXT NOT NULL DEFAULT '',
            temp_deci INTEGER CHECK (temp_deci IS NULL
                OR temp_deci BETWEEN -100 AND 500),
            occurred_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE provenance_checks (
            id INTEGER PRIMARY KEY,
            bottle_id INTEGER NOT NULL REFERENCES provenance_bottles(id),
            kind TEXT NOT NULL CHECK (kind IN (
                'capsule', 'label', 'glass', 'fill', 'cork', 'etching')),
            result TEXT NOT NULL CHECK (result IN ('pass', 'suspect', 'fail')),
            checker TEXT NOT NULL,
            checked_on TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        126,
        """
        CREATE TABLE renewal_plans (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            reason TEXT NOT NULL CHECK (reason IN (
                'decline', 'disease', 'variety-change', 'spacing',
                'rootstock', 'quality')),
            new_variety TEXT NOT NULL DEFAULT '',
            grub_year INTEGER NOT NULL CHECK (grub_year BETWEEN 2000 AND 2100),
            plant_year INTEGER NOT NULL CHECK (plant_year BETWEEN 2000 AND 2100),
            first_crop_year INTEGER NOT NULL
                CHECK (first_crop_year BETWEEN 2000 AND 2100),
            full_crop_year INTEGER NOT NULL
                CHECK (full_crop_year BETWEEN 2000 AND 2100),
            first_crop_pct INTEGER NOT NULL
                CHECK (first_crop_pct BETWEEN 1 AND 100),
            old_margin_cents_ha INTEGER NOT NULL,
            mature_margin_cents_ha INTEGER NOT NULL
                CHECK (mature_margin_cents_ha > 0),
            old_decline_pct INTEGER NOT NULL
                CHECK (old_decline_pct BETWEEN 0 AND 100),
            horizon_years INTEGER NOT NULL DEFAULT 25
                CHECK (horizon_years BETWEEN 5 AND 60),
            status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN (
                'draft', 'approved', 'grubbed', 'fallowed', 'planted',
                'established', 'complete', 'abandoned')),
            override_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (plant_year > grub_year),
            CHECK (first_crop_year > plant_year),
            CHECK (full_crop_year >= first_crop_year)
        );
        CREATE TABLE renewal_costs (
            id INTEGER PRIMARY KEY,
            plan_id INTEGER NOT NULL REFERENCES renewal_plans(id),
            stage TEXT NOT NULL CHECK (stage IN (
                'grubbing', 'soil-work', 'vines', 'trellis',
                'irrigation', 'establishment', 'other')),
            kind TEXT NOT NULL CHECK (kind IN ('planned', 'actual')),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        127,
        """
        CREATE TABLE packaging_specs (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            format_ml INTEGER NOT NULL CHECK (format_ml BETWEEN 50 AND 15000),
            bottles_per_case INTEGER NOT NULL DEFAULT 12
                CHECK (bottles_per_case BETWEEN 1 AND 48),
            status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN (
                'draft', 'active', 'retired')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE packaging_components (
            id INTEGER PRIMARY KEY,
            spec_id INTEGER NOT NULL REFERENCES packaging_specs(id),
            component TEXT NOT NULL CHECK (component IN (
                'bottle', 'closure', 'label', 'capsule', 'case',
                'divider', 'tape', 'pallet-wrap', 'other')),
            material TEXT NOT NULL CHECK (material IN (
                'glass', 'aluminium', 'steel', 'cork', 'paper',
                'cardboard', 'plastic', 'wood', 'other')),
            weight_mg INTEGER NOT NULL CHECK (weight_mg > 0),
            recycled_deci_pct INTEGER NOT NULL DEFAULT 0
                CHECK (recycled_deci_pct BETWEEN 0 AND 1000),
            recyclable INTEGER NOT NULL DEFAULT 0 CHECK (recyclable IN (0, 1)),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE packaging_rates (
            id INTEGER PRIMARY KEY,
            market TEXT NOT NULL,
            year INTEGER NOT NULL CHECK (year BETWEEN 2000 AND 2100),
            material TEXT NOT NULL,
            fee_cents_per_kg INTEGER NOT NULL CHECK (fee_cents_per_kg >= 0),
            bonus_pct INTEGER NOT NULL DEFAULT 10
                CHECK (bonus_pct BETWEEN 0 AND 90),
            malus_pct INTEGER NOT NULL DEFAULT 20
                CHECK (malus_pct BETWEEN 0 AND 200),
            threshold_deci_pct INTEGER NOT NULL DEFAULT 500
                CHECK (threshold_deci_pct BETWEEN 0 AND 1000),
            created_at TEXT NOT NULL,
            UNIQUE (market, year, material)
        );
        CREATE TABLE packaging_declarations (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            spec_id INTEGER NOT NULL REFERENCES packaging_specs(id),
            market TEXT NOT NULL,
            period_start TEXT NOT NULL,
            period_end TEXT NOT NULL,
            units INTEGER NOT NULL CHECK (units > 0),
            fee_cents INTEGER NOT NULL CHECK (fee_cents >= 0),
            status TEXT NOT NULL DEFAULT 'draft' CHECK (status IN (
                'draft', 'submitted', 'paid')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (period_end >= period_start)
        );
        CREATE TABLE packaging_declaration_lines (
            id INTEGER PRIMARY KEY,
            declaration_id INTEGER NOT NULL
                REFERENCES packaging_declarations(id),
            material TEXT NOT NULL,
            weight_mg INTEGER NOT NULL CHECK (weight_mg > 0),
            recycled_deci_pct INTEGER NOT NULL DEFAULT 0
                CHECK (recycled_deci_pct BETWEEN 0 AND 1000),
            fee_cents INTEGER NOT NULL CHECK (fee_cents >= 0),
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        128,
        """
        CREATE TABLE receival_days (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            receival_on TEXT NOT NULL,
            capacity_kg INTEGER NOT NULL CHECK (capacity_kg > 0),
            hourly_kg INTEGER NOT NULL CHECK (hourly_kg > 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (hourly_kg <= capacity_kg)
        );
        CREATE TABLE receival_bookings (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            day_id INTEGER NOT NULL REFERENCES receival_days(id),
            block_id INTEGER NOT NULL REFERENCES blocks(id),
            slot TEXT NOT NULL,
            expected_kg INTEGER NOT NULL CHECK (expected_kg > 0),
            variety TEXT NOT NULL DEFAULT '',
            carrier TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'booked' CHECK (status IN (
                'booked', 'arrived', 'weighed', 'tipped', 'cancelled')),
            arrived_at TEXT,
            gross_kg INTEGER CHECK (gross_kg IS NULL OR gross_kg > 0),
            tare_kg INTEGER CHECK (tare_kg IS NULL OR tare_kg >= 0),
            mog_deci_pct INTEGER CHECK (mog_deci_pct IS NULL
                OR mog_deci_pct BETWEEN 0 AND 1000),
            tipped_at TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (tare_kg IS NULL OR gross_kg IS NULL
                OR tare_kg < gross_kg)
        );
        """,
    ),
    (
        129,
        """
        CREATE TABLE proficiency_schemes (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            provider TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN (
                'chemistry', 'microbiology', 'sensory', 'physical')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE proficiency_rounds (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            scheme_id INTEGER NOT NULL REFERENCES proficiency_schemes(id),
            analyte TEXT NOT NULL,
            unit TEXT NOT NULL,
            assigned_milli INTEGER NOT NULL,
            sdpa_milli INTEGER NOT NULL CHECK (sdpa_milli > 0),
            assigned_uncertainty_milli INTEGER
                CHECK (assigned_uncertainty_milli IS NULL
                    OR assigned_uncertainty_milli >= 0),
            result_milli INTEGER,
            lab_uncertainty_milli INTEGER
                CHECK (lab_uncertainty_milli IS NULL
                    OR lab_uncertainty_milli > 0),
            received_on TEXT NOT NULL,
            due_on TEXT NOT NULL,
            reported_on TEXT,
            status TEXT NOT NULL DEFAULT 'received' CHECK (status IN (
                'received', 'reported', 'closed')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (due_on >= received_on)
        );
        CREATE TABLE proficiency_actions (
            id INTEGER PRIMARY KEY,
            round_id INTEGER NOT NULL REFERENCES proficiency_rounds(id),
            classification TEXT NOT NULL CHECK (classification IN (
                'warning', 'action')),
            status TEXT NOT NULL DEFAULT 'open' CHECK (status IN (
                'open', 'closed')),
            cause TEXT NOT NULL DEFAULT '',
            change_made TEXT NOT NULL DEFAULT '',
            closed_on TEXT,
            created_at TEXT NOT NULL
        );
        """,
    ),
    (
        130,
        """
        CREATE TABLE enrichment_plans (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            zone TEXT NOT NULL CHECK (zone IN (
                'cool', 'temperate', 'warm', 'hot')),
            method TEXT NOT NULL CHECK (method IN (
                'sucrose', 'concentrated-must',
                'rectified-concentrated-must')),
            current_deci INTEGER NOT NULL CHECK (current_deci >= 0),
            target_deci INTEGER NOT NULL
                CHECK (target_deci > current_deci),
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            planned_grams INTEGER NOT NULL CHECK (planned_grams > 0),
            concentration_g_l INTEGER
                CHECK (concentration_g_l IS NULL
                    OR concentration_g_l BETWEEN 100 AND 1000),
            added_volume_ml INTEGER
                CHECK (added_volume_ml IS NULL OR added_volume_ml > 0),
            actual_grams INTEGER
                CHECK (actual_grams IS NULL OR actual_grams > 0),
            achieved_lift_deci INTEGER
                CHECK (achieved_lift_deci IS NULL
                    OR achieved_lift_deci >= 0),
            measured_deci INTEGER
                CHECK (measured_deci IS NULL OR measured_deci >= 0),
            added_on TEXT,
            status TEXT NOT NULL DEFAULT 'planned' CHECK (status IN (
                'planned', 'approved', 'added', 'verified',
                'cancelled')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_enrichment_lot
            ON enrichment_plans(lot_id, status);
        """,
    ),
    (
        131,
        """
        CREATE TABLE presses (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            kind TEXT NOT NULL CHECK (kind IN (
                'pneumatic', 'basket', 'continuous')),
            capacity_grams INTEGER NOT NULL CHECK (capacity_grams > 0),
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN (
                'active', 'maintenance', 'retired')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE press_loads (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            press_id INTEGER NOT NULL REFERENCES presses(id),
            pick_id INTEGER NOT NULL REFERENCES harvest_picks(id),
            fruit_grams INTEGER NOT NULL CHECK (fruit_grams > 0),
            whole_cluster INTEGER NOT NULL DEFAULT 0
                CHECK (whole_cluster IN (0, 1)),
            loaded_on TEXT NOT NULL,
            start_hour INTEGER NOT NULL CHECK (start_hour BETWEEN 0 AND 23),
            est_minutes INTEGER NOT NULL
                CHECK (est_minutes BETWEEN 1 AND 1440),
            cake_grams INTEGER CHECK (cake_grams IS NULL OR cake_grams >= 0),
            status TEXT NOT NULL DEFAULT 'planned' CHECK (status IN (
                'planned', 'pressing', 'finished', 'cancelled')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_press_loads_press
            ON press_loads(press_id, loaded_on, status);
        CREATE INDEX idx_press_loads_pick ON press_loads(pick_id, status);
        CREATE TABLE press_cycles (
            id INTEGER PRIMARY KEY,
            load_id INTEGER NOT NULL REFERENCES press_loads(id),
            seq INTEGER NOT NULL CHECK (seq > 0),
            fraction TEXT NOT NULL CHECK (fraction IN (
                'cuvee', 'taille', 'rebeches')),
            pressure_centi_bar INTEGER NOT NULL
                CHECK (pressure_centi_bar BETWEEN 1 AND 300),
            minutes INTEGER NOT NULL CHECK (minutes BETWEEN 1 AND 1440),
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            turbidity_ntu INTEGER CHECK (turbidity_ntu IS NULL
                OR turbidity_ntu BETWEEN 0 AND 4000),
            created_at TEXT NOT NULL,
            UNIQUE (load_id, seq)
        );
        """,
    ),
    (
        132,
        """
        CREATE TABLE settling_runs (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            method TEXT NOT NULL CHECK (method IN (
                'static', 'flotation', 'centrifuge')),
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            temp_deci_c INTEGER NOT NULL
                CHECK (temp_deci_c BETWEEN -100 AND 400),
            enzyme_deci_g_hl INTEGER CHECK (enzyme_deci_g_hl IS NULL
                OR enzyme_deci_g_hl BETWEEN 1 AND 50),
            initial_ntu INTEGER NOT NULL
                CHECK (initial_ntu BETWEEN 1 AND 4000),
            final_ntu INTEGER CHECK (final_ntu IS NULL
                OR final_ntu BETWEEN 0 AND 4000),
            lees_ml INTEGER CHECK (lees_ml IS NULL OR lees_ml >= 0),
            hours_deci INTEGER CHECK (hours_deci IS NULL
                OR hours_deci BETWEEN 0 AND 7200),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'settling' CHECK (status IN (
                'settling', 'racked', 'cancelled')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_settling_lot ON settling_runs(lot_id, status);
        """,
    ),
    (
        133,
        """
        CREATE TABLE co2_zones (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            location TEXT NOT NULL DEFAULT '',
            alarm_state TEXT NOT NULL DEFAULT 'normal' CHECK (alarm_state IN (
                'normal', 'warning', 'alarm', 'lockout')),
            alarm_since TEXT,
            clear_streak INTEGER NOT NULL DEFAULT 0
                CHECK (clear_streak >= 0),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE TABLE co2_sensors (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            zone_id INTEGER NOT NULL REFERENCES co2_zones(id),
            model TEXT NOT NULL DEFAULT '',
            calibration_due_on TEXT NOT NULL,
            last_calibrated_on TEXT,
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN (
                'active', 'retired')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_co2_sensors_zone
            ON co2_sensors(zone_id, status);
        CREATE TABLE co2_readings (
            id INTEGER PRIMARY KEY,
            sensor_id INTEGER NOT NULL REFERENCES co2_sensors(id),
            zone_id INTEGER NOT NULL REFERENCES co2_zones(id),
            ppm INTEGER NOT NULL CHECK (ppm BETWEEN 0 AND 100000),
            recorded_at TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_co2_readings_zone
            ON co2_readings(zone_id, recorded_at);
        CREATE TABLE co2_ventilations (
            id INTEGER PRIMARY KEY,
            zone_id INTEGER NOT NULL REFERENCES co2_zones(id),
            method TEXT NOT NULL CHECK (method IN (
                'fan', 'purge', 'natural')),
            started_at TEXT NOT NULL,
            minutes INTEGER NOT NULL CHECK (minutes BETWEEN 1 AND 1440),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_co2_ventilations_zone
            ON co2_ventilations(zone_id, started_at);
        CREATE TABLE co2_permits (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            zone_id INTEGER NOT NULL REFERENCES co2_zones(id),
            entrant TEXT NOT NULL,
            purpose TEXT NOT NULL DEFAULT '',
            issued_at TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            closed_at TEXT,
            status TEXT NOT NULL DEFAULT 'open' CHECK (status IN (
                'open', 'closed', 'expired')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_co2_permits_zone
            ON co2_permits(zone_id, status);
        """,
    ),
    (
        134,
        """
        CREATE TABLE beer_lots (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            vessel_id INTEGER NOT NULL REFERENCES vessels(id),
            style TEXT NOT NULL CHECK (style IN (
                'pilsner', 'pale-ale', 'stout', 'wheat', 'sour')),
            batch_volume_ml INTEGER NOT NULL CHECK (batch_volume_ml > 0),
            base_malt_kg_x10 INTEGER NOT NULL
                CHECK (base_malt_kg_x10 > 0),
            specialty_malt_kg_x10 INTEGER NOT NULL
                CHECK (specialty_malt_kg_x10 >= 0),
            adjunct_kg_x10 INTEGER NOT NULL CHECK (adjunct_kg_x10 >= 0),
            wheat_pct INTEGER NOT NULL
                CHECK (wheat_pct BETWEEN 0 AND 100),
            strike_water_ml INTEGER NOT NULL CHECK (strike_water_ml > 0),
            mash_temp_c_x10 INTEGER NOT NULL
                CHECK (mash_temp_c_x10 BETWEEN 620 AND 720),
            mash_minutes INTEGER NOT NULL
                CHECK (mash_minutes BETWEEN 30 AND 120),
            mash_ph_x100 INTEGER
                CHECK (mash_ph_x100 IS NULL
                       OR mash_ph_x100 BETWEEN 520 AND 560),
            started_on TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'brewing' CHECK (status IN (
                'brewing', 'fermenting', 'conditioning', 'finished',
                'discarded')),
            boiled_on TEXT,
            boil_minutes INTEGER
                CHECK (boil_minutes IS NULL
                       OR boil_minutes BETWEEN 15 AND 240),
            pre_boil_ml INTEGER
                CHECK (pre_boil_ml IS NULL OR pre_boil_ml > 0),
            post_boil_ml INTEGER
                CHECK (post_boil_ml IS NULL OR post_boil_ml > 0),
            conversion_pct INTEGER
                CHECK (conversion_pct IS NULL
                       OR conversion_pct BETWEEN 0 AND 100),
            efficiency_pct INTEGER
                CHECK (efficiency_pct IS NULL
                       OR efficiency_pct BETWEEN 55 AND 90),
            og_milli INTEGER
                CHECK (og_milli IS NULL OR og_milli BETWEEN 1001 AND 1120),
            pitched_on TEXT,
            yeast_name TEXT,
            yeast_type TEXT CHECK (yeast_type IS NULL OR yeast_type IN (
                'ale', 'lager', 'wheat', 'sour-blend')),
            pitch_cells_billion INTEGER
                CHECK (pitch_cells_billion IS NULL
                       OR pitch_cells_billion > 0),
            pitch_temp_c_x10 INTEGER
                CHECK (pitch_temp_c_x10 IS NULL
                       OR pitch_temp_c_x10 BETWEEN 0 AND 400),
            conditioned_on TEXT,
            condition_method TEXT
                CHECK (condition_method IS NULL
                       OR condition_method IN ('priming', 'force')),
            package TEXT CHECK (package IS NULL OR package IN (
                'keg', 'bottle', 'can', 'cask')),
            target_co2_x10 INTEGER
                CHECK (target_co2_x10 IS NULL
                       OR target_co2_x10 BETWEEN 5 AND 40),
            predicted_co2_x10 INTEGER
                CHECK (predicted_co2_x10 IS NULL
                       OR predicted_co2_x10 BETWEEN 0 AND 45),
            priming_sugar_g_l_x10 INTEGER
                CHECK (priming_sugar_g_l_x10 IS NULL
                       OR priming_sugar_g_l_x10 BETWEEN 1 AND 200),
            condition_pressure_kpa INTEGER
                CHECK (condition_pressure_kpa IS NULL
                       OR condition_pressure_kpa BETWEEN 1 AND 400),
            condition_temp_c_x10 INTEGER
                CHECK (condition_temp_c_x10 IS NULL
                       OR condition_temp_c_x10 BETWEEN 0 AND 300),
            finished_on TEXT,
            fg_milli INTEGER
                CHECK (fg_milli IS NULL OR fg_milli BETWEEN 990 AND 1120),
            final_volume_ml INTEGER
                CHECK (final_volume_ml IS NULL OR final_volume_ml > 0),
            clarity TEXT CHECK (clarity IS NULL OR clarity IN (
                'bright', 'hazy', 'cloudy')),
            label_abv_centi INTEGER
                CHECK (label_abv_centi IS NULL
                       OR label_abv_centi BETWEEN 0 AND 2000),
            final_ph_x100 INTEGER
                CHECK (final_ph_x100 IS NULL
                       OR final_ph_x100 BETWEEN 200 AND 700),
            override_reason TEXT,
            discard_reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_beer_lots_status
            ON beer_lots(status, started_on);
        CREATE TABLE beer_events (
            id INTEGER PRIMARY KEY,
            lot_id INTEGER NOT NULL REFERENCES beer_lots(id),
            event_on TEXT NOT NULL,
            kind TEXT NOT NULL CHECK (kind IN (
                'hop', 'dry-hop', 'reading', 'rest')),
            variety TEXT,
            grams INTEGER CHECK (grams IS NULL OR grams > 0),
            alpha_acid_pct_x10 INTEGER
                CHECK (alpha_acid_pct_x10 IS NULL
                       OR alpha_acid_pct_x10 BETWEEN 10 AND 200),
            boil_minutes INTEGER
                CHECK (boil_minutes IS NULL
                       OR boil_minutes BETWEEN 0 AND 120),
            ibu_x10 INTEGER CHECK (ibu_x10 IS NULL OR ibu_x10 >= 0),
            gravity_milli INTEGER
                CHECK (gravity_milli IS NULL
                       OR gravity_milli BETWEEN 990 AND 1120),
            temperature_c_x10 INTEGER
                CHECK (temperature_c_x10 IS NULL
                       OR temperature_c_x10 BETWEEN 0 AND 400),
            ph_x100 INTEGER
                CHECK (ph_x100 IS NULL OR ph_x100 BETWEEN 200 AND 700),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_beer_events_lot
            ON beer_events(lot_id, event_on, id);
        CREATE UNIQUE INDEX idx_beer_events_one_reading_per_day
            ON beer_events(lot_id, event_on) WHERE kind = 'reading';
        CREATE UNIQUE INDEX idx_beer_events_one_rest_per_day
            ON beer_events(lot_id, event_on) WHERE kind = 'rest';
        """,
    ),
    (
        135,
        """
        CREATE TABLE cap_plans (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            technique TEXT NOT NULL CHECK (technique IN (
                'punchdown', 'pumpover', 'rack_return', 'delestage',
                'submerged_cap')),
            goal TEXT NOT NULL CHECK (goal IN ('gentle', 'moderate', 'firm')),
            rounds_per_day INTEGER NOT NULL
                CHECK (rounds_per_day BETWEEN 1 AND 6),
            target_days INTEGER NOT NULL CHECK (target_days BETWEEN 1 AND 60),
            max_cap_temp_deci INTEGER NOT NULL
                CHECK (max_cap_temp_deci BETWEEN -100 AND 600),
            started_on TEXT NOT NULL,
            completed_on TEXT,
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN (
                'active', 'completed', 'abandoned')),
            decision_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_cap_plans_lot ON cap_plans(lot_id, status);
        CREATE TABLE cap_rounds (
            id INTEGER PRIMARY KEY,
            plan_id INTEGER NOT NULL REFERENCES cap_plans(id),
            performed_on TEXT NOT NULL,
            slot INTEGER NOT NULL CHECK (slot BETWEEN 1 AND 6),
            cap_temp_deci INTEGER NOT NULL
                CHECK (cap_temp_deci BETWEEN -100 AND 600),
            juice_temp_deci INTEGER
                CHECK (juice_temp_deci IS NULL
                       OR juice_temp_deci BETWEEN -100 AND 600),
            minutes INTEGER NOT NULL CHECK (minutes BETWEEN 1 AND 480),
            operator TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            UNIQUE (plan_id, performed_on, slot)
        );
        CREATE INDEX idx_cap_rounds_plan
            ON cap_rounds(plan_id, performed_on, slot);
        """,
    ),
    (
        136,
        """
        CREATE TABLE recork_clinics (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            holding_id INTEGER NOT NULL REFERENCES library_holdings(id),
            bottles INTEGER NOT NULL CHECK (bottles BETWEEN 1 AND 100000),
            provider TEXT NOT NULL,
            quoted_cents INTEGER NOT NULL CHECK (quoted_cents > 0),
            quoted_per_bottle_cents INTEGER NOT NULL
                CHECK (quoted_per_bottle_cents > 0),
            booked_on TEXT NOT NULL,
            promised_on TEXT NOT NULL,
            started_on TEXT,
            certified_on TEXT,
            returned_on TEXT,
            closed_on TEXT,
            status TEXT NOT NULL DEFAULT 'booked' CHECK (status IN (
                'booked', 'in_clinic', 'certified', 'returned', 'closed',
                'cancelled')),
            passed INTEGER CHECK (passed IS NULL OR passed >= 0),
            condemned INTEGER CHECK (condemned IS NULL OR condemned >= 0),
            topping_vintage INTEGER
                CHECK (topping_vintage IS NULL
                       OR topping_vintage BETWEEN 1900 AND 2100),
            topping_ml INTEGER NOT NULL DEFAULT 0 CHECK (topping_ml >= 0),
            cork_lot TEXT NOT NULL DEFAULT '',
            actual_cents INTEGER
                CHECK (actual_cents IS NULL OR actual_cents >= 0),
            override_reason TEXT NOT NULL DEFAULT '',
            decision_reason TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_recork_clinics_holding
            ON recork_clinics(holding_id, status);
        CREATE TABLE recork_payments (
            id INTEGER PRIMARY KEY,
            clinic_id INTEGER NOT NULL REFERENCES recork_clinics(id),
            amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
            paid_on TEXT NOT NULL,
            reference TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_recork_payments_clinic
            ON recork_payments(clinic_id, paid_on);
        """,
    ),
    (
        137,
        """
        CREATE TABLE oakalt_products (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            form TEXT NOT NULL CHECK (form IN (
                'powder', 'chips', 'cubes', 'spirals', 'staves')),
            toast TEXT NOT NULL CHECK (toast IN (
                'untoasted', 'light', 'medium', 'medium_plus', 'heavy')),
            origin TEXT NOT NULL CHECK (origin IN (
                'french', 'american', 'hungarian', 'slavonian',
                'spanish', 'other')),
            recommended_rate_g_hl INTEGER NOT NULL CHECK (
                (form = 'powder'
                    AND recommended_rate_g_hl BETWEEN 20 AND 200)
                OR (form = 'chips'
                    AND recommended_rate_g_hl BETWEEN 50 AND 500)
                OR (form = 'cubes'
                    AND recommended_rate_g_hl BETWEEN 50 AND 400)
                OR (form = 'spirals'
                    AND recommended_rate_g_hl BETWEEN 50 AND 300)
                OR (form = 'staves'
                    AND recommended_rate_g_hl BETWEEN 50 AND 250)),
            price_cents_per_kg INTEGER NOT NULL
                CHECK (price_cents_per_kg BETWEEN 1 AND 10000000),
            stock_grams INTEGER NOT NULL DEFAULT 0
                CHECK (stock_grams BETWEEN 0 AND 10000000),
            supplier TEXT NOT NULL DEFAULT '',
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_oakalt_products_form
            ON oakalt_products(form, code);
        CREATE TABLE oakalt_restocks (
            id INTEGER PRIMARY KEY,
            product_id INTEGER NOT NULL REFERENCES oakalt_products(id),
            grams INTEGER NOT NULL CHECK (grams BETWEEN 1 AND 10000000),
            price_cents_per_kg INTEGER NOT NULL
                CHECK (price_cents_per_kg BETWEEN 1 AND 10000000),
            cost_cents INTEGER NOT NULL CHECK (cost_cents >= 0),
            on_date TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL
        );
        CREATE INDEX idx_oakalt_restocks_product
            ON oakalt_restocks(product_id, on_date);
        CREATE TABLE oakalt_plans (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            product_id INTEGER NOT NULL REFERENCES oakalt_products(id),
            lot_id INTEGER NOT NULL REFERENCES wine_lots(id),
            rate_g_hl INTEGER NOT NULL CHECK (rate_g_hl BETWEEN 20 AND 500),
            volume_ml INTEGER NOT NULL CHECK (volume_ml > 0),
            grams INTEGER NOT NULL CHECK (grams > 0),
            cost_cents INTEGER NOT NULL CHECK (cost_cents >= 0),
            exposure_deci_pct INTEGER NOT NULL
                CHECK (exposure_deci_pct BETWEEN 0 AND 2000),
            planned_contact_days INTEGER NOT NULL
                CHECK (planned_contact_days BETWEEN 3 AND 365),
            status TEXT NOT NULL DEFAULT 'planned' CHECK (status IN (
                'planned', 'dosed', 'removed', 'cancelled')),
            planned_on TEXT NOT NULL,
            dosed_on TEXT,
            removed_on TEXT,
            actual_contact_days INTEGER CHECK (actual_contact_days IS NULL
                OR actual_contact_days >= 0),
            variance_days INTEGER,
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK ((status IN ('planned', 'cancelled')
                    AND dosed_on IS NULL AND removed_on IS NULL
                    AND actual_contact_days IS NULL
                    AND variance_days IS NULL)
                OR (status = 'dosed'
                    AND dosed_on IS NOT NULL AND removed_on IS NULL
                    AND actual_contact_days IS NULL
                    AND variance_days IS NULL)
                OR (status = 'removed'
                    AND dosed_on IS NOT NULL AND removed_on IS NOT NULL
                    AND actual_contact_days IS NOT NULL
                    AND variance_days IS NOT NULL))
        );
        CREATE INDEX idx_oakalt_plans_lot
            ON oakalt_plans(lot_id, status);
        CREATE INDEX idx_oakalt_plans_product
            ON oakalt_plans(product_id, status);
        CREATE INDEX idx_oakalt_plans_status
            ON oakalt_plans(status, code);
        """,
    ),
    (
        138,
        """
        CREATE TABLE climate_stations (
            id INTEGER PRIMARY KEY,
            code TEXT NOT NULL UNIQUE COLLATE NOCASE,
            name TEXT NOT NULL,
            hemisphere TEXT NOT NULL CHECK (hemisphere IN ('north', 'south')),
            latitude_deci INTEGER NOT NULL
                CHECK (latitude_deci BETWEEN -900 AND 900),
            elevation_m INTEGER CHECK (elevation_m IS NULL
                OR elevation_m BETWEEN -500 AND 6000),
            location TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active' CHECK (status IN (
                'active', 'retired')),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (hemisphere = 'south' OR latitude_deci >= 0),
            CHECK (hemisphere = 'north' OR latitude_deci <= 0)
        );
        CREATE TABLE climate_days (
            id INTEGER PRIMARY KEY,
            station_id INTEGER NOT NULL REFERENCES climate_stations(id),
            observed_on TEXT NOT NULL,
            tmin_deci_c INTEGER NOT NULL
                CHECK (tmin_deci_c BETWEEN -400 AND 600),
            tmax_deci_c INTEGER NOT NULL
                CHECK (tmax_deci_c BETWEEN -400 AND 600),
            rain_deci_mm INTEGER NOT NULL
                CHECK (rain_deci_mm BETWEEN 0 AND 5000),
            rh_pct INTEGER CHECK (rh_pct IS NULL OR rh_pct BETWEEN 0 AND 100),
            wind_deci_kmh INTEGER CHECK (wind_deci_kmh IS NULL
                OR wind_deci_kmh BETWEEN 0 AND 3000),
            notes TEXT NOT NULL DEFAULT '',
            created_at TEXT NOT NULL,
            CHECK (tmin_deci_c <= tmax_deci_c),
            UNIQUE (station_id, observed_on)
        );
        CREATE INDEX idx_climate_days_station
            ON climate_days(station_id, observed_on);
        """,
    ),
    (
        139,
        """
        CREATE TABLE mildew_weather (
                    id INTEGER PRIMARY KEY,
                    block_id INTEGER NOT NULL REFERENCES blocks(id),
                    observed_on TEXT NOT NULL,
                    temp_min_deci_c INTEGER NOT NULL
                        CHECK (temp_min_deci_c BETWEEN -200 AND 500),
                    temp_max_deci_c INTEGER NOT NULL
                        CHECK (temp_max_deci_c BETWEEN -200 AND 500),
                    rain_deci_mm INTEGER NOT NULL
                        CHECK (rain_deci_mm BETWEEN 0 AND 2000),
                    leaf_wetness_deci_h INTEGER NOT NULL
                        CHECK (leaf_wetness_deci_h BETWEEN 0 AND 240),
                    rh_pct INTEGER NOT NULL CHECK (rh_pct BETWEEN 0 AND 100),
                    warm_hours_deci_h INTEGER NOT NULL DEFAULT 0
                        CHECK (warm_hours_deci_h BETWEEN 0 AND 240),
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK (temp_max_deci_c >= temp_min_deci_c),
                    UNIQUE (block_id, observed_on)
                );
                CREATE INDEX idx_mildew_weather_block
                    ON mildew_weather(block_id, observed_on);
                CREATE TABLE mildew_events (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    block_id INTEGER NOT NULL REFERENCES blocks(id),
                    disease TEXT NOT NULL CHECK (disease IN (
                        'downy', 'powdery')),
                    kind TEXT NOT NULL CHECK (kind IN (
                        'primary', 'secondary', 'index')),
                    status TEXT NOT NULL DEFAULT 'forecast' CHECK (status IN (
                        'forecast', 'incubating', 'symptoms-due',
                        'confirmed', 'refuted', 'expired')),
                    infection_on TEXT NOT NULL,
                    expected_symptoms_on TEXT NOT NULL
                        CHECK (expected_symptoms_on >= infection_on),
                    symptoms_due_on TEXT
                        CHECK (symptoms_due_on IS NULL
                               OR symptoms_due_on > infection_on),
                    risk_index INTEGER
                        CHECK (risk_index IS NULL
                               OR risk_index BETWEEN 0 AND 100),
                    scouted_on TEXT
                        CHECK (scouted_on IS NULL OR scouted_on >= infection_on),
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    UNIQUE (block_id, disease, kind, infection_on)
                );
                CREATE INDEX idx_mildew_events_block
                    ON mildew_events(block_id, status);
        """,
    ),
    (
        140,
        """
        CREATE TABLE blanket_gases (
                    id INTEGER PRIMARY KEY,
                    code TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    kind TEXT NOT NULL CHECK (kind IN (
                        'nitrogen', 'argon', 'co2', 'blend')),
                    stock_ml INTEGER NOT NULL DEFAULT 0 CHECK (stock_ml >= 0),
                    capacity_ml INTEGER NOT NULL CHECK (capacity_ml > 0),
                    pressure_deci_bar INTEGER NOT NULL DEFAULT 0
                        CHECK (pressure_deci_bar BETWEEN 0 AND 3000),
                    price_cents_per_litre INTEGER NOT NULL DEFAULT 0
                        CHECK (price_cents_per_litre >= 0),
                    low_stock_ml INTEGER NOT NULL DEFAULT 0
                        CHECK (low_stock_ml >= 0),
                    supplier TEXT NOT NULL DEFAULT '',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK (stock_ml <= capacity_ml),
                    CHECK (low_stock_ml <= capacity_ml)
                );
                CREATE TABLE blanket_events (
                    id INTEGER PRIMARY KEY,
                    vessel_id INTEGER NOT NULL REFERENCES vessels(id),
                    lot_id INTEGER REFERENCES wine_lots(id),
                    gas_id INTEGER NOT NULL REFERENCES blanket_gases(id),
                    applied_on TEXT NOT NULL,
                    style TEXT NOT NULL CHECK (style IN (
                        'white', 'sparkling', 'rose', 'red', 'dessert',
                        'fortified')),
                    seal TEXT NOT NULL DEFAULT 'standard' CHECK (seal IN (
                        'tight', 'standard', 'poor')),
                    capacity_ml INTEGER NOT NULL CHECK (capacity_ml > 0),
                    wine_ml INTEGER NOT NULL CHECK (wine_ml > 0),
                    headspace_ml INTEGER NOT NULL CHECK (headspace_ml > 0),
                    exchanges_x10 INTEGER NOT NULL CHECK (exchanges_x10 > 0),
                    gas_ml INTEGER NOT NULL CHECK (gas_ml > 0),
                    target_o2_deci INTEGER NOT NULL
                        CHECK (target_o2_deci BETWEEN 5 AND 50),
                    protection_days INTEGER NOT NULL
                        CHECK (protection_days > 0),
                    due_on TEXT NOT NULL,
                    cost_cents INTEGER NOT NULL DEFAULT 0
                        CHECK (cost_cents >= 0),
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK (wine_ml + headspace_ml = capacity_ml),
                    CHECK (due_on > applied_on)
                );
                CREATE INDEX idx_blanket_events_vessel
                    ON blanket_events(vessel_id, applied_on);
                CREATE INDEX idx_blanket_events_gas
                    ON blanket_events(gas_id, applied_on);
                CREATE TABLE blanket_verifications (
                    id INTEGER PRIMARY KEY,
                    event_id INTEGER NOT NULL REFERENCES blanket_events(id),
                    vessel_id INTEGER NOT NULL REFERENCES vessels(id),
                    measured_on TEXT NOT NULL,
                    o2_deci INTEGER NOT NULL CHECK (o2_deci BETWEEN 0 AND 209),
                    target_o2_deci INTEGER NOT NULL
                        CHECK (target_o2_deci BETWEEN 5 AND 50),
                    verdict TEXT NOT NULL CHECK (verdict IN ('pass', 'fail')),
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    CHECK ((verdict = 'pass' AND o2_deci <= target_o2_deci)
                        OR (verdict = 'fail' AND o2_deci > target_o2_deci))
                );
                CREATE INDEX idx_blanket_verifications_event
                    ON blanket_verifications(event_id, measured_on);
        """,
    ),
]

SCHEMA_VERSION = MIGRATIONS[-1][0]
