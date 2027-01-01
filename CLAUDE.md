# Desk

Server component S12: where a shared thesis is made. Intake daemon (`desk serve`, 127.0.0.1:8706, no model credential, no outbound call), run job (`desk run`, holds the model credentials, never listens), Validator (code, no model), filing outbox (`desk/outbox`, `desk/receipts`). Design: `~/FinnancialDaemon/Blueprints/docs/server/desk.md` (read it first; section 11 is the test contract) and `registrar-hub.md` (bundle shape). Blueprint: `~/FinnancialDaemon/Blueprints/design.md` v2.1 section 4.6 S12 and D45 (frozen, read-only; if a doc and the code disagree, the code wins and the doc gets fixed, except the Blueprint: stop and report).

NAME CLASH: `Analysts/src/analysts/desk.py` is the Operator's brief display, NOT this component. Never reuse that name for anything from the Analysts repo.

## Layout
`src/desk/`: `errors`, `canon` (canonical JSON, sha256, Decimal helpers), `calendar` (NYSE sessions, stdlib), `settings` + `profile` (owner numbers and Validator thresholds, files in the home, no defaults), `draft` (closed AnalystDraft and CounselVerdict schemas), `snapshot` (frozen evidence and code-computed derived fields), `validator` (V1 to V12), `meter` (budget gate), `admission`, `host` (agent-host interface; `Usage`, `HostStop`), `hosts` (v2.1 adapters: `api`, `claude`, `agy`, `opencode`, `hermes`; `HostSpec`, `build_host`, `RoleHosts`, `workdir_hash`, `allow_list`), `toolkit` (read-only tools, stdio tool process), `prompts`, `pipeline` (gates, pick, analyst, validator, counsel, file), `bundle` + `outbox` (desk-bundle/1, write-once files, receipts), `store` (PostgreSQL) and `memstore`-style contract, `intake` (routes) + `server` (stdlib HTTP), `tokens`, `ddl`, `config`, `creds`, `cli`. Role files for the model sessions: `src/desk/agents/analyst.md`, `counsel.md`. Status 2026-12-07 (branch `v2.1-hosts` off `build-desk`; counts in the last report): host adapters tested against fake executables and loopback fake HTTP servers only; no real model, credential or host was ever used. Approved interfaces built (DECISIONS 2026-12-07): `analyst_host`, `counsel_host`, `host.<role>.endpoint|command|workdir|time_limit_seconds|credential_file|credential_var|credential_env|ca_cert|model`, `feeder_url.<DataFeeder|NewsFeeder|Screener|Registrar-Hub>` (all `desk settings set`, which ends with the line `restart intake to apply`; no hot reload), `hosts.from_settings`; `price_in_per_mtok.<vendor>` and `price_out_per_mtok.<vendor>`; `unmetered_ok` REMOVED; the intake daemon reads its DSN only from `DESK_PG_DSN_INTAKE`. Earlier: `evidence` (HTTP EvidenceSource, GET only), `daemon` (`start|stop|status`), `tokens rotate|audit`, `retention` (`submissions prune`, refuses with `retention_days` unset). (The feeder read-token files are now the `feeder_token_file.*` settings, see the v2.1 build block). Unverified: the usage format of every real CLI (the adapters read one documented JSON envelope, see `hosts.py`), the vendors' terms, how a service login is stored, the reader against real services.

## LLM api host (D-2026-12-26-12)
- `desk settings api-host --endpoint URL --credential-file PATH
  --ca-cert PATH [--credential-var NAME]` puts both roles on one
  `api` host. The endpoint is always the owner's argument (none in
  code), models come from `hosts.DEFAULT_MODELS`, the key is read at
  runtime from the credential file's NAME line (default
  `LLM_API_KEY`, `creds.load_env_credential`), TLS
  verified against the CA cert (`host.<role>.ca_cert`, never off).
  New host keys: `host.<role>.credential_var`, `host.<role>.ca_cert`.

## Rules (do not weaken without asking)
- **Standalone:** import nothing from other components (a test enforces it); open no database but `desk`. Stdlib plus `psycopg`; ask before adding any dependency.
- **No defaults for politics:** budgets, quotas, caps, thresholds, retention, revision rounds are the owner's, set at the local CLI. Unset means the code refuses and names the setting.
- **Money in `Decimal`**, never float; JSON floats are refused. Bundles are canonical JSON, `bundle_sha256` over the `bundle` member.
- **The model never computes derived fields** (`expected_profit_pct`, `max_risk_pct`, `risk_reward`, `horizon_sessions`, `reference_price`, `bars_as_of`); code does.
- **No token name or submission id in any bundle, log or public route.** Prompts and model outputs are not logged beyond counts.
- The intake daemon holds no model credential and makes no outbound call, and reads its DSN only from `$DESK_PG_DSN_INTAKE` (an EnvironmentFile pointing at `etc/secrets/desk-intake/pg_intake.dsn`), never from `etc/secrets/desk/` or `<home>/secrets`; the run job and owner CLI keep `$DESK_PG_DSN_<ROLE>` or `<home>/secrets/pg_<role>.dsn`; the model has no shell, no write route, no network.
- Registrar-Hub re-validates every bundle (`Registrar/src/registrar/hub_bundle.py` is the contract; read it, never import or edit it).

## Hosts (v2.1, D45)
- Per role `api` (one HTTPS call, OpenAI-style chat reply, `Authorization: Bearer` from a mode-600 file) or an agent CLI (`claude|agy|opencode|hermes`: the owner's command run in the configured working directory, prompt on stdin, allow-listed env, one optional credential variable). Nothing defaulted: `desk run` builds both hosts from the settings and refuses naming EVERY unset key (`missing_setting:<first>`, reason lists all: `<role>_host`, `<role>_vendor`, `host.<role>.*` needed by that host kind, `feeder_url.*`). `command` is one command line (split with shlex, no shell); `model` goes into the api body and into the agent's hashed parameters. 2026-12-26 (D-2026-12-26-12): the one defaulted key is the model — an unset `host.<role>.model` falls back to the role default in `hosts.py` (`DEFAULT_MODELS`: analyst `mistral-large-4`, counsel `ergo` = alias `flagship-best`; optional long-context radar/evidence pass `RADAR_MODEL` `nemotron-3-super-120b`), overridable per role; the credential stays a mode-600 file path only, never printed or committed.
- Usage is what the host reports. A reported cost is used as is. Tokens without cost are converted with the owner's `price_in_per_mtok.<vendor>` and `price_out_per_mtok.<vendor>` (cost per million tokens, rounded up to 6 places; both must be set, no default, no table). No cost and no price, or no usage at all, is unmetered: the real run gate refuses a host that reports no usage, a mid-run unreadable call is charged `per_call_max_cost` and stops the run `unmetered_host`, and a dry run stops `unmetered_host`, writes no figures and does not count (`has_dry_run` needs `stop_reason='done'`). `unmetered_ok` no longer exists (the setting is refused as unknown).
- `rate_limited` (HTTP 429 or the host's words on a failing reply) stops the run once; no retry anywhere. `host_timeout`, `host_failed` likewise abandon the candidate (it stays pending).
- Analyst and Counsel vendors must differ (`same_vendor`); host vendors must equal the settings vendors (`host_vendor_mismatch`).
- The run record `run.hosts` (jsonb) holds per role `{host, kind, vendor, workdir_hash}`; the hash covers every file in the working directory, the command and the parameters; symlinks and a working directory holding the credential are refused. No secret, path or model text goes in it.
- `RoleHosts.allow_list(feeders)` = DataFeeder, NewsFeeder, Screener, Registrar-Hub plus each host's vendor endpoint (`host:port`); `desk settings check` prints it when a host configuration is supplied.

## v2.1 build block (2026-12-08, branch `v2.1-hosts`)
- `price_in_per_mtok.<vendor>` / `price_out_per_mtok.<vendor>` must be > 0 (also on read); a flat-fee subscription uses a notional price so the cost cap binds.
- `credential_env` deny-list (case-insensitive, like before): PATH HOME SHELL IFS LD_* DYLD_* PYTHON* DESK_* BASH_ENV ENV NODE_OPTIONS NODE_PATH PERL5* RUBY* GIT_* SSH_* *_PROXY TMPDIR USER LOGNAME PWD CDPATH FINNDAEMON_* SSL_CERT_* SSLKEYLOGFILE REQUESTS_CA_BUNDLE CURL_* WGETRC OPENSSL_* NODE_* NPM_CONFIG_* JAVA_* _JAVA*_OPTIONS JDK_JAVA_OPTIONS CLASSPATH ZDOTDIR PROMPT_COMMAND PS4 BASHOPTS SHELLOPTS XDG_* PIP_* UV_* CARGO_* GO(FLAGS|PROXY|PATH|ROOT|BIN|ENV|CACHE|MODCACHE|PRIVATE|SUMDB|NOSUMDB|TOOLCHAIN) CGO_* GCONV_PATH LOCPATH NLSPATH HOSTALIASES RES_OPTIONS MALLOC_* COMSPEC TERMINFO* MANPATH EDITOR VISUAL PAGER GREP_OPTIONS LESS/LESSOPEN/LESSCLOSE/LESSHISTFILE/LESSKEY/LESSCHARSET KRB5* *_BASE_URL *_API_BASE. Lowercase `no_proxy` is refused too. Everything else is allowed (GOOGLE_*, ANTHROPIC_API_KEY, OPENAI_API_KEY, GEMINI_API_KEY pass).
- `desk tokens create NAME --ttl N [--file PATH]` and `desk tokens rotate SELECTOR [--grace N] [--file PATH]`: with `--file` the secret goes only to PATH (mode 600, exclusive create, no symlink, never overwritten, removed again only after a confirmed rollback; the store change and its audit row are one transaction) and only the path is printed; without it the old print-once output is unchanged.
- Settings `feeder_token_file.<DataFeeder|NewsFeeder|Screener|Registrar-Hub>` (absolute path, no code default). `desk run` builds `HttpEvidenceSource` from them (`evidence.from_settings`); unset = `missing_setting:<key>`, unusable (missing, not a regular file, not mode 600, empty, more than one token) = `bad_token_file:<key>`. No `etc/secrets/desk/<feeder>.token` fallback exists in code, none was added. An injected `source` still wins (tests).
- `desk tokens audit --user NAME --json`: JSON list of `NAME.*` tokens with name, status (active|revoked|expired), expires_at, calls, last_used; no secret or hash; NAME is any user part `create` allows (1 to 24 chars, the same validator as `create`; the old 25-29 range is gone; reachable); plain `audit [--failed] [--limit]` unchanged.
- `evidence.from_settings` also refuses (ConfigError naming `feeder_url.<name>`) a non-https feeder URL unless the host is loopback (rule E3).
- `--file` refuses `..` components. An empty database (UndefinedTable) gives one refusal line `schema_not_installed`, exit 4; `desk schema install` (owner DSN) creates the schema and grants if absent, and refuses with exit 4 when roles desk_intake/desk_run are missing.
## Environment
Python 3.12 in `.venv`. Tests: `.venv/bin/pytest`; PostgreSQL tests read `DESK_TEST_PG_DSN` (skip when unset; one throwaway schema per test). Hub end-to-end test needs `DESK_TEST_REGISTRAR_ENV` (see `tests/test_hub_e2e.py`).

## Working style
Short answers, say what was not verified. Do not commit or push unless asked.

## 2026-12-08 decide session (items 4 and 9, R13-approved)
- `desk schema install`: idempotent (`ddl.ensure`), owner DSN as for other commands (`DESK_PG_DSN_OWNER` or `secrets/pg_owner.dsn`), prints `created` or `unchanged`, one-line refusal (exit 4) if the DSN is missing. Admission check unchanged. No minimum price: it stays an owner number, unset.
- `desk settings set` ends with `restart intake to apply` (the intake daemon has no hot reload).
- `SecretFile.write`: temp file in the same directory (mode 600, fsync), exclusive hard-link to the final name (never overwrites), temp deleted on any failure; path hardening unchanged.
- One user-name validator (`tokens.USER_PART`) for `tokens create` and `tokens audit --user`: 1 to 24 chars.
- `credential_env` deny-list (`settings.BAD_ENV`) widened: TLS-trust, loader, runtime-option (Java, Node, Perl, Ruby, Python), shell-startup, XDG, package-manager, `*_BASE_URL` variables.

## 2027-01-01 Validator limits in the prompt
The Analyst prompt states the limits of the active profile
(`prompts.limits_block`). No threshold is written in
`agents/analyst.md`; a test enforces it. Change a limit only with
`desk profile set|use`.

## 2026-12-22 evidence (D83, R13-approved)
Prompt evidence now includes the daily bars table (trusted DataFeeder data, oldest first) and each news item's published_at. No route, CLI, bundle, schema or validator changed. The Toolkit (IF-S21) is still NOT wired into either host adapter.
