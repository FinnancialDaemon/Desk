# Desk

Server component S12: where a shared thesis is made. Intake daemon (`desk serve`, 127.0.0.1:8706, no model credential, no outbound call), run job (`desk run`, holds the model credentials, never listens), Validator (code, no model), filing outbox (`desk/outbox`, `desk/receipts`). Design: `~/FinnancialDaemon/Blueprints/docs/server/desk.md` (read it first; section 11 is the test contract) and `registrar-hub.md` (bundle shape). Blueprint: `~/FinnancialDaemon/design.md` v2.0 section 4.6 S12 (frozen; if a doc and the code disagree, the code wins and the doc gets fixed, except the Blueprint: stop and report).

NAME CLASH: `Analysts/src/analysts/desk.py` is the Operator's brief display, NOT this component. Never reuse that name for anything from the Analysts repo.

## Layout
`src/desk/`: `errors`, `canon` (canonical JSON, sha256, Decimal helpers), `calendar` (NYSE sessions, stdlib), `settings` + `profile` (owner numbers and Validator thresholds, files in the home, no defaults), `draft` (closed AnalystDraft and CounselVerdict schemas), `snapshot` (frozen evidence and code-computed derived fields), `validator` (V1 to V12), `meter` (budget gate), `admission`, `host` (agent-host interface; usage reported by the host), `toolkit` (read-only tools, stdio tool process), `prompts`, `pipeline` (gates, pick, analyst, validator, counsel, file), `bundle` + `outbox` (desk-bundle/1, write-once files, receipts), `store` (PostgreSQL) and `memstore`-style contract, `intake` (routes) + `server` (stdlib HTTP), `tokens`, `ddl`, `config`, `creds`, `cli`. Role files for the model sessions: `src/desk/agents/analyst.md`, `counsel.md`. Status 2026-12-06 (branch `build-desk`, head `0342242`, no remote, not merged; 149 tests with PostgreSQL, including the end-to-end test with Hub ingest). Added after: `evidence` (HTTP EvidenceSource, GET only), `daemon` (`start|stop|status`), `tokens rotate|audit` (token_audit table), `retention` (`submissions prune`, refuses with `retention_days` unset). Not built: the real agent host adapter (needs the owner's host and credential), the LONG_TERM ETF plan (O3). Unverified: the reader against the real services (loopback fakes only); `instrument.kind` falls back to `stock` for a covered symbol with no Screener idea.

## Rules (do not weaken without asking)
- **Standalone:** import nothing from other components (a test enforces it); open no database but `desk`. Stdlib plus `psycopg`; ask before adding any dependency.
- **No defaults for politics:** budgets, quotas, caps, thresholds, retention, revision rounds are the owner's, set at the local CLI. Unset means the code refuses and names the setting.
- **Money in `Decimal`**, never float; JSON floats are refused. Bundles are canonical JSON, `bundle_sha256` over the `bundle` member.
- **The model never computes derived fields** (`expected_profit_pct`, `max_risk_pct`, `risk_reward`, `horizon_sessions`, `reference_price`, `bars_as_of`); code does.
- **No token name or submission id in any bundle, log or public route.** Prompts and model outputs are not logged beyond counts.
- The intake daemon holds no model credential and makes no outbound call; the model has no shell, no write route, no network.
- Registrar-Hub re-validates every bundle (`Registrar/src/registrar/hub_bundle.py` is the contract; read it, never import or edit it).

## Environment
Python 3.12 in `.venv`. Tests: `.venv/bin/pytest`; PostgreSQL tests read `DESK_TEST_PG_DSN` (skip when unset; one throwaway schema per test). Hub end-to-end test needs `DESK_TEST_REGISTRAR_ENV` (see `tests/test_hub_e2e.py`).

## Working style
Short answers, say what was not verified. Do not commit or push unless asked.
