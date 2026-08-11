# Personal Data Store — v0 Connector Implementation Design

Date: 2026-08-11
Status: Approved
Parent spec: [`PLAN.md`](../../../PLAN.md) (project spec v0 — architecture, schema, business rules)

## Purpose

This document fills in the implementation-level decisions PLAN.md leaves open, so v0 can be
scaffolded and built: language/tooling, embedding provider, and local data layout. It does not
restate anything already decided in PLAN.md (schema, endpoints, business rules) — read that first.

## Decisions

### Language & tooling
- **Python**, chosen for fluency and fit: official `mcp` SDK, straightforward `psycopg`/`pgvector`
  integration, dynamic typing suits the JSONB schema-registry pattern.
- **pip + `requirements.txt`** for dependency management — simplest option, no extra tooling.
- MCP transport: **streamable HTTP**, per PLAN.md §6/§8 v0 ("plain HTTP, local IP, no exposure risk").

### Embeddings
- **Voyage AI API** (`voyageai` Python SDK), called with `output_dimension=768` to match the
  `VECTOR(768)` column in PLAN.md §3.
- Rationale: negligible cost at this project's volume (personal log + query traffic, well under 1M
  tokens/year against 200M free tokens and $0.02–0.06/M pricing) vs. zero local infra to run/maintain.
- API key (`VOYAGE_API_KEY`) lives in a gitignored `.env`, loaded by Docker Compose — never
  hardcoded, never committed.

### Local data layout
- Postgres data directory and init SQL both live under `./data` in the project folder (not a
  Docker-managed volume under `/var/lib/docker/volumes/...`), so the raw files are directly
  browsable without hunting through Docker's internals.
- `docker-compose.yml` bind-mounts these via **absolute path**, resolved from the compose file's
  own location (e.g. `${PWD}/data/postgres`), so it works regardless of where Docker is invoked
  from.

## Directory Structure

```
keeper/
├── PLAN.md
├── docker-compose.yml
├── .env                      # VOYAGE_API_KEY, DB connection string (gitignored)
├── .env.example
├── data/
│   ├── postgres/              # bind-mounted pg data dir (absolute path in compose)
│   └── init/
│       └── 001_schema.sql     # tables from PLAN.md §3, run on first container start
├── connector/
│   ├── requirements.txt
│   ├── server.py               # MCP server entrypoint, registers tools from PLAN.md §4
│   ├── db.py                   # psycopg connection + query execution helpers
│   ├── embeddings.py           # Voyage AI wrapper (embed_text)
│   └── tools/                  # one module per endpoint group (types, entries, forecasts)
└── docs/
    └── superpowers/specs/      # this file and future design docs
```

## Services

`docker-compose.yml` defines two services:

1. **`db`** — `pgvector/pgvector:pg16` image. `./data/postgres` bind-mounted to
   `/var/lib/postgresql/data`; `./data/init` mounted to `/docker-entrypoint-initdb.d` (runs schema
   SQL once, on first init only — Postgres skips it on subsequent starts if the data dir is
   already populated).
2. **`connector`** — builds from `./connector`. Depends on `db`. Reads `VOYAGE_API_KEY` and the DB
   connection string from `.env`. Exposes the MCP HTTP port on the local network only (no public
   exposure in v0, per PLAN.md §6).

## Data Flow

Claude → MCP tool call over HTTP → `server.py` dispatches to the relevant tool function (per
PLAN.md §4 endpoint list) → `db.py` executes SQL against Postgres (schema-registry lookups, JSONB
writes, pgvector similarity search) → for `write`/`search` calls involving free text,
`embeddings.py` calls Voyage AI first to produce the vector → result returned to Claude as
structured JSON.

## Testing (v0)

No formal test suite required for v0 — the stated success criterion (PLAN.md §8) is exercising the
core loop (write, search, fetch) conversationally once registered as an MCP connector. A small set
of `pytest` smoke tests for the DB layer (insert/fetch round-trip against the schema) is worth
adding early so schema bugs surface before being debugged live in a conversation — not a full
coverage requirement.

## Addendum (2026-08-11, during Task 5 implementation)

- **Embedding dimension corrected: 768 → 1024.** Voyage AI's `voyage-4-lite` only accepts
  `output_dimension` in `{256, 512, 1024, 2048}` — 768 (this doc's original target) isn't a valid
  value and was discovered live during Task 5's test run. `entries.embedding` is `VECTOR(1024)`;
  `embeddings.py` passes `output_dimension=1024`. User confirmed 1024 as the right balance of
  quality vs. storage/index cost for this project's volume.
- **Seed data gap fixed: every registered type now gets an empty v1 schema.** PLAN.md §3's seed
  data populates `type_registry` (9 types) but never seeded matching rows in `types` (the
  versioned-schema table), so `write()` would have failed for every seeded type until `add_type`
  was called — but `add_type` is documented as being for brand-new types, not the 9 pre-registered
  ones. Fixed by seeding each of the 9 types with `fields: {}` as v1, consistent with the project's
  "structure discovered over time" design (PLAN.md §2) — fields accumulate additively via
  `update_schema` as they're actually used in conversation.

## Out of Scope (carried from PLAN.md §9)

Shorthand/templates, multi-client support, OAuth/SSO, automatic backfill parsing — none of these
are touched by this implementation design.
