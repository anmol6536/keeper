# keeper

Personal data store — see `PLAN.md` for the full spec and
`docs/superpowers/specs/2026-08-11-v0-connector-design.md` for implementation decisions.

## Run locally

1. `cp .env.example .env` and fill in:
   - `POSTGRES_PASSWORD`
   - `VOYAGE_API_KEY` (from voyageai.com)

   **Note on database URLs:** This project uses two database environment variables, each with
   its own embedded copy of the password:
   - `DATABASE_URL` — used for host-side tools (pytest, CLI scripts run outside Docker) — points to `localhost:5455` (the host's remapped Postgres port)
   - `CONTAINER_DATABASE_URL` — injected into the `connector` container's environment — uses Docker-internal service-name resolution (`db:5432`, the container-internal port)

   **Important:** when you set `POSTGRES_PASSWORD`, you must also update the password embedded
   in the URL of **both** `DATABASE_URL` and `CONTAINER_DATABASE_URL` to match. If you only
   update `DATABASE_URL`, the `connector` container will fail to authenticate against Postgres
   and crash-loop (`restart: unless-stopped`).

2. `mkdir -p data/postgres`
3. `docker compose up -d --build`
4. Confirm both services are healthy: `docker compose ps`

Postgres data and init SQL live under `./data` in this repo — no Docker volume hunting required.

## Applying schema migrations

New files added to `data/init/` (like `002_queries.sql`) only run automatically the
first time a Postgres data directory is created — they will NOT run against an
already-initialized database. To apply a new migration file to an existing setup:

```bash
docker compose exec -T db psql -U keeper -d keeper < data/init/00N_migration_name.sql
```

Note: every `query_text` passed to the `search()` MCP tool is logged (inserted or
upserted) to the `queries` table added by `002_queries.sql`, for audit purposes and
to power near-identical-query embedding reuse.

## Register as a Claude MCP connector

In Claude's connector settings, add a new remote MCP connector pointing at:

```
https://assistant.anmol-gorakshakar.com/mcp
```

No token to paste into Claude's settings — the connector implements OAuth 2.1 itself (see
`docs/superpowers/specs/2026-08-11-oauth-connector-auth-design.md`). The first time Claude
connects, it opens a browser tab asking you to approve access with the `KEEPER_APPROVAL_SECRET`
value from your `.env`. This requires `KEEPER_PUBLIC_URL` to be set to a real, externally
reachable HTTPS URL — a purely local setup (no public domain) cannot complete the OAuth
handshake, since Claude's client needs to reach `/authorize`/`/token` directly.

## Run tests

```bash
cd connector && python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
cd ..
pytest connector/tests -v
```

Tests run against the real `db` container (`docker compose up -d db`), not a mock — they create
and clean up their own throwaway rows.
