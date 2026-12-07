"""PostgreSQL test support: DESK_TEST_PG_DSN only, one throwaway schema per test, dropped after. Skips when unset."""
import os
import uuid

import pytest

ENV = "DESK_TEST_PG_DSN"


def dsn_or_skip():
    dsn = os.environ.get(ENV)
    if not dsn:
        pytest.skip(f"{ENV} is not set")
    return dsn


@pytest.fixture
def pgschema():
    """(dsn, schema name) with the Desk DDL installed (no grants) in a throwaway schema."""
    dsn = dsn_or_skip()
    import psycopg
    from psycopg import sql
    from desk import ddl
    schema = "desk_t_" + uuid.uuid4().hex[:12]
    conn = psycopg.connect(dsn, autocommit=True, connect_timeout=10)
    conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
    ddl.install(conn, with_grants=False)
    try:
        yield dsn, schema, conn
    finally:
        conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
        conn.close()
