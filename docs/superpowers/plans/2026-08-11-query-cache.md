# Query Cache Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Log every semantic search query to a new `queries` table and reuse a past query's embedding (via Postgres trigram matching, no embedding call needed) whenever a close-enough match already exists — cutting Voyage API usage and giving a "what did I actually query" audit trail.

**Architecture:** A new `queries` table (query_text, embedding, use_count, timestamps) with a `pg_trgm` GIN index for fuzzy text matching. `search_impl` (in `connector/tools/entries.py`) transparently checks this table before calling Voyage, and always logs the query it was actually asked. A new standalone MCP tool, `get_known_query`, exposes the same lookup directly so Claude can check "have I asked this before" without triggering a full search.

**Tech Stack:** Same as the existing connector — psycopg3, pgvector, Postgres `pg_trgm` extension (new), pytest.

## Global Constraints

- Embedding vectors must never be returned in an MCP-facing response (established convention from the v0 connector — see `connector/tools/entries.py`'s `_row_to_dict`, which pops `embedding` before returning). `get_known_query`'s public return value must not include the raw embedding; only the internal reuse path may see it.
- SQL must be fully parameterized — no string interpolation of user-controlled values (matches the existing `search_impl` convention in the same file).
- Tests use the real, running Postgres DB (no mocking), except the one assertion that specifically needs to prove a network call did *not* happen (mock/spy `embeddings.embed_text` for that single test, per the design doc).
- The `db` Docker container is already running and healthy on host port 5455; a Python venv exists at `connector/.venv`. Use `./connector/.venv/bin/pytest` directly — do not `source activate` (blocked in the sandboxed environment).

---

## File Structure

```
keeper/
├── data/init/
│   └── 002_queries.sql          # new migration: queries table + pg_trgm + index
└── connector/
    ├── tools/
    │   └── queries.py            # new: _find_similar_query, get_known_query_impl, record_query_impl
    │   └── entries.py            # modified: search_impl calls into queries.py
    ├── server.py                 # modified: new get_known_query MCP tool
    └── tests/
        ├── test_queries.py       # new
        └── test_entries.py       # modified: one new test for cache-hit skipping embed_text
```

---

### Task 1: `queries` table migration

**Files:**
- Create: `data/init/002_queries.sql`

**Interfaces:**
- Produces: a `queries` table (`id UUID`, `query_text TEXT UNIQUE`, `embedding VECTOR(1024)`, `use_count INT`, `created_at TIMESTAMPTZ`, `last_used_at TIMESTAMPTZ`) with a `pg_trgm` GIN index on `query_text` — every later task's SQL depends on this exact shape.

- [ ] **Step 1: Write `data/init/002_queries.sql`**

```sql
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
```

- [ ] **Step 2: Apply it to the running database**

The `db` container's `docker-entrypoint-initdb.d` mechanism only runs on a *fresh* (empty) data
directory — it already ran once for `001_schema.sql` and won't pick up this new file
automatically. Apply it directly:

```bash
docker compose exec -T db psql -U keeper -d keeper < data/init/002_queries.sql
```

Expected output: `CREATE EXTENSION`, `CREATE TABLE`, `CREATE INDEX` (or `NOTICE:  extension
"pg_trgm" already exists, skipping` if it was already present — either is fine).

- [ ] **Step 3: Verify the table and index**

```bash
docker compose exec db psql -U keeper -d keeper -c "\d queries"
```

Expected: columns `id`, `query_text` (with a unique constraint), `embedding` (`vector(1024)`),
`use_count`, `created_at`, `last_used_at`, and an index `idx_queries_trgm` using `gin`.

```bash
docker compose exec db psql -U keeper -d keeper -c "\dx" | grep pg_trgm
```

Expected: a row showing the `pg_trgm` extension installed.

- [ ] **Step 4: Commit**

```bash
git add data/init/002_queries.sql
git commit -m "Add queries table migration (query cache + audit log)

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 2: `queries.py` — lookup and upsert logic

**Files:**
- Create: `connector/tools/queries.py`
- Test: `connector/tests/test_queries.py`

**Interfaces:**
- Consumes: `db.get_connection()` (existing, from `connector/db.py`).
- Produces:
  - `_find_similar_query(conn, query_text: str, threshold: float = 0.4) -> dict | None` — private,
    used internally by `search_impl` in Task 3. Returns `{"query_text", "embedding", "use_count",
    "last_used_at", "similarity"}` (embedding is a plain `list[float]`) for the best trigram match
    above `threshold`, or `None`.
  - `get_known_query_impl(conn, query_text: str, threshold: float = 0.4) -> dict | None` — public,
    used by the MCP tool in Task 4. Same lookup as `_find_similar_query`, but the returned dict
    never contains `embedding` (stripped before return, per the global constraint).
  - `record_query_impl(conn, query_text: str, embedding: list[float]) -> dict` — upserts a row.
    Exact-text repeat: bumps `use_count`, refreshes `last_used_at`, keeps the *original* embedding
    (never overwrites it). New text: inserts a fresh row with `use_count = 1`. Returns
    `{"query_text", "use_count", "last_used_at"}` (no embedding).

- [ ] **Step 1: Write the failing tests `connector/tests/test_queries.py`**

```python
import uuid

import pytest

from db import get_connection
from tools.queries import _find_similar_query, get_known_query_impl, record_query_impl


@pytest.fixture
def cleanup_queries():
    texts = []
    yield texts
    if texts:
        with get_connection() as conn:
            conn.execute("DELETE FROM queries WHERE query_text = ANY(%s)", (texts,))


def _fake_embedding(seed: float = 0.1) -> list[float]:
    return [seed] * 1024


def test_record_query_inserts_new_row(cleanup_queries):
    text = f"how has my sleep been {uuid.uuid4().hex[:8]}"
    cleanup_queries.append(text)
    with get_connection() as conn:
        result = record_query_impl(conn, text, _fake_embedding())

    assert result["query_text"] == text
    assert result["use_count"] == 1
    assert "embedding" not in result


def test_record_query_exact_repeat_upserts_not_duplicates(cleanup_queries):
    text = f"how has my sleep been {uuid.uuid4().hex[:8]}"
    cleanup_queries.append(text)
    with get_connection() as conn:
        record_query_impl(conn, text, _fake_embedding(0.1))
        second = record_query_impl(conn, text, _fake_embedding(0.9))  # different embedding on repeat

        cur = conn.execute("SELECT count(*) FROM queries WHERE query_text = %s", (text,))
        row_count = cur.fetchone()[0]

        cur = conn.execute("SELECT embedding FROM queries WHERE query_text = %s", (text,))
        stored_embedding = list(cur.fetchone()[0])

    assert row_count == 1
    assert second["use_count"] == 2
    # original embedding is kept, never overwritten by a repeat
    assert stored_embedding == _fake_embedding(0.1)


def test_find_similar_query_matches_close_text(cleanup_queries):
    original = f"how has my sleep quality been lately {uuid.uuid4().hex[:8]}"
    similar = original.replace("lately", "recently")  # close but not identical
    cleanup_queries.append(original)
    with get_connection() as conn:
        record_query_impl(conn, original, _fake_embedding(0.5))
        match = _find_similar_query(conn, similar, threshold=0.4)

    assert match is not None
    assert match["query_text"] == original
    assert match["embedding"] == _fake_embedding(0.5)


def test_find_similar_query_returns_none_below_threshold(cleanup_queries):
    text = f"totally unrelated seed text {uuid.uuid4().hex[:8]}"
    cleanup_queries.append(text)
    with get_connection() as conn:
        record_query_impl(conn, text, _fake_embedding())
        match = _find_similar_query(conn, "something completely different about tax filings", threshold=0.4)

    assert match is None


def test_get_known_query_impl_never_returns_embedding(cleanup_queries):
    text = f"query with embedding stripped {uuid.uuid4().hex[:8]}"
    cleanup_queries.append(text)
    with get_connection() as conn:
        record_query_impl(conn, text, _fake_embedding())
        result = get_known_query_impl(conn, text, threshold=0.4)

    assert result is not None
    assert "embedding" not in result
    assert result["query_text"] == text
```

- [ ] **Step 2: Run to verify failure**

```bash
./connector/.venv/bin/pytest connector/tests/test_queries.py -v
```

Expected: FAIL — `ModuleNotFoundError: No module named 'tools.queries'`.

- [ ] **Step 3: Write `connector/tools/queries.py`**

```python
from psycopg.types.json import Json  # noqa: F401  (kept for consistency with sibling modules)


def _find_similar_query(conn, query_text: str, threshold: float = 0.4) -> dict | None:
    """Best trigram-similarity match against past queries, above threshold.

    Returns the raw embedding (as a plain list[float]) for internal reuse by
    search_impl. Never call this directly from an MCP-facing tool — use
    get_known_query_impl instead, which strips the embedding before returning.
    """
    cur = conn.execute(
        """
        SELECT query_text, embedding, use_count, last_used_at,
               similarity(query_text, %s) AS sim
        FROM queries
        WHERE similarity(query_text, %s) > %s
        ORDER BY sim DESC
        LIMIT 1
        """,
        (query_text, query_text, threshold),
    )
    row = cur.fetchone()
    if row is None:
        return None
    return {
        "query_text": row[0],
        "embedding": list(row[1]),
        "use_count": row[2],
        "last_used_at": row[3],
        "similarity": row[4],
    }


def get_known_query_impl(conn, query_text: str, threshold: float = 0.4) -> dict | None:
    """Public lookup for the get_known_query MCP tool — never returns the raw embedding."""
    match = _find_similar_query(conn, query_text, threshold)
    if match is None:
        return None
    match.pop("embedding")
    return match


def record_query_impl(conn, query_text: str, embedding: list[float]) -> dict:
    """Upsert a query: exact-text repeat bumps use_count and keeps the original embedding."""
    cur = conn.execute(
        """
        INSERT INTO queries (query_text, embedding)
        VALUES (%s, %s)
        ON CONFLICT (query_text) DO UPDATE
        SET use_count = queries.use_count + 1, last_used_at = now()
        RETURNING query_text, use_count, last_used_at
        """,
        (query_text, embedding),
    )
    row = cur.fetchone()
    return {"query_text": row[0], "use_count": row[1], "last_used_at": row[2]}
```

- [ ] **Step 4: Run the tests to verify they pass**

```bash
./connector/.venv/bin/pytest connector/tests/test_queries.py -v
```

Expected: all 5 PASS.

- [ ] **Step 5: Commit**

```bash
git add connector/tools/queries.py connector/tests/test_queries.py
git commit -m "Add query cache lookup and upsert (queries.py)

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 3: Wire the cache into `search_impl`

**Files:**
- Modify: `connector/tools/entries.py`
- Modify: `connector/tests/test_entries.py`

**Interfaces:**
- Consumes: `_find_similar_query(conn, query_text, threshold=0.4)` and `record_query_impl(conn,
  query_text, embedding)` from `connector/tools/queries.py` (Task 2).
- `search_impl`'s public signature is unchanged — this task only changes its internal behavior
  when `query_text` is provided.

- [ ] **Step 1: Add the failing test to `connector/tests/test_entries.py`**

Add this import at the top of the file, alongside the existing ones:

```python
from unittest.mock import patch
```

Add this test:

```python
def test_search_reuses_cached_embedding_skips_voyage_call(cleanup_entries):
    with get_connection() as conn:
        entry = write_impl(
            conn, "note", {"text": "long distance cycling session today"},
            "long distance cycling session today", 95, datetime.now(timezone.utc),
        )
        cleanup_entries.append(entry["id"])

        # Prime the cache with a query close to (but not identical to) the one
        # search_impl will be asked.
        from tools.queries import record_query_impl
        primed_text = "how far did I cycle recently"
        with patch("tools.entries.embed_text") as mock_embed:
            mock_embed.return_value = [0.42] * 1024
            record_query_impl(conn, primed_text, [0.42] * 1024)

            # Second, similar query: should hit the cache and NOT call embed_text.
            similar_text = "how far did I cycle lately"
            results = search_impl(conn, types=["note"], query_text=similar_text)

            mock_embed.assert_not_called()

    assert isinstance(results, list)  # cache hit still returns a valid (possibly empty) result set
```

- [ ] **Step 2: Run to verify failure**

```bash
./connector/.venv/bin/pytest connector/tests/test_entries.py -v -k reuses_cached
```

Expected: FAIL — `mock_embed.assert_not_called()` fails, because `search_impl` currently always
calls `embed_text` when `query_text` is given (cache lookup doesn't exist yet).

- [ ] **Step 3: Modify `connector/tools/entries.py`**

Change the import line near the top from:

```python
from embeddings import embed_text
from tools.types import get_schema_impl
```

to:

```python
from embeddings import embed_text
from tools.queries import _find_similar_query, record_query_impl
from tools.types import get_schema_impl
```

Then replace the `query_text` branch inside `search_impl` — this block:

```python
    if query_text:
        embedding = embed_text(query_text)
        semantic_where_clause = where_clause + " AND embedding IS NOT NULL"
```

with:

```python
    if query_text:
        cached = _find_similar_query(conn, query_text)
        embedding = cached["embedding"] if cached is not None else embed_text(query_text)
        record_query_impl(conn, query_text, embedding)
        semantic_where_clause = where_clause + " AND embedding IS NOT NULL"
```

(Everything below that — `params.append(embedding)`, the `sql = f"""..."""` block, and the rest of
the function — stays exactly as it is; only the three lines that produce `embedding` change.)

- [ ] **Step 4: Run the tests to verify they pass**

```bash
./connector/.venv/bin/pytest connector/tests/test_entries.py -v
```

Expected: all tests in the file PASS, including the new `test_search_reuses_cached_embedding_skips_voyage_call`.

- [ ] **Step 5: Run the full suite to confirm nothing else broke**

```bash
./connector/.venv/bin/pytest connector/tests/ -v
```

Expected: all tests PASS (existing tests + Task 2's + this task's).

- [ ] **Step 6: Commit**

```bash
git add connector/tools/entries.py connector/tests/test_entries.py
git commit -m "Wire query cache into search_impl (reuse embedding on trigram match)

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

### Task 4: `get_known_query` MCP tool

**Files:**
- Modify: `connector/server.py`

**Interfaces:**
- Consumes: `get_known_query_impl(conn, query_text, threshold=0.4)` from `connector/tools/queries.py` (Task 2).
- Produces: an 11th MCP tool, `get_known_query`, alongside the existing 10.

- [ ] **Step 1: Modify `connector/server.py`**

Add to the import block near the top:

```python
from tools.queries import get_known_query_impl
```

Add this new tool anywhere among the other `@mcp.tool()` functions (e.g. right after `get_by_id`):

```python
@mcp.tool()
def get_known_query(query_text: str) -> dict | None:
    """Check whether a similar query was already asked before, without running a search.

    Returns the matched query's text, how many times it's been asked, and when it
    was last used — or None if nothing close enough exists yet. search() already
    does this check internally and reuses the embedding automatically; this tool
    is for explicitly probing the cache first, e.g. to decide whether to just
    re-run a search with different filters against an already-known semantic intent.
    """
    with db.get_connection() as conn:
        return get_known_query_impl(conn, query_text)
```

- [ ] **Step 2: Rebuild and restart the connector container**

```bash
docker compose up -d --build connector
```

- [ ] **Step 3: Verify via the MCP protocol that all 11 tools are now registered**

```bash
curl -s -X POST http://localhost:8420/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"test","version":"1.0"}}}' \
  -i
```

Capture the `mcp-session-id` response header, then:

```bash
curl -s -X POST http://localhost:8420/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "mcp-session-id: <session-id-from-previous-response>" \
  -d '{"jsonrpc":"2.0","method":"notifications/initialized"}'

curl -s -X POST http://localhost:8420/mcp \
  -H "Content-Type: application/json" \
  -H "Accept: application/json, text/event-stream" \
  -H "mcp-session-id: <session-id-from-previous-response>" \
  -d '{"jsonrpc":"2.0","id":2,"method":"tools/list"}'
```

Expected: the `tools/list` response includes all 11 tool names — the original 10 plus
`get_known_query`.

- [ ] **Step 4: Run the full test suite one more time**

```bash
./connector/.venv/bin/pytest connector/tests/ -v
```

Expected: all tests PASS.

- [ ] **Step 5: Commit**

```bash
git add connector/server.py
git commit -m "Add get_known_query MCP tool

Co-Authored-By: Claude Sonnet 5 <noreply@anthropic.com>"
```

---

## Self-Review Notes

- **Spec coverage:** migration (Task 1) ✅, `get_known_query`/`record_query` lookup+upsert logic
  (Task 2) ✅, transparent `search()` reuse behavior (Task 3) ✅, standalone MCP tool (Task 4) ✅,
  exact-repeat dedupe via `ON CONFLICT` (Task 2) ✅, embedding never returned to Claude (Task 2's
  `get_known_query_impl` strips it; `_find_similar_query` — the only function that keeps it — is
  never called from `server.py`, only from `search_impl` internally) ✅.
- **Not implemented (intentionally, matches spec scope):** no TTL/expiry, no admin/cleanup
  endpoint, threshold is a fixed default (not a per-call parameter) — all explicitly out of scope
  per the design doc.
- **Placeholder scan:** none — every step has runnable code and exact commands.
- **Type consistency:** `_find_similar_query`'s return shape (`query_text`, `embedding`,
  `use_count`, `last_used_at`, `similarity`) is used identically by `get_known_query_impl` (which
  strips one key) and by `search_impl` (which reads only `["embedding"]`) — no drift.
