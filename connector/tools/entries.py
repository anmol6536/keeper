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
        # The installed pgvector-python version returns its own Vector
        # wrapper (not a plain list or numpy array) for VECTOR columns;
        # list(vector) is not iterable on that type, so use its to_list().
        embedding = d["embedding"]
        d["embedding"] = embedding.to_list() if hasattr(embedding, "to_list") else list(embedding)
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
        embedding = embed_text(query_text)
        params.append(embedding)  # for ORDER BY
        params.append(limit)
        sql = f"""
            SELECT {', '.join(_ENTRY_COLUMNS)} FROM entries
            WHERE {where_clause}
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
