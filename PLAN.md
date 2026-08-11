# Personal Data Store — Project Spec (v0)

## 1. Purpose

A single, conversational, schema-discovering data store for personal history — health, work, decisions, predictions, subjective notes — that Claude reads from and writes to on Anmol's behalf. No app, no manual logging, no dashboard. Anmol talks, Claude structures and stores; Anmol asks, Claude queries and answers.

The core bet: logging survives long-term only if it requires zero behavior change. Talking to Claude is already a habit; opening an app or filling a form is not.

## 2. Core Design Decisions

- **Claude is the only interface.** Ingestion and querying both happen through conversation — mobile or desktop, no difference in experience.
- **One flexible table, semi-structured.** No per-type rigid schema designed up front. Structure is discovered and reinforced over time via a schema registry, not hardcoded.
- **Postgres + pgvector, single database.** No separate vector store (Chroma considered, rejected — adds a second source of truth to keep in sync for no real benefit). Structured filtering via JSONB/GIN, semantic search via pgvector similarity, same table.
- **Claude writes SQL; the connector executes it.** No custom DSL. One `search` function accepts optional structured filters (type, date range) plus optional free text for semantic ranking; the connector composes the SQL.
- **Local-first v0, server-hardened v1.** Stand up in Docker on local network first (plain HTTP, no exposure risk), validate the design, then move to a VM with Nginx, TLS, and real auth.
- **Trust model:** for the personal version, data lives wherever Anmol controls it (local VM he already runs for his site). For a hypothetical multi-client version, each client's data would live in their own iCloud/local file — the service never holds it at rest, only reaches in when invoked.

## 3. Database Schema

Five tables:

```sql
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
    summary         TEXT,                  -- embedding source text
    embedding       VECTOR(768),
    confidence      NUMERIC(5,2),          -- 0-100
    occurred_at     TIMESTAMPTZ NOT NULL,  -- when it happened
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at      TIMESTAMPTZ            -- soft delete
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
```

### Seed data — `type_registry`

Brevity constraint: type names are single words. Nine generic types, chosen to absorb variants rather than fragment into narrow ones:

```sql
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
```

## 4. Connector API (MCP endpoints)

| Endpoint | Purpose |
|---|---|
| `list_types()` | All registered types + latest version |
| `add_type(type_name, initial_fields)` | Register a brand-new type (creates v1) |
| `get_schema(type_name, version="latest")` | Field definitions for a type/version |
| `get_all_schemas(type_name)` | Every version ever created, for interpreting old entries |
| `update_schema(type_name, new_fields)` | Add fields to existing type; always additive, bumps version |
| `get_keys(type_name)` | Flat list of every field name ever used under a type — checked before adding a new field, to prevent near-duplicate keys (`hdl` vs `hdl_cholesterol`) |
| `write(type_name, payload, summary, confidence, occurred_at)` | Insert or update an entry |
| `fetch(types[], date_range)` | Raw entries for given types + date range; Claude does correlation/reasoning client-side, not the connector |
| `search(filters, query_text=None)` | Structured filter + optional semantic similarity search |
| `get_by_id(id)` | Fetch a specific entry |

Design principle: the connector stays dumb (execute, store, retrieve). All reasoning — correlation across types, unit conversion judgment, schema-field mapping — happens on Claude's side.

## 5. Business Rules / Edge Cases (resolved)

- **Corrections:** update the existing row in place (don't append a corrected duplicate). Two separate timestamps: `occurred_at` (when it happened) vs `updated_at` (when last touched) — a Wednesday correction to a Tuesday meal keeps `occurred_at` on Tuesday.
- **Confidence:** every entry has a confidence score. Never guess silently — if ambiguous, ask. If Anmol explicitly asks for an estimate, log it with honest confidence. If confidence <65–75%, don't log; push back unless overridden.
- **Deletion:** Anmol's own data is soft-deleted (marked inactive, recoverable) — never hard-deleted by default. (A hypothetical multi-client version would default to soft-delete too, for liability reasons.)
- **Conflicting sources:** if two sources disagree (e.g., bike computer vs. verbal mention), flag the discrepancy directly and ask which is correct; store whichever is confirmed.
- **Units:** auto-convert only when conversion confidence is ~99%+ (e.g., kg↔lb). Otherwise flag and ask rather than risk silently corrupting a value.
- **Schema drift / field naming:** Claude is the intelligent layer — recognizes that `HDL` and `HDL cholesterol` are the same field and maps onto the existing key rather than creating a new one. Distinct medical concepts (HDL, LDL, total cholesterol) are never inferred from each other or merged, even when related — only store what was actually measured.
- **Schema evolution:** versioned via `types.version` + `is_latest`. Always additive — never rename or remove a field that existing data depends on (backward compatibility preserved). New fields should be generic/reusable where possible, not narrowly named.
- **No shorthand in v0:** no "usual meal" templates or implicit shorthand resolution. Anmol spells things out each time. (Possible v2 feature.)
- **Vague/subjective input:** logged under `note` type as free text, not forced into a number. Confidence is naturally high here — Anmol is the authority on his own feelings, no measurement error involved.
- **Forecasts:** logged separately with a target date; when the date arrives, Claude cross-checks the prediction against the actual `entries` data and reports hit/miss. Not health-specific — applies to work predictions (VSE timelines, Bodhgriha metrics) too.

## 6. Security (v0 → v1)

- **v0 (local):** Docker container on local network, plain HTTP, reachable only via local IP. No meaningful exposure risk since it's not internet-facing.
- **v1 (hardened):** Move to existing VM (already hosting Anmol's site). Nginx in front for routing/TLS termination. Bearer token auth — token stored securely on Claude's side via MCP connector registration, never typed in chat, never in the URL. Subdomain (e.g. `health.<domain>.com`) is fine as a public address since the token — not the URL — is what gates access. OAuth 2.1 is the eventual spec-mandated standard for public-internet MCP servers, but unnecessary complexity for a single-user v0/v1 — deferred until/unless this becomes multi-user.

## 7. Mobile Compatibility

Confirmed: Claude's iOS/Android apps support remote MCP connectors, so once registered (via desktop/web settings), the connector works identically from voice/mobile conversations — no separate mobile-specific setup.

## 8. Rollout Plan

1. **v0:** Docker + Postgres + pgvector locally, connector over plain HTTP on local IP. Register as MCP connector, test core loop (write, search, fetch) conversationally.
2. **Backfill:** once schema/connector proven, ingest existing data — old bloodwork PDFs, health app exports, and (optionally) concrete data points pulled retroactively from past Claude conversations — so the store is useful from day one rather than starting empty.
3. **v1:** move to VM, add Nginx + TLS + bearer token, point subdomain at it.
4. **Automation:** scheduled pulls (piggybacking on existing scheduled-task infrastructure, e.g. morning brief) to fetch daily health deltas without manual prompting.
5. **Open source consideration:** the schema/connector pattern itself isn't proprietary — value is in the accumulated design decisions (edge case handling above), not the code. Possible candidate for open-sourcing once stable, rather than commercializing directly.

## 9. Explicitly Out of Scope (v0)

- Shorthand/template entries ("log my usual")
- Multi-client / multi-tenant support
- OAuth/SSO
- Automatic backfill parsing pipeline (manual/guided backfill only for now)