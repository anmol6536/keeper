import os
from contextlib import contextmanager

import psycopg
from pgvector.psycopg import register_vector


@contextmanager
def get_connection():
    """Yield a psycopg connection with the pgvector type adapter registered.

    Autocommit is off: callers must commit explicitly on success. The
    connection is always closed on exit; on an unhandled exception the
    transaction is rolled back.
    """
    conn = psycopg.connect(os.environ["DATABASE_URL"])
    register_vector(conn)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
