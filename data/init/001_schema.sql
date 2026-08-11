CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS vector;

-- Canonical type names
CREATE TABLE type_registry (
    type_name     TEXT PRIMARY KEY,
    description   TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    archived_at   TIMESTAMPTZ
);

-- Versioned schema per type
CREATE TABLE types (
    id            SERIAL PRIMARY KEY,
    type_name     TEXT NOT NULL REFERENCES type_registry(type_name),
    version       INT NOT NULL DEFAULT 1,
    is_latest     BOOLEAN NOT NULL DEFAULT TRUE,
    fields        JSONB NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (type_name, version)
);
CREATE INDEX idx_types_latest ON types (type_name) WHERE is_latest = TRUE;

-- The actual data
CREATE TABLE entries (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    type_name       TEXT NOT NULL REFERENCES type_registry(type_name),
    schema_version  INT NOT NULL,
    payload         JSONB NOT NULL,
    summary         TEXT,
    embedding       VECTOR(1024),
    confidence      NUMERIC(5,2),
    occurred_at     TIMESTAMPTZ NOT NULL,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at      TIMESTAMPTZ
);
CREATE INDEX idx_entries_type ON entries (type_name);
CREATE INDEX idx_entries_occurred ON entries (occurred_at);
CREATE INDEX idx_entries_embedding ON entries USING ivfflat (embedding vector_cosine_ops);
CREATE INDEX idx_entries_payload ON entries USING gin (payload);

-- Predictions, cross-checked later
CREATE TABLE forecasts (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    type_name       TEXT NOT NULL REFERENCES type_registry(type_name),
    prediction      JSONB NOT NULL,
    summary         TEXT,
    target_date     TIMESTAMPTZ NOT NULL,
    resolved_at     TIMESTAMPTZ,
    actual_entry_id UUID REFERENCES entries(id),
    outcome_notes   TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Auth
CREATE TABLE tokens (
    id            SERIAL PRIMARY KEY,
    token_hash    TEXT NOT NULL UNIQUE,
    label         TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    revoked_at    TIMESTAMPTZ
);

INSERT INTO type_registry (type_name, description) VALUES
    ('bloodwork', 'Lab panel results - any biomarker panel'),
    ('meal', 'Food eaten - photo, description, or portion'),
    ('workout', 'Physical activity - cycling, gym, any exercise'),
    ('vitals', 'Passive metrics - steps, heart rate, weight, sleep'),
    ('note', 'Subjective/qualitative - mood, energy, how you''re feeling'),
    ('forecast', 'Prediction to be cross-checked later against real data'),
    ('decision', 'A decision made - work, personal, financial'),
    ('event', 'Something that happened - trip, milestone, appointment'),
    ('doc', 'Ingested document - PDF, report, any file-derived source');

-- Every registered type starts with an empty v1 schema. Structure is
-- discovered and reinforced over time (PLAN.md §2) — fields get added
-- additively via update_schema as Claude actually uses them in conversation.
INSERT INTO types (type_name, version, is_latest, fields)
SELECT type_name, 1, TRUE, '{}'::jsonb FROM type_registry;
