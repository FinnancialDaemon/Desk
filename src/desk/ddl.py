"""The Desk's own database `desk` (desk.md section 3, IF-S20/IF-S29). The intake daemon and the run job meet only here.

Deviations from the proposed DDL, all recorded in the report: `usage.at` (caps are per UTC day, so the meter needs a time),
`token` (the `ds_` token store, readable by the intake role), `desk_run` may UPDATE `run` (a run is finished after it starts),
and row-level security makes `desk_intake` see only the rows of the token named in the session setting `desk.token_name`."""
from __future__ import annotations

SCHEMA = [
    """CREATE TABLE submission (
  submission_id  uuid PRIMARY KEY,
  symbol         text        NOT NULL CHECK (symbol ~ '^[A-Z0-9.\\-^=]{1,15}$'),
  token_name     text        NOT NULL,
  received_at    timestamptz NOT NULL DEFAULT now(),
  state          text        NOT NULL DEFAULT 'queued'
                 CHECK (state IN ('queued','analyzing','discarded','rejected','approved','invalid','not_covered','refused_quota')),
  result         jsonb,
  thesis_id      text,
  profile_hash   text,
  updated_at     timestamptz NOT NULL DEFAULT now())""",
    "CREATE INDEX submission_token_idx ON submission (token_name, received_at)",
    "CREATE INDEX submission_open_idx ON submission (state) WHERE state IN ('queued','analyzing')",
    """CREATE TABLE run (
  run_id uuid PRIMARY KEY, kind text NOT NULL CHECK (kind IN ('real','dry')), started_at timestamptz NOT NULL,
  finished_at timestamptz, profile_hash text NOT NULL, complete boolean, stop_reason text,
  candidates integer, filed integer, published integer, hosts jsonb)""",
    """CREATE TABLE usage (
  run_id uuid REFERENCES run, role text CHECK (role IN ('analyst','counsel')),
  pool text CHECK (pool IN ('system','submission')), provider text NOT NULL,
  candidate_ref text, tokens_in bigint, tokens_out bigint, cost numeric(12,6) NOT NULL, at timestamptz NOT NULL DEFAULT now())""",
    """CREATE TABLE processed (
  candidate_ref text, profile_hash text, run_id uuid, outcome text, PRIMARY KEY (candidate_ref, profile_hash))""",
    """CREATE TABLE dry_run_figures (
  run_id uuid REFERENCES run, pool text, provider text, role text, samples integer,
  mean_cost numeric(12,6), p95_cost numeric(12,6))""",
    """CREATE TABLE token (
  id text PRIMARY KEY, name text NOT NULL UNIQUE, scopes text[] NOT NULL, secret_sha256 text NOT NULL,
  created_at timestamptz NOT NULL, expires_at timestamptz NOT NULL, revoked_at timestamptz,
  prev_sha256 text, prev_valid_until timestamptz)""",
    """CREATE TABLE token_audit (
  seq bigserial PRIMARY KEY, at timestamptz NOT NULL, token_id text, action text NOT NULL, endpoint text, status integer)""",
    "ALTER TABLE submission ENABLE ROW LEVEL SECURITY",
]


def grants(intake: str = "desk_intake", run: str = "desk_run") -> list[str]:
    """Role grants; role names are parameters (tests use throwaway roles). The caller owns the tables and is exempt from RLS."""
    q = lambda r: '"' + r.replace('"', '""') + '"'  # noqa: E731
    i, r = q(intake), q(run)
    return [
        f"CREATE POLICY intake_own ON submission FOR SELECT TO {i} USING (token_name = current_setting('desk.token_name', true))",
        f"CREATE POLICY intake_ins ON submission FOR INSERT TO {i} WITH CHECK (token_name = current_setting('desk.token_name', true))",
        f"CREATE POLICY run_all ON submission FOR ALL TO {r} USING (true) WITH CHECK (true)",
        f"GRANT SELECT, INSERT (submission_id, symbol, token_name, received_at) ON submission TO {i}",
        f"GRANT SELECT ON token TO {i}",
        f"GRANT INSERT (at, token_id, action, endpoint, status) ON token_audit TO {i}",
        f"GRANT USAGE ON SEQUENCE token_audit_seq_seq TO {i}",
        f"GRANT SELECT ON submission, run, usage, processed, dry_run_figures, token TO {r}",
        f"GRANT UPDATE (state, result, thesis_id, profile_hash, updated_at) ON submission TO {r}",
        f"GRANT INSERT ON run, usage, processed, dry_run_figures TO {r}",
        f"GRANT UPDATE ON run TO {r}",
    ]


def install(conn, intake: str = "desk_intake", run: str = "desk_run", with_grants: bool = True) -> None:
    for s in SCHEMA + (grants(intake, run) if with_grants else []):
        conn.execute(s)


def ensure(conn, intake: str = "desk_intake", run: str = "desk_run") -> bool:
    """Idempotent installer: True if it created the schema, False if the `submission` table already exists (nothing is touched)."""
    if conn.execute("SELECT to_regclass(current_schema() || '.submission')").fetchone()[0] is not None:
        return False
    install(conn, intake, run)
    conn.commit()
    return True
