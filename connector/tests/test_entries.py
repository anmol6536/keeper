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
    assert len(fetched["embedding"]) == 1024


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
