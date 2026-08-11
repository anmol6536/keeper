from db import get_connection


def test_connection_round_trip():
    with get_connection() as conn:
        cur = conn.execute("SELECT 1")
        assert cur.fetchone() == (1,)


def test_type_registry_seeded():
    with get_connection() as conn:
        cur = conn.execute("SELECT count(*) FROM type_registry")
        assert cur.fetchone()[0] == 9
