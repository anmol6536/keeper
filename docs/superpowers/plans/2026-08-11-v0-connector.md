# Personal Data Store v0 Connector Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stand up a working local v0 of the personal data store — Postgres+pgvector in Docker, a Python MCP connector exposing the endpoints from PLAN.md §4, registerable as a Claude MCP connector — so the write/search/fetch loop can be exercised conversationally.

**Architecture:** A `db` container (`pgvector/pgvector:pg16`) with data bind-mounted to `./data/postgres` and schema bootstrapped from `./data/init/001_schema.sql`. A `connector` container running a Python MCP server (`mcp` SDK, streamable-HTTP transport) that talks to Postgres via `psycopg` and to Voyage AI for embeddings. Business logic (`tools/types.py`, `tools/entries.py`) is written as plain functions taking an explicit `conn` argument, so it's testable without going through the MCP transport; `server.py` wires those functions up as MCP tools.

**Tech Stack:** Python 3.12, `mcp` (official SDK), `psycopg[binary]` (v3), `pgvector` (Python package), `voyageai`, `python-dotenv`, `pytest`. Docker + Docker Compose. Postgres 16 + pgvector extension.

## Global Constraints

- Schema, endpoint list, and business rules are exactly as specified in `PLAN.md` §3–§5 — do not deviate (e.g. additive-only schema evolution, soft deletes, confidence threshold).
- Embeddings: Voyage AI, `output_dimension=768` to match `VECTOR(768)` (per design doc).
- Postgres data + init SQL live under `./data`, bind-mounted via absolute path (per design doc) — never a Docker-managed named volume.
- `VOYAGE_API_KEY` and DB credentials come from a gitignored `.env` — never hardcoded, never committed.
- v0 stays local-only: plain HTTP, no TLS, no bearer-token auth (per PLAN.md §6 — deferred to v1).
- pip + `requirements.txt` for dependencies (per design doc) — no poetry/uv.

---

## File Structure

```
keeper/
├── PLAN.md
├── docker-compose.yml
├── .env                       # gitignored
├── .env.example
├── .gitignore
├── data/
│   ├── postgres/               # bind-mounted pg data dir
│   └── init/
│       └── 001_schema.sql
└── connector/
    ├── Dockerfile
    ├── requirements.txt
    ├── server.py
    ├── db.py
    ├── embeddings.py
    ├── tools/
    │   ├── __init__.py
    │   ├── types.py
    │   └── entries.py
    └── tests/
        ├── conftest.py
        ├── test_db.py
        ├── test_embeddings.py
        ├── test_types.py
        └── test_entries.py
```

---

### Task 1: Project scaffolding, Docker Compose, and Postgres schema

**Files:**
- Create: `.gitignore`
- Create: `.env.example`
- Create: `data/init/001_schema.sql`
- Create: `docker-compose.yml`

**Interfaces:**
- Produces: a running `db` service reachable at `postgresql://keeper:<password>@localhost:5432/keeper` from the host, and at `postgresql://keeper:<password>@db:5432/keeper` from other containers on the compose network. Env vars later tasks rely on: `DATABASE_URL`, `VOYAGE_API_KEY`.

- [ ] **Step 1: Write `.gitignore`**

```
.env
data/postgres/
__pycache__/
*.pyc
.pytest_cache/
```

- [ ] **Step 2: Write `.env.example`**

```
POSTGRES_USER=keeper
POSTGRES_PASSWORD=changeme
POSTGRES_DB=keeper
DATABASE_URL=postgresql://keeper:changeme@db:5432/keeper
VOYAGE_API_KEY=
```

- [ ] **Step 3: Copy it to a real `.env` with a real password**

```bash
cp .env.example .env
```

Edit `.env`: set a real `POSTGRES_PASSWORD`, mirror it into `DATABASE_URL`, and paste in a real `VOYAGE_API_KEY` from voyageai.com.

- [ ] **Step 4: Write `data/init/001_schema.sql`** — the exact schema and seed data from PLAN.md §3

```sql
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
    embedding       VECTOR(768),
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
```

- [ ] **Step 5: Write `docker-compose.yml`**

```yaml
services:
  db:
    image: pgvector/pgvector:pg16
    restart: unless-stopped
    environment:
      POSTGRES_USER: ${POSTGRES_USER}
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD}
      POSTGRES_DB: ${POSTGRES_DB}
    volumes:
      - ${PWD}/data/postgres:/var/lib/postgresql/data
      - ${PWD}/data/init:/docker-entrypoint-initdb.d
    ports:
      - "5432:5432"
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U ${POSTGRES_USER} -d ${POSTGRES_DB}"]
      interval: 5s
      timeout: 5s
      retries: 10

  connector:
    build: ./connector
    restart: unless-stopped
    depends_on:
      db:
        condition: service_healthy
    environment:
      DATABASE_URL: ${DATABASE_URL}
      VOYAGE_API_KEY: ${VOYAGE_API_KEY}
    ports:
      - "8000:8000"
```

- [ ] **Step 6: Bring up the `db` service only and confirm the schema loaded**

```bash
mkdir -p data/postgres
docker compose up -d db
sleep 5
docker compose exec db psql -U keeper -d keeper -c "\dt"
```

Expected: lists `type_registry`, `types`, `entries`, `forecasts`, `tokens`.

```bash
docker compose exec db psql -U keeper -d keeper -c "SELECT type_name FROM type_registry ORDER BY type_name;"
```

Expected: the 9 seeded rows (`bloodwork`, `decision`, `doc`, `event`, `forecast`, `meal`, `note`, `vitals`, `workout`).

- [ ] **Step 7: Commit**

```bash
git add .gitignore .env.example data/init docker-compose.yml
git commit -m "Add Docker Compose stack and Postgres schema

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 2: DB connection layer

**Files:**
- Create: `connector/requirements.txt`
- Create: `connector/db.py`
- Create: `connector/tests/conftest.py`
- Test: `connector/tests/test_db.py`

**Interfaces:**
- Consumes: `DATABASE_URL` env var (from Task 1's `.env`).
- Produces: `db.get_connection() -> psycopg.Connection` (context manager, autocommit off, pgvector adapter registered) — every later task's tools call this.

- [ ] **Step 1: Write `connector/requirements.txt`**

```
mcp
psycopg[binary]>=3.1
pgvector>=0.3
voyageai
python-dotenv
pytest
```

- [ ] **Step 2: Write `connector/db.py`**

```python
import os
from contextlib import contextmanager

import psycopg
from pgvector.psycopg import register_vector


@contextmanager
def get_connection():
    """Yield a psycopg connection with the pgvector type adapter registered.

    Autocommit is off: callers must commit explicitly on success. The
    connection is always closed on exit; on an unhandled exception the
    transaction is rolled back.
    """
    conn = psycopg.connect(os.environ["DATABASE_URL"])
    register_vector(conn)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
```

- [ ] **Step 3: Write `connector/tests/conftest.py`** — loads `.env` from the repo root so tests can hit the real `db` container

```python
import pathlib
import sys

from dotenv import load_dotenv

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
load_dotenv(REPO_ROOT / ".env")

sys.path.insert(0, str(REPO_ROOT / "connector"))
```

- [ ] **Step 4: Write the failing test `connector/tests/test_db.py`**

```python
from db import get_connection


def test_connection_round_trip():
    with get_connection() as conn:
        cur = conn.execute("SELECT 1")
        assert cur.fetchone() == (1,)


def test_type_registry_seeded():
    with get_connection() as conn:
        cur = conn.execute("SELECT count(*) FROM type_registry")
        assert cur.fetchone()[0] == 9
```

- [ ] **Step 5: Install deps and run the test to confirm it passes against the running `db` container**

```bash
cd connector
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cd ..
pytest connector/tests/test_db.py -v
```

Expected: both tests PASS (requires `docker compose up -d db` from Task 1 still running).

- [ ] **Step 6: Commit**

```bash
git add connector/requirements.txt connector/db.py connector/tests/conftest.py connector/tests/test_db.py
git commit -m "Add DB connection layer with pgvector adapter

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 3: Embeddings wrapper

**Files:**
- Create: `connector/embeddings.py`
- Test: `connector/tests/test_embeddings.py`

**Interfaces:**
- Consumes: `VOYAGE_API_KEY` env var.
- Produces: `embeddings.embed_text(text: str) -> list[float]` (length 768) — used by `tools/entries.py` in Task 5.

- [ ] **Step 1: Write the failing test `connector/tests/test_embeddings.py`** (mocks the network call — no real API hit in tests)

```python
from unittest.mock import MagicMock, patch

from embeddings import embed_text


def test_embed_text_calls_voyage_with_768_dims():
    fake_response = MagicMock()
    fake_response.embeddings = [[0.1] * 768]

    with patch("embeddings._client") as mock_client:
        mock_client.embed.return_value = fake_response
        result = embed_text("felt tired after the ride")

    mock_client.embed.assert_called_once_with(
        texts=["felt tired after the ride"],
        model="voyage-4-lite",
        output_dimension=768,
    )
    assert result == [0.1] * 768
```

- [ ] **Step 2: Run it to verify it fails**

```bash
pytest connector/tests/test_embeddings.py -v
```

Expected: FAIL — `ModuleNotFoundError: No module named 'embeddings'`.

- [ ] **Step 3: Write `connector/embeddings.py`**

```python
import os

import voyageai

_client = voyageai.Client(api_key=os.environ["VOYAGE_API_KEY"])


def embed_text(text: str) -> list[float]:
    """Embed a single string to a 768-dim vector via Voyage AI (voyage-4-lite)."""
    response = _client.embed(
        texts=[text],
        model="voyage-4-lite",
        output_dimension=768,
    )
    return response.embeddings[0]
```

- [ ] **Step 4: Run the test to verify it passes**

```bash
pytest connector/tests/test_embeddings.py -v
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add connector/embeddings.py connector/tests/test_embeddings.py
git commit -m "Add Voyage AI embeddings wrapper

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 4: Type-registry tools

**Files:**
- Create: `connector/tools/__init__.py` (empty)
- Create: `connector/tools/types.py`
- Test: `connector/tests/test_types.py`

**Interfaces:**
- Consumes: `db.get_connection()` from Task 2.
- Produces (called directly by tests, and wired into MCP tools in Task 6):
  - `list_types_impl(conn) -> list[dict]`
  - `add_type_impl(conn, type_name: str, description: str, initial_fields: dict) -> dict`
  - `get_schema_impl(conn, type_name: str, version: str | int = "latest") -> dict`
  - `get_all_schemas_impl(conn, type_name: str) -> list[dict]`
  - `update_schema_impl(conn, type_name: str, new_fields: dict) -> dict`
  - `get_keys_impl(conn, type_name: str) -> list[str]`

- [ ] **Step 1: Write the failing tests `connector/tests/test_types.py`**

```python
import uuid

import pytest

from db import get_connection
from tools.types import (
    add_type_impl,
    get_all_schemas_impl,
    get_keys_impl,
    get_schema_impl,
    list_types_impl,
    update_schema_impl,
)


@pytest.fixture
def test_type_name():
    """A throwaway type_name, cleaned up after the test."""
    name = f"test_{uuid.uuid4().hex[:8]}"
    yield name
    with get_connection() as conn:
        conn.execute("DELETE FROM types WHERE type_name = %s", (name,))
        conn.execute("DELETE FROM type_registry WHERE type_name = %s", (name,))


def test_list_types_includes_seeded_rows():
    with get_connection() as conn:
        result = list_types_impl(conn)
    names = {row["type_name"] for row in result}
    assert "meal" in names
    assert "workout" in names


def test_add_type_creates_v1(test_type_name):
    with get_connection() as conn:
        add_type_impl(
            conn,
            type_name=test_type_name,
            description="a test type",
            initial_fields={"foo": "text"},
        )
        schema = get_schema_impl(conn, test_type_name)
    assert schema["version"] == 1
    assert schema["fields"] == {"foo": "text"}


def test_update_schema_bumps_version_and_keeps_history(test_type_name):
    with get_connection() as conn:
        add_type_impl(conn, test_type_name, "a test type", {"foo": "text"})
        update_schema_impl(conn, test_type_name, {"bar": "number"})
        latest = get_schema_impl(conn, test_type_name)
        history = get_all_schemas_impl(conn, test_type_name)

    assert latest["version"] == 2
    assert latest["fields"] == {"foo": "text", "bar": "number"}
    assert len(history) == 2
    assert {h["version"] for h in history} == {1, 2}


def test_get_keys_returns_flat_field_list(test_type_name):
    with get_connection() as conn:
        add_type_impl(conn, test_type_name, "a test type", {"foo": "text"})
        update_schema_impl(conn, test_type_name, {"bar": "number"})
        keys = get_keys_impl(conn, test_type_name)

    assert set(keys) == {"foo", "bar"}
```

- [ ] **Step 2: Run to verify failure**

```bash
pytest connector/tests/test_types.py -v
```

Expected: FAIL — `ModuleNotFoundError: No module named 'tools'`.

- [ ] **Step 3: Write `connector/tools/__init__.py`** (empty file)

- [ ] **Step 4: Write `connector/tools/types.py`**

```python
def list_types_impl(conn) -> list[dict]:
    cur = conn.execute(
        """
        SELECT tr.type_name, tr.description, t.version AS latest_version
        FROM type_registry tr
        LEFT JOIN types t ON t.type_name = tr.type_name AND t.is_latest = TRUE
        WHERE tr.archived_at IS NULL
        ORDER BY tr.type_name
        """
    )
    cols = [d.name for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def add_type_impl(conn, type_name: str, description: str, initial_fields: dict) -> dict:
    conn.execute(
        "INSERT INTO type_registry (type_name, description) VALUES (%s, %s)",
        (type_name, description),
    )
    conn.execute(
        """
        INSERT INTO types (type_name, version, is_latest, fields)
        VALUES (%s, 1, TRUE, %s)
        """,
        (type_name, psycopg_json(initial_fields)),
    )
    return get_schema_impl(conn, type_name)


def get_schema_impl(conn, type_name: str, version="latest") -> dict:
    if version == "latest":
        cur = conn.execute(
            "SELECT type_name, version, fields FROM types WHERE type_name = %s AND is_latest = TRUE",
            (type_name,),
        )
    else:
        cur = conn.execute(
            "SELECT type_name, version, fields FROM types WHERE type_name = %s AND version = %s",
            (type_name, version),
        )
    row = cur.fetchone()
    if row is None:
        raise ValueError(f"No schema found for type_name={type_name!r} version={version!r}")
    return {"type_name": row[0], "version": row[1], "fields": row[2]}


def get_all_schemas_impl(conn, type_name: str) -> list[dict]:
    cur = conn.execute(
        "SELECT type_name, version, fields FROM types WHERE type_name = %s ORDER BY version",
        (type_name,),
    )
    return [{"type_name": r[0], "version": r[1], "fields": r[2]} for r in cur.fetchall()]


def update_schema_impl(conn, type_name: str, new_fields: dict) -> dict:
    current = get_schema_impl(conn, type_name)
    merged_fields = {**current["fields"], **new_fields}
    new_version = current["version"] + 1

    conn.execute(
        "UPDATE types SET is_latest = FALSE WHERE type_name = %s AND is_latest = TRUE",
        (type_name,),
    )
    conn.execute(
        """
        INSERT INTO types (type_name, version, is_latest, fields)
        VALUES (%s, %s, TRUE, %s)
        """,
        (type_name, new_version, psycopg_json(merged_fields)),
    )
    return get_schema_impl(conn, type_name)


def get_keys_impl(conn, type_name: str) -> list[str]:
    schemas = get_all_schemas_impl(conn, type_name)
    keys: set[str] = set()
    for schema in schemas:
        keys.update(schema["fields"].keys())
    return sorted(keys)


def psycopg_json(value: dict):
    from psycopg.types.json import Json

    return Json(value)
```

- [ ] **Step 5: Run the tests to verify they pass**

```bash
pytest connector/tests/test_types.py -v
```

Expected: all 5 PASS.

- [ ] **Step 6: Commit**

```bash
git add connector/tools/__init__.py connector/tools/types.py connector/tests/test_types.py
git commit -m "Add type-registry tools (list/add/get/update schema, get_keys)

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 5: Entry tools — write, get_by_id, fetch

**Files:**
- Create: `connector/tools/entries.py`
- Test: `connector/tests/test_entries.py`

**Interfaces:**
- Consumes: `db.get_connection()` (Task 2), `embeddings.embed_text()` (Task 3), `tools.types.get_schema_impl()` (Task 4).
- Produces:
  - `write_impl(conn, type_name, payload, summary, confidence, occurred_at, entry_id=None) -> dict`
  - `get_by_id_impl(conn, entry_id) -> dict | None`
  - `fetch_impl(conn, types, date_from, date_to) -> list[dict]`

Note on `write_impl`'s `entry_id` param: PLAN.md §5 requires corrections to update the existing row in place rather than append a duplicate, but PLAN.md §4's `write()` signature doesn't show how the caller identifies which row to update. This plan resolves that gap by adding an optional `entry_id`: omitted → insert; provided → update that row's `payload`/`summary`/`confidence`/`embedding`/`updated_at` while leaving `occurred_at` untouched unless explicitly passed. This is additive to the documented signature, not a deviation from the business rule.

- [ ] **Step 1: Write the failing tests `connector/tests/test_entries.py`**

```python
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from db import get_connection
from tools.entries import fetch_impl, get_by_id_impl, write_impl


@pytest.fixture
def cleanup_entries():
    ids = []
    yield ids
    if ids:
        with get_connection() as conn:
            conn.execute("DELETE FROM entries WHERE id = ANY(%s)", (ids,))


def test_write_inserts_new_entry(cleanup_entries):
    occurred = datetime.now(timezone.utc)
    with get_connection() as conn:
        result = write_impl(
            conn,
            type_name="note",
            payload={"text": "felt great today"},
            summary="felt great today",
            confidence=95,
            occurred_at=occurred,
        )
        cleanup_entries.append(result["id"])
        fetched = get_by_id_impl(conn, result["id"])

    assert fetched["type_name"] == "note"
    assert fetched["payload"] == {"text": "felt great today"}
    assert fetched["confidence"] == 95
    assert fetched["embedding"] is not None
    assert len(fetched["embedding"]) == 768


def test_write_with_entry_id_updates_in_place(cleanup_entries):
    occurred = datetime.now(timezone.utc)
    with get_connection() as conn:
        first = write_impl(
            conn,
            type_name="note",
            payload={"text": "tired"},
            summary="tired",
            confidence=90,
            occurred_at=occurred,
        )
        cleanup_entries.append(first["id"])

        write_impl(
            conn,
            type_name="note",
            payload={"text": "tired, corrected: actually energized"},
            summary="energized",
            confidence=95,
            occurred_at=occurred,
            entry_id=first["id"],
        )

        cur = conn.execute("SELECT count(*) FROM entries WHERE id = %s", (first["id"],))
        count = cur.fetchone()[0]
        fetched = get_by_id_impl(conn, first["id"])

    assert count == 1  # updated in place, not duplicated
    assert fetched["payload"]["text"] == "tired, corrected: actually energized"
    assert fetched["occurred_at"] == occurred.replace(microsecond=fetched["occurred_at"].microsecond)


def test_get_by_id_returns_none_for_missing():
    with get_connection() as conn:
        result = get_by_id_impl(conn, uuid.uuid4())
    assert result is None


def test_fetch_filters_by_type_and_date_range(cleanup_entries):
    now = datetime.now(timezone.utc)
    with get_connection() as conn:
        in_range = write_impl(
            conn, "note", {"text": "in range"}, "in range", 90, now,
        )
        out_of_range = write_impl(
            conn, "note", {"text": "out of range"}, "out of range", 90,
            now - timedelta(days=30),
        )
        cleanup_entries += [in_range["id"], out_of_range["id"]]

        results = fetch_impl(
            conn,
            types=["note"],
            date_from=now - timedelta(days=1),
            date_to=now + timedelta(days=1),
        )

    result_ids = {r["id"] for r in results}
    assert in_range["id"] in result_ids
    assert out_of_range["id"] not in result_ids
```

- [ ] **Step 2: Run to verify failure**

```bash
pytest connector/tests/test_entries.py -v
```

Expected: FAIL — `ModuleNotFoundError: No module named 'tools.entries'`.

- [ ] **Step 3: Write `connector/tools/entries.py`**

```python
from psycopg.types.json import Json

from embeddings import embed_text
from tools.types import get_schema_impl

_ENTRY_COLUMNS = (
    "id", "type_name", "schema_version", "payload", "summary",
    "embedding", "confidence", "occurred_at", "updated_at", "created_at",
)


def _row_to_dict(row) -> dict:
    d = dict(zip(_ENTRY_COLUMNS, row))
    if d["embedding"] is not None:
        d["embedding"] = list(d["embedding"])
    return d


def write_impl(conn, type_name, payload, summary, confidence, occurred_at, entry_id=None) -> dict:
    schema = get_schema_impl(conn, type_name)
    embedding = embed_text(summary) if summary else None

    if entry_id is None:
        cur = conn.execute(
            f"""
            INSERT INTO entries
                (type_name, schema_version, payload, summary, embedding, confidence, occurred_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            RETURNING {", ".join(_ENTRY_COLUMNS)}
            """,
            (type_name, schema["version"], Json(payload), summary, embedding, confidence, occurred_at),
        )
    else:
        cur = conn.execute(
            f"""
            UPDATE entries
            SET payload = %s, summary = %s, embedding = %s, confidence = %s, updated_at = now()
            WHERE id = %s
            RETURNING {", ".join(_ENTRY_COLUMNS)}
            """,
            (Json(payload), summary, embedding, confidence, entry_id),
        )
    row = cur.fetchone()
    if row is None:
        raise ValueError(f"No entry found with id={entry_id!r} to update")
    return _row_to_dict(row)


def get_by_id_impl(conn, entry_id) -> dict | None:
    cur = conn.execute(
        f"SELECT {', '.join(_ENTRY_COLUMNS)} FROM entries WHERE id = %s AND deleted_at IS NULL",
        (entry_id,),
    )
    row = cur.fetchone()
    return _row_to_dict(row) if row else None


def fetch_impl(conn, types: list[str], date_from, date_to) -> list[dict]:
    cur = conn.execute(
        f"""
        SELECT {', '.join(_ENTRY_COLUMNS)} FROM entries
        WHERE type_name = ANY(%s)
          AND occurred_at BETWEEN %s AND %s
          AND deleted_at IS NULL
        ORDER BY occurred_at DESC
        """,
        (types, date_from, date_to),
    )
    return [_row_to_dict(row) for row in cur.fetchall()]
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
pytest connector/tests/test_entries.py -v
```

Expected: all 4 PASS.

- [ ] **Step 5: Commit**

```bash
git add connector/tools/entries.py connector/tests/test_entries.py
git commit -m "Add entry tools: write, get_by_id, fetch

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 6: Entry tools — search

**Files:**
- Modify: `connector/tools/entries.py`
- Modify: `connector/tests/test_entries.py`

**Interfaces:**
- Produces: `search_impl(conn, types=None, date_from=None, date_to=None, filters=None, query_text=None, limit=20) -> list[dict]`

- [ ] **Step 1: Add the failing tests to `connector/tests/test_entries.py`**

```python
from tools.entries import search_impl


def test_search_structured_filter_only(cleanup_entries):
    with get_connection() as conn:
        match = write_impl(
            conn, "workout", {"activity": "cycling", "distance_km": 40},
            "40km ride", 95, datetime.now(timezone.utc),
        )
        no_match = write_impl(
            conn, "workout", {"activity": "running", "distance_km": 5},
            "5km run", 95, datetime.now(timezone.utc),
        )
        cleanup_entries += [match["id"], no_match["id"]]

        results = search_impl(conn, types=["workout"], filters={"activity": "cycling"})

    result_ids = {r["id"] for r in results}
    assert match["id"] in result_ids
    assert no_match["id"] not in result_ids


def test_search_semantic_ranks_by_similarity(cleanup_entries):
    with get_connection() as conn:
        relevant = write_impl(
            conn, "note", {"text": "felt exhausted and drained all day"},
            "felt exhausted and drained all day", 95, datetime.now(timezone.utc),
        )
        unrelated = write_impl(
            conn, "note", {"text": "excited about the new project launch"},
            "excited about the new project launch", 95, datetime.now(timezone.utc),
        )
        cleanup_entries += [relevant["id"], unrelated["id"]]

        results = search_impl(conn, types=["note"], query_text="low energy, tired")

    result_ids = [r["id"] for r in results]
    assert relevant["id"] in result_ids
    # semantic ranking: the relevant entry should rank above the unrelated one
    assert result_ids.index(relevant["id"]) < result_ids.index(unrelated["id"])
```

- [ ] **Step 2: Run to verify failure**

```bash
pytest connector/tests/test_entries.py -v -k search
```

Expected: FAIL — `ImportError: cannot import name 'search_impl'`.

- [ ] **Step 3: Add `search_impl` to `connector/tools/entries.py`**

```python
def search_impl(
    conn,
    types: list[str] | None = None,
    date_from=None,
    date_to=None,
    filters: dict | None = None,
    query_text: str | None = None,
    limit: int = 20,
) -> list[dict]:
    where = ["deleted_at IS NULL"]
    params: list = []

    if types:
        where.append("type_name = ANY(%s)")
        params.append(types)
    if date_from is not None:
        where.append("occurred_at >= %s")
        params.append(date_from)
    if date_to is not None:
        where.append("occurred_at <= %s")
        params.append(date_to)
    if filters:
        where.append("payload @> %s")
        params.append(Json(filters))

    where_clause = " AND ".join(where)

    if query_text:
        embedding = embed_text(query_text)
        params.append(embedding)  # for ORDER BY
        params.append(limit)
        sql = f"""
            SELECT {', '.join(_ENTRY_COLUMNS)} FROM entries
            WHERE {where_clause}
            ORDER BY embedding <=> %s
            LIMIT %s
        """
    else:
        params.append(limit)
        sql = f"""
            SELECT {', '.join(_ENTRY_COLUMNS)} FROM entries
            WHERE {where_clause}
            ORDER BY occurred_at DESC
            LIMIT %s
        """

    cur = conn.execute(sql, params)
    return [_row_to_dict(row) for row in cur.fetchall()]
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
pytest connector/tests/test_entries.py -v
```

Expected: all PASS (6 total in this file).

- [ ] **Step 5: Commit**

```bash
git add connector/tools/entries.py connector/tests/test_entries.py
git commit -m "Add search_impl: structured filter + semantic similarity

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 7: MCP server wiring

**Files:**
- Create: `connector/server.py`
- Create: `connector/Dockerfile`

**Interfaces:**
- Consumes: every `*_impl` function from Tasks 4–6.
- Produces: a running MCP server exposing `list_types`, `add_type`, `get_schema`, `get_all_schemas`, `update_schema`, `get_keys`, `write`, `fetch`, `search`, `get_by_id` as MCP tools over streamable-HTTP on port 8000.

- [ ] **Step 1: Write `connector/server.py`**

```python
from datetime import datetime

from mcp.server.fastmcp import FastMCP

import db
from tools.entries import fetch_impl, get_by_id_impl, search_impl, write_impl
from tools.types import (
    add_type_impl,
    get_all_schemas_impl,
    get_keys_impl,
    get_schema_impl,
    list_types_impl,
    update_schema_impl,
)

mcp = FastMCP("keeper")


@mcp.tool()
def list_types() -> list[dict]:
    """List every registered type and its latest schema version."""
    with db.get_connection() as conn:
        return list_types_impl(conn)


@mcp.tool()
def add_type(type_name: str, description: str, initial_fields: dict) -> dict:
    """Register a brand-new type (creates schema v1)."""
    with db.get_connection() as conn:
        return add_type_impl(conn, type_name, description, initial_fields)


@mcp.tool()
def get_schema(type_name: str, version: str = "latest") -> dict:
    """Field definitions for a type/version."""
    with db.get_connection() as conn:
        return get_schema_impl(conn, type_name, version)


@mcp.tool()
def get_all_schemas(type_name: str) -> list[dict]:
    """Every schema version ever created for a type, for interpreting old entries."""
    with db.get_connection() as conn:
        return get_all_schemas_impl(conn, type_name)


@mcp.tool()
def update_schema(type_name: str, new_fields: dict) -> dict:
    """Additively add fields to a type's schema, bumping its version."""
    with db.get_connection() as conn:
        return update_schema_impl(conn, type_name, new_fields)


@mcp.tool()
def get_keys(type_name: str) -> list[str]:
    """Every field name ever used under a type, across all schema versions."""
    with db.get_connection() as conn:
        return get_keys_impl(conn, type_name)


@mcp.tool()
def write(
    type_name: str,
    payload: dict,
    summary: str,
    confidence: float,
    occurred_at: datetime,
    entry_id: str | None = None,
) -> dict:
    """Insert a new entry, or update an existing one in place if entry_id is given."""
    with db.get_connection() as conn:
        return write_impl(conn, type_name, payload, summary, confidence, occurred_at, entry_id)


@mcp.tool()
def fetch(types: list[str], date_from: datetime, date_to: datetime) -> list[dict]:
    """Raw entries for given types + date range."""
    with db.get_connection() as conn:
        return fetch_impl(conn, types, date_from, date_to)


@mcp.tool()
def search(
    types: list[str] | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    filters: dict | None = None,
    query_text: str | None = None,
) -> list[dict]:
    """Structured filter + optional semantic similarity search."""
    with db.get_connection() as conn:
        return search_impl(conn, types, date_from, date_to, filters, query_text)


@mcp.tool()
def get_by_id(entry_id: str) -> dict | None:
    """Fetch a specific entry by id."""
    with db.get_connection() as conn:
        return get_by_id_impl(conn, entry_id)


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
```

- [ ] **Step 2: Write `connector/Dockerfile`**

```dockerfile
FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000

CMD ["python", "server.py"]
```

- [ ] **Step 3: Build and run the full stack**

```bash
docker compose up -d --build
docker compose ps
```

Expected: both `db` and `connector` show `running`/`healthy`.

- [ ] **Step 4: Smoke-check the MCP endpoint responds**

```bash
curl -s -X POST http://localhost:8000/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

Expected: a JSON-RPC response listing the 9 registered tools (`list_types`, `add_type`, `get_schema`, `get_all_schemas`, `update_schema`, `get_keys`, `write`, `fetch`, `search`, `get_by_id`).

- [ ] **Step 5: Commit**

```bash
git add connector/server.py connector/Dockerfile
git commit -m "Add MCP server wiring all tools over streamable-HTTP

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 8: README and MCP connector registration

**Files:**
- Create: `README.md`

**Interfaces:** None — documentation only.

- [ ] **Step 1: Write `README.md`**

```markdown
# keeper

Personal data store — see `PLAN.md` for the full spec and
`docs/superpowers/specs/2026-08-11-v0-connector-design.md` for implementation decisions.

## Run locally

1. `cp .env.example .env` and fill in `POSTGRES_PASSWORD` (mirrored into `DATABASE_URL`) and
   `VOYAGE_API_KEY` (from voyageai.com).
2. `mkdir -p data/postgres`
3. `docker compose up -d --build`
4. Confirm both services are healthy: `docker compose ps`

Postgres data and init SQL live under `./data` in this repo — no Docker volume hunting required.

## Register as a Claude MCP connector

In Claude's connector settings, add a new remote MCP connector pointing at:

```
http://<this-machine's-local-IP>:8000/mcp
```

No auth token in v0 (local network only, per PLAN.md §6 — bearer-token auth arrives in v1 when
this moves to a public VM).

## Run tests

```bash
cd connector && python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt
cd ..
pytest connector/tests -v
```

Tests run against the real `db` container (`docker compose up -d db`), not a mock — they create
and clean up their own throwaway rows.
```

- [ ] **Step 2: Commit**

```bash
git add README.md
git commit -m "Add README with setup and MCP registration instructions

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

## Self-Review Notes

- **Spec coverage:** all PLAN.md §4 endpoints implemented (Tasks 4–6); §3 schema exactly reflected in `001_schema.sql` (Task 1); §5 corrections rule handled via `write`'s optional `entry_id` (documented deviation from the literal signature, justified above); §6 v0 auth posture (no TLS/token) matched in Task 7/8; data location + absolute-path bind mount per design doc (Task 1).
- **Not implemented (intentionally, matches spec scope):** `forecasts` table CRUD — PLAN.md §4's endpoint table doesn't list forecast-specific endpoints, and PLAN.md §9 doesn't flag this as in-scope for v0 either. Leaving it for a follow-up spec once the core loop is validated, consistent with PLAN.md §8's rollout order.
- **Placeholder scan:** none found — every step has runnable code and exact commands.
- **Type consistency:** `_ENTRY_COLUMNS` tuple in `entries.py` is the single source of truth used by `write_impl`, `get_by_id_impl`, `fetch_impl`, and `search_impl` — no drift risk. `get_schema_impl`'s return shape (`{"type_name", "version", "fields"}`) is used identically in `types.py` and consumed identically in `entries.py`'s `write_impl`.
