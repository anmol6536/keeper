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

        cur = conn.execute("SELECT embedding::real[] FROM queries WHERE query_text = %s", (text,))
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
