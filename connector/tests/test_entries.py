import uuid
from datetime import datetime, timedelta, timezone

import pytest

from db import get_connection
from tools.entries import fetch_impl, get_by_id_impl, search_impl, write_impl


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
    assert "embedding" not in fetched

    with get_connection() as conn:
        cur = conn.execute(
            "SELECT vector_dims(embedding) FROM entries WHERE id = %s", (result["id"],)
        )
        dims = cur.fetchone()[0]
    assert dims == 1024


def test_write_with_entry_id_updates_in_place(cleanup_entries):
    original_occurred = datetime.now(timezone.utc) - timedelta(days=3)
    # write_impl requires occurred_at positionally on every call; pass a
    # deliberately wrong value on the correction to prove it's ignored.
    wrong_occurred = datetime.now(timezone.utc)
    with get_connection() as conn:
        first = write_impl(
            conn,
            type_name="note",
            payload={"text": "tired"},
            summary="tired",
            confidence=90,
            occurred_at=original_occurred,
        )
        cleanup_entries.append(first["id"])

        write_impl(
            conn,
            type_name="note",
            payload={"text": "tired, corrected: actually energized"},
            summary="energized",
            confidence=95,
            occurred_at=wrong_occurred,
            entry_id=first["id"],
        )

        cur = conn.execute("SELECT count(*) FROM entries WHERE id = %s", (first["id"],))
        count = cur.fetchone()[0]
        fetched = get_by_id_impl(conn, first["id"])

    assert count == 1  # updated in place, not duplicated
    assert fetched["payload"]["text"] == "tired, corrected: actually energized"
    # occurred_at must be immutable via correction: still the ORIGINAL value,
    # not the wrong one passed on the correction call.
    assert fetched["occurred_at"] == original_occurred.replace(
        microsecond=fetched["occurred_at"].microsecond
    )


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
