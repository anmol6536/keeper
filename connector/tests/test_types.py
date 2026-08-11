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
