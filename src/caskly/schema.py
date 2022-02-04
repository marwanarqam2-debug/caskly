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
]

SCHEMA_VERSION = MIGRATIONS[-1][0]
