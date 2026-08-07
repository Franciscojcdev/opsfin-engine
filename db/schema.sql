-- OpsFin Engine - Postgres schema
-- Two layers:
--   1) Domain layer (rentals): the real business objects for admin & rentals.
--   2) Pipeline layer (domain-agnostic): what the AI engine writes for ANY source
--      (rentals or ecommerce), so the same engine generalizes.
-- Dialect: PostgreSQL 15+. All money as NUMERIC(14,2). All ids as BIGINT identity.

-- =========================================================================
-- REFERENCE
-- =========================================================================

CREATE TABLE categories (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code          TEXT NOT NULL UNIQUE,            -- e.g. 'INC-RENT', 'EXP-MAINT'
    name          TEXT NOT NULL,
    kind          TEXT NOT NULL CHECK (kind IN ('income','expense')),
    parent_id     BIGINT REFERENCES categories(id)
);

-- =========================================================================
-- DOMAIN LAYER - RENTALS
-- =========================================================================

CREATE TABLE owners (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name          TEXT NOT NULL,                   -- anonymized
    tax_id        TEXT,                            -- anonymized
    email         TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE tenants (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name          TEXT NOT NULL,                   -- anonymized
    tax_id        TEXT,
    email         TEXT,
    phone         TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE properties (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner_id      BIGINT NOT NULL REFERENCES owners(id),
    label         TEXT NOT NULL,                   -- anonymized address label, e.g. 'Prop-014 Dto 3B'
    kind          TEXT NOT NULL DEFAULT 'apartment',
    under_mgmt    BOOLEAN NOT NULL DEFAULT TRUE,   -- FALSE once it leaves management (zombie-expense test)
    mgmt_end_date DATE,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE contracts (
    id                 BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    property_id        BIGINT NOT NULL REFERENCES properties(id),
    tenant_id          BIGINT NOT NULL REFERENCES tenants(id),
    start_date         DATE NOT NULL,
    end_date           DATE NOT NULL,
    monthly_rent       NUMERIC(14,2) NOT NULL,
    currency           TEXT NOT NULL DEFAULT 'ARS',
    adjustment_index   TEXT NOT NULL DEFAULT 'ICL',   -- ICL / IPC / fixed
    adjustment_freq_m  INT  NOT NULL DEFAULT 3,        -- months between rent adjustments
    commission_pct     NUMERIC(5,2) NOT NULL DEFAULT 8.00,
    status             TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','ended')),
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Expected AR: one row per contract per month = what SHOULD be collected.
CREATE TABLE rent_schedule (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    contract_id   BIGINT NOT NULL REFERENCES contracts(id),
    period        DATE NOT NULL,                   -- first day of the month
    due_date      DATE NOT NULL,
    amount_due    NUMERIC(14,2) NOT NULL,
    status        TEXT NOT NULL DEFAULT 'pending'  -- pending / paid / late / partial / missing
                    CHECK (status IN ('pending','paid','late','partial','missing')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (contract_id, period)
);

-- Actual payments (messy: raw_description is what the extractor must parse).
CREATE TABLE payments (
    id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    contract_id       BIGINT REFERENCES contracts(id),   -- nullable: matching may be uncertain
    rent_schedule_id  BIGINT REFERENCES rent_schedule(id),
    paid_date         DATE NOT NULL,
    amount            NUMERIC(14,2) NOT NULL,
    method            TEXT,                              -- transfer / cash / card
    reference         TEXT,
    raw_description   TEXT NOT NULL,                     -- messy free text to extract from
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE invoices (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    contract_id   BIGINT REFERENCES contracts(id),
    kind          TEXT NOT NULL CHECK (kind IN ('rent_invoice','commission','owner_settlement')),
    number        TEXT,
    issue_date    DATE NOT NULL,
    amount        NUMERIC(14,2) NOT NULL,
    status        TEXT NOT NULL DEFAULT 'issued',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE expenses (
    id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    property_id       BIGINT REFERENCES properties(id),
    vendor            TEXT NOT NULL,
    category_id       BIGINT REFERENCES categories(id),   -- may be wrong (miscategorization test)
    amount            NUMERIC(14,2) NOT NULL,
    expense_date      DATE NOT NULL,
    is_recurring      BOOLEAN NOT NULL DEFAULT FALSE,
    raw_description   TEXT NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- =========================================================================
-- PIPELINE LAYER - DOMAIN AGNOSTIC (what the AI engine writes)
-- =========================================================================

CREATE TABLE ingest_events (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source        TEXT NOT NULL,                   -- 'rentals' | 'shopify' | 'amazon' | 'stripe'
    doc_type      TEXT NOT NULL,                   -- 'payment' | 'expense' | 'payout' | 'order' ...
    external_ref  TEXT,
    raw_payload   JSONB NOT NULL,
    received_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    status        TEXT NOT NULL DEFAULT 'received'
);

CREATE TABLE extractions (
    id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ingest_event_id   BIGINT NOT NULL REFERENCES ingest_events(id),
    fields            JSONB NOT NULL,              -- counterparty, amount, date, reference, period...
    confidence        NUMERIC(4,3),
    model             TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE categorizations (
    id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    extraction_id     BIGINT NOT NULL REFERENCES extractions(id),
    category_id       BIGINT REFERENCES categories(id),
    confidence        NUMERIC(4,3),
    method            TEXT CHECK (method IN ('rule','rag','agent')),
    rationale         TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE reconciliations (
    id                BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    extraction_id     BIGINT NOT NULL REFERENCES extractions(id),
    expected_ref      TEXT,                        -- e.g. rent_schedule id it matched
    match_status      TEXT NOT NULL CHECK (match_status IN ('matched','partial','unmatched','duplicate')),
    discrepancy       NUMERIC(14,2),
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE anomalies (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source        TEXT NOT NULL,
    entity_type   TEXT NOT NULL,                   -- 'rent_schedule' | 'payment' | 'expense' | 'payout'
    entity_ref    TEXT NOT NULL,
    type          TEXT NOT NULL,                   -- late_rent | missing_rent | duplicate_payment |
                                                   -- zombie_expense | miscategorization | recon_gap |
                                                   -- zombie_subscription | margin_leak
    severity      TEXT NOT NULL CHECK (severity IN ('low','medium','high')),
    amount_impact NUMERIC(14,2),                   -- the money at stake 
    explanation   TEXT,                            -- the agent's reasoning, human-readable
    suggested_action TEXT,
    status        TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','escalated','resolved')),
    detected_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE audit_log (
    id            BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    actor         TEXT NOT NULL,                   -- 'system' | 'agent' | 'human'
    action        TEXT NOT NULL,
    entity_type   TEXT,
    entity_ref    TEXT,
    detail        JSONB,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Helpful indexes
CREATE INDEX idx_rent_schedule_contract ON rent_schedule(contract_id, period);
CREATE INDEX idx_payments_contract ON payments(contract_id, paid_date);
CREATE INDEX idx_anomalies_status ON anomalies(status, severity);
CREATE INDEX idx_ingest_source ON ingest_events(source, doc_type);
