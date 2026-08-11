# Query Cache — Design

Date: 2026-08-11
Status: Approved
Parent spec: [`PLAN.md`](../../../PLAN.md) (project spec v0)
Related: [`2026-08-11-v0-connector-design.md`](2026-08-11-v0-connector-design.md) (v0 connector implementation decisions)

## Purpose

Two goals in one feature:
1. **Audit trail** — every semantic search query gets logged, so it's possible to see what was
   actually searched for over time ("what did I query").
2. **Reduce Voyage API usage** — semantic search re-embeds the query text on every call, even when
   a very similar (or identical) query was already asked and embedded before. A lightweight,
   non-embedding-based lookup (Postgres trigram similarity) can detect a close-enough match and
   reuse its stored embedding instead of calling Voyage again.

This does not replace `entries.embedding`'s pgvector similarity search — it caches the *query-side*
embedding lookup, not the entry-side search.

## Schema

New table, added via a new migration file (`001_schema.sql` already ran against the existing local
DB and won't re-run on it — schema additions from here on go in new numbered files):

```sql
-- data/init/002_queries.sql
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

- `UNIQUE(query_text)` gives exact-repeat dedupe: the same literal query text upserts the existing
  row (bumps `use_count`, refreshes `last_used_at`) instead of creating a duplicate.
- The GIN trigram index (`pg_trgm`) powers fuzzy text lookup (`similarity(query_text, $1)`) without
  needing embeddings — this is the whole point: matching happens *before* deciding whether an
  embedding call is even needed.
- Only `query_text` + `embedding` are stored — no filters/types from the originating `search()`
  call. Filters vary per call even when the semantic intent is identical, so they wouldn't help
  matching, and the design principle from the parent connector design ("connector stays dumb")
  favors keeping this table single-purpose.

## Behavior

### `search_impl`, when `query_text` is provided (default, transparent)

1. Look up `queries` via trigram similarity: `similarity(query_text, $1) > threshold` (default
   threshold **0.4** — stricter than pg_trgm's own default GUC of 0.3, to avoid false-positive
   reuse on loosely-related queries), take the best match.
2. **Hit:** reuse that row's `embedding` directly. No Voyage API call.
3. **Miss:** call `embed_text(query_text)` as before (unchanged from current `search_impl`
   behavior).
4. Either way, upsert the actual `query_text` that was asked into `queries` (with whichever
   embedding was used — reused or freshly computed) via `INSERT ... ON CONFLICT (query_text) DO
   UPDATE SET use_count = queries.use_count + 1, last_used_at = now()`.

This means near-miss variants ("how has my sleep been" vs. "sleep, how's it been") each get their
own row and their own audit trail entry, but exact repeats collapse into one row with a rising
`use_count`. Every `search()` call that includes `query_text` logs something, regardless of
whether it was a cache hit or a fresh embedding — full audit coverage per the earlier design
decision.

### New standalone tool: `get_known_query(query_text) -> dict | None`

Same trigram lookup as step 1 above, exposed directly as an MCP tool. Lets Claude explicitly check
"have I asked something like this before" — e.g. to decide whether to just re-run a `search()` with
adjusted filters against an existing semantic intent, rather than treating every question as novel.
Returns `None` if no match clears the threshold, otherwise the matched row (`query_text`,
`embedding`, `use_count`, `last_used_at`).

This is additive to `search()`'s own automatic behavior, not a replacement — `search()` always does
the cache check whether or not `get_known_query` was called first.

## New Files / Changes

- `data/init/002_queries.sql` — new migration (table + extension + index).
- `connector/tools/queries.py` — new file: `get_known_query_impl(conn, query_text, threshold=0.4)
  -> dict | None`, `record_query_impl(conn, query_text, embedding) -> dict` (the upsert).
- `connector/tools/entries.py` — `search_impl` modified to call `get_known_query_impl` before
  `embed_text`, and `record_query_impl` after, whenever `query_text` is given.
- `connector/server.py` — new `get_known_query` MCP tool registered, delegating to
  `get_known_query_impl`.

## Testing

Real-DB round-trip tests (matching the project's existing test style — no mocking of Postgres):
- `get_known_query_impl` returns `None` below threshold, returns the match above threshold.
- `record_query_impl` dedupes an exact-repeat `query_text` (asserts `use_count` increments, row
  count stays at 1) and inserts a new row for a distinct `query_text`.
- `search_impl` with a `query_text` that trigram-matches an existing `queries` row does NOT call
  `embed_text` (mock/spy on `embeddings.embed_text` for this one assertion only, since proving a
  network call did *not* happen is the one place a mock is the right tool here — everything else
  stays real-API per the project's existing convention).

## Out of Scope

- No expiry/TTL on `queries` rows — they accumulate indefinitely, consistent with the project's
  "never hard-delete" posture elsewhere.
- No admin/cleanup endpoint for the `queries` table in this pass.
- The reuse threshold is a fixed default (0.4), not configurable per-call in this pass — could
  become a `search()` parameter later if it proves too strict/loose in practice.
