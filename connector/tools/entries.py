import logging

from psycopg.types.json import Json

from embeddings import embed_text
from tools.queries import _find_similar_query, record_query_impl
from tools.types import get_schema_impl

logger = logging.getLogger(__name__)

_ENTRY_COLUMNS = (
    "id", "type_name", "schema_version", "payload", "summary",
    "embedding", "confidence", "occurred_at", "updated_at", "created_at",
)


def _row_to_dict(row) -> dict:
    d = dict(zip(_ENTRY_COLUMNS, row))
    # Embedding vectors (1024 floats each) are read from the DB for internal
    # use (e.g. confirming a write set them) but must never be shipped back
    # in an MCP response — they'd blow the context window at any real limit.
    d.pop("embedding", None)
    if d.get("confidence") is not None:
        # NUMERIC(5,2) columns come back from psycopg as Decimal, which
        # tends to serialize as a string rather than a JSON number.
        d["confidence"] = float(d["confidence"])
    return d


def write_impl(conn, type_name, payload, summary, confidence, occurred_at, entry_id=None) -> dict:
    """Insert a new entry, or update an existing one in place when entry_id is given.

    Note: occurred_at cannot be changed via a correction (entry_id set) — it is
    always written using the value passed on the initial insert. This is a
    deliberate decision, not an oversight: corrections are for fixing payload/
    summary/confidence, not for rewriting when something happened.
    """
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
            SET payload = %s, summary = %s, embedding = %s, confidence = %s,
                schema_version = %s, updated_at = now()
            WHERE id = %s AND type_name = %s AND deleted_at IS NULL
            RETURNING {", ".join(_ENTRY_COLUMNS)}
            """,
            (Json(payload), summary, embedding, confidence, schema["version"], entry_id, type_name),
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
        where.append("payload @> %s::jsonb")
        params.append(Json(filters))

    where_clause = " AND ".join(where)

    if query_text:
        cached = None
        try:
            cached = _find_similar_query(conn, query_text)
        except Exception:
            logger.warning("Query cache lookup failed; falling back to fresh embedding", exc_info=True)
        embedding = cached["embedding"] if cached is not None else embed_text(query_text)
        try:
            record_query_impl(conn, query_text, embedding)
        except Exception:
            logger.warning("Failed to record query in cache", exc_info=True)
        semantic_where_clause = where_clause + " AND embedding IS NOT NULL"
        params.append(embedding)  # for ORDER BY
        params.append(limit)
        sql = f"""
            SELECT {', '.join(_ENTRY_COLUMNS)} FROM entries
            WHERE {semantic_where_clause}
            ORDER BY embedding <=> %s::vector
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


def fetch_impl(conn, types: list[str], date_from, date_to, limit: int = 20) -> list[dict]:
    cur = conn.execute(
        f"""
        SELECT {', '.join(_ENTRY_COLUMNS)} FROM entries
        WHERE type_name = ANY(%s)
          AND occurred_at BETWEEN %s AND %s
          AND deleted_at IS NULL
        ORDER BY occurred_at DESC
        LIMIT %s
        """,
        (types, date_from, date_to, limit),
    )
    return [_row_to_dict(row) for row in cur.fetchall()]
