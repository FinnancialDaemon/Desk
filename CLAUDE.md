# Desk

Server component S12: where a shared thesis is made. Intake daemon (`desk serve`, 127.0.0.1:8706, no model credential, no outbound call), run job (`desk run`, holds the model credentials, never listens), Validator (code, no model), filing outbox (`desk/outbox`, `desk/receipts`). Design: `~/FinnancialDaemon/Blueprints/docs/server/desk.md` (read it first; section 11 is the test contract) and `registrar-hub.md` (bundle shape). Blueprint: `~/FinnancialDaemon/Blueprints/design.md` v2.1 section 4.6 S12 and D45 (frozen, read-only; if a doc and the code disagree, the code wins and the doc gets fixed, except the Blueprint: stop and report).

NAME CLASH: `Analysts/src/analysts/desk.py` is the Operator's brief display, NOT this component. Never reuse that name for anything from the Analysts repo.

## Layout
`src/desk/`: `errors`, `canon` (canonical JSON, sha256, Decimal helpers), `calendar` (NYSE sessions, stdlib), `settings` + `profile` (owner numbers and Validator thresholds, files in the home, no defaults), `draft` (closed AnalystDraft and CounselVerdict schemas), `snapshot` (frozen evidence and code-computed derived fields), `validator` (V1 to V12), `meter` (budget gate), `admission`, `host` (agent-host interface; `Usage`, `HostStop`), `hosts` (v2.1 adapters: `api`, `claude`, `agy`, `opencode`, `hermes`; `HostSpec`, `build_host`, `RoleHosts`, `workdir_hash`, `allow_list`), `toolkit` (read-only tools, stdio tool process), `prompts`, `pipeline` (gates, pick, analyst, validator, counsel, file), `bundle` + `outbox` (desk-bundle/1, write-once files, receipts), `store` (PostgreSQL) and `memstore`-style contract, `intake` (routes) + `server` (stdlib HTTP), `tokens`, `ddl`, `config`, `creds`, `cli`. Role files for the model sessions: `src/desk/agents/analyst.md`, `counsel.md`. Status 2026-12-07 (branch `v2.1-hosts` off `build-desk`, 229 tests with PostgreSQL and the Hub end-to-end test): host adapters built and tested against fake executables and loopback fake HTTP servers only; no real model, credential or host was ever used. Earlier: `evidence` (HTTP EvidenceSource, GET only), `daemon` (`start|stop|status`), `tokens rotate|audit`, `retention` (`submissions prune`, refuses with `retention_days` unset). Not built: the LONG_TERM ETF plan (O3); the settings or CLI flags that CHOOSE a host per role (design v2.1 names none: an open question to the owner, R13), so `desk run` still refuses `no_host`. Unverified: the usage format of every real CLI (the adapters read one documented JSON envelope, see `hosts.py`), the vendors' terms, how a service login is stored, the reader against real services.

## Rules (do not weaken without asking)
- **Standalone:** import nothing from other components (a test enforces it); open no database but `desk`. Stdlib plus `psycopg`; ask before adding any dependency.
- **No defaults for politics:** budgets, quotas, caps, thresholds, retention, revision rounds are the owner's, set at the local CLI. Unset means the code refuses and names the setting.
- **Money in `Decimal`**, never float; JSON floats are refused. Bundles are canonical JSON, `bundle_sha256` over the `bundle` member.
- **The model never computes derived fields** (`expected_profit_pct`, `max_risk_pct`, `risk_reward`, `horizon_sessions`, `reference_price`, `bars_as_of`); code does.
- **No token name or submission id in any bundle, log or public route.** Prompts and model outputs are not logged beyond counts.
- The intake daemon holds no model credential and makes no outbound call; the model has no shell, no write route, no network.
- Registrar-Hub re-validates every bundle (`Registrar/src/registrar/hub_bundle.py` is the contract; read it, never import or edit it).

## Hosts (v2.1, D45)
- Per role `api` (one HTTPS call, OpenAI-style chat reply, `Authorization: Bearer` from a mode-600 file) or an agent CLI (`claude|agy|opencode|hermes`: the owner's command run in the configured working directory, prompt on stdin, allow-listed env, one optional credential variable). Nothing defaulted: endpoint, command, workdir, time limit, credential file, model unset means refuse and name it (`missing_setting:host.<name>.<field>`).
- Usage is what the host reports. Tokens without cost, or no usage at all, is NOT measured: a dry run stops `unmetered_host`, writes no figures, and does not count as a dry run (`has_dry_run` needs `stop_reason='done'`); a real run is refused at the gate, or stops mid-run when the host itself flips `reports_usage` and `unmetered_ok` is unset. No price table exists.
- `rate_limited` (HTTP 429 or the host's words on a failing reply) stops the run once; no retry anywhere. `host_timeout`, `host_failed` likewise abandon the candidate (it stays pending).
- Analyst and Counsel vendors must differ (`same_vendor`); host vendors must equal the settings vendors (`host_vendor_mismatch`).
- The run record `run.hosts` (jsonb) holds per role `{host, kind, vendor, workdir_hash}`; the hash covers every file in the working directory, the command and the parameters; symlinks and a working directory holding the credential are refused. No secret, path or model text goes in it.
- `RoleHosts.allow_list(feeders)` = DataFeeder, NewsFeeder, Screener, Registrar-Hub plus each host's vendor endpoint (`host:port`); `desk settings check` prints it when a host configuration is supplied.

## Environment
Python 3.12 in `.venv`. Tests: `.venv/bin/pytest`; PostgreSQL tests read `DESK_TEST_PG_DSN` (skip when unset; one throwaway schema per test). Hub end-to-end test needs `DESK_TEST_REGISTRAR_ENV` (see `tests/test_hub_e2e.py`).

## Working style
Short answers, say what was not verified. Do not commit or push unless asked.
