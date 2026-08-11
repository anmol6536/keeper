from psycopg.types.json import Json  # noqa: F401  (kept for consistency with sibling modules)


def _find_similar_query(conn, query_text: str, threshold: float = 0.4) -> dict | None:
    """Best trigram-similarity match against past queries, above threshold.

    Returns the raw embedding (as a plain list[float]) for internal reuse by
    search_impl. Never call this directly from an MCP-facing tool — use
    get_known_query_impl instead, which strips the embedding before returning.
    """
    cur = conn.execute(
        """
        SELECT query_text, embedding::real[], use_count, last_used_at,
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
