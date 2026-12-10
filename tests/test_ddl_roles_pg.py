"""desk.md section 11 item 1 (last clause): role desk_intake cannot UPDATE or read other tables."""
import uuid

import psycopg
import pytest
from psycopg import sql

from desk import ddl
from pgfix import dsn_or_skip


@pytest.fixture
def roles():
    dsn = dsn_or_skip()
    suffix = uuid.uuid4().hex[:8]
    intake, run = f"desk_intake_t{suffix}", f"desk_run_t{suffix}"
    schema = f"desk_g_{suffix}"
    c = psycopg.connect(dsn, autocommit=True)
    for r in (intake, run):
        c.execute(sql.SQL("CREATE ROLE {}").format(sql.Identifier(r)))
    c.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    c.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
    for r in (intake, run):
        c.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(schema), sql.Identifier(r)))
    ddl.install(c, intake, run)
    try:
        yield c, intake, run
    finally:
        c.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
        for r in (intake, run):
            c.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(r)))
        c.close()


def as_role(c, role, stmt, args=()):
    c.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
    try:
        cur = c.execute(stmt, args)
        return cur.fetchall() if cur.description else None
    finally:
        c.execute("RESET ROLE")


def seed(c):
    for tok, sym in (("amy.desk", "AAPL"), ("bob.desk", "MSFT")):
        c.execute("INSERT INTO submission (submission_id, symbol, token_name) VALUES (%s,%s,%s)", (uuid.uuid4(), sym, tok))


def test_intake_cannot_update_delete_or_touch_other_tables(roles):
    c, intake, run = roles
    seed(c)
    for stmt in ("UPDATE submission SET state='approved'", "DELETE FROM submission", "SELECT * FROM run", "SELECT * FROM usage",
                 "SELECT * FROM processed", "INSERT INTO run (run_id, kind, started_at, profile_hash) VALUES (gen_random_uuid(),'real',now(),'x')",
                 "UPDATE token SET revoked_at = now()", "SELECT * FROM token_audit", "UPDATE token_audit SET status=1", "DELETE FROM token_audit", "INSERT INTO token (id,name,scopes,secret_sha256,created_at,expires_at) VALUES ('a','b.desk','{submit}','x',now(),now())"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_role(c, intake, stmt)


def test_intake_inserts_queued_only_and_sees_only_its_token_rows(roles):
    c, intake, run = roles
    seed(c)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):    # cannot choose a state
        as_role(c, intake, "INSERT INTO submission (submission_id, symbol, token_name, state) VALUES (gen_random_uuid(),'XYZ','amy.desk','approved')")
    c.execute("SELECT set_config('desk.token_name','amy.desk',false)")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):    # cannot file under another token's name
        as_role(c, intake, "INSERT INTO submission (submission_id, symbol, token_name) VALUES (gen_random_uuid(),'XYZ','bob.desk')")
    as_role(c, intake, "INSERT INTO submission (submission_id, symbol, token_name) VALUES (gen_random_uuid(),'XYZ','amy.desk')")
    c.execute("SELECT set_config('desk.token_name','amy.desk',false)")
    rows = as_role(c, intake, "SELECT symbol, token_name FROM submission ORDER BY symbol")
    assert rows == [("AAPL", "amy.desk"), ("XYZ", "amy.desk")]
    c.execute("SELECT set_config('desk.token_name','',false)")
    assert as_role(c, intake, "SELECT count(*) FROM submission") == [(0,)]


def test_run_role_may_update_columns_insert_ledgers_but_never_delete(roles):
    c, intake, run = roles
    seed(c)
    as_role(c, run, "UPDATE submission SET state='discarded', result='{}'")
    as_role(c, run, "INSERT INTO run (run_id, kind, started_at, profile_hash) VALUES (gen_random_uuid(),'dry',now(),'x')")
    assert as_role(c, run, "SELECT count(*) FROM submission") == [(2,)]
    for stmt in ("DELETE FROM submission", "DELETE FROM run", "DELETE FROM usage", "UPDATE submission SET symbol='ZZZ'",
                 "UPDATE submission SET token_name='x'"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_role(c, run, stmt)


def test_intake_may_only_append_to_token_audit(roles):
    c, intake, run = roles
    as_role(c, intake, "INSERT INTO token_audit (at, token_id, action, endpoint, status) VALUES (now(),'a','call','GET /v1/health',200)")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        as_role(c, run, "INSERT INTO token_audit (at, token_id, action) VALUES (now(),'a','x')")
