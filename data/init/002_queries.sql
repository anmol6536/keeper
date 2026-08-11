CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE queries (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    query_text    TEXT NOT NULL UNIQUE,
    embedding     VECTOR(1024) NOT NULL,
    use_count     INT NOT NULL DEFAULT 1,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX idx_queries_trgm ON queries USING gin (query_text gin_trgm_ops);
