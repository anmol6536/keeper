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
