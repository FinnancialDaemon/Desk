"""Host adapters (design 4.6 S12 "Hosts", D45): `api` (one HTTPS call to an OpenAI-style chat endpoint with the owner's token) and the
agent CLIs `claude`, `agy`, `opencode`, `hermes` (the owner's command, run in a configured working directory, prompt on stdin).

What each adapter guarantees, and nothing else:
- usage: tokens in, tokens out and cost as the HOST reports them; a reply with neither a cost nor both token counts flips
  `reports_usage` to False (the pipeline then refuses a measured dry run and a real run, and says so). Tokens without a cost are converted
  by the pipeline with the owner's `price_in_per_mtok.<vendor>` / `price_out_per_mtok.<vendor>`; with no price they are unmetered. Format read: ONE envelope, a JSON object with `result`|`text`|`response`|`output` and
  `usage.{input_tokens|prompt_tokens, output_tokens|completion_tokens}` and `total_cost_usd`|`usage.cost`|`cost`. NOT verified against any
  real CLI; the command line (flags that make a CLI print it) is the owner's configuration.
- `rate_limited` (HTTP 429, or the host's own words with a failing reply) raises HostStop once: no retry here or anywhere.
- the model session never sees a credential in argv or prompt; an agent child gets an allow-listed environment (+HOME) and, if configured,
  exactly one credential variable; the working directory may not hold the credential or any symbolic link.
- the working-directory hash covers every file (skills, MCP config, system prompt), the command and the parameters, and goes into the run record.
Nothing is defaulted except the model: a missing endpoint, command, working directory, time limit or credential
file is refused by name; an unset `host.<role>.model` falls back to the Desk LLM host role default (DEFAULT_MODELS).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import signal
import ssl
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .creds import load_credential, load_env_credential, scrub, tool_env
from .errors import ConfigError, Refused
from .host import HostResult, HostStop, Usage

NAMES = ("api", "claude", "agy", "opencode", "hermes")
AGENTS = NAMES[1:]
ROLES = ("analyst", "counsel")
# Desk LLM defaults (D-2026-12-26-12): the host is the LLM host provider; the ids are exactly the ones
# the owner's provider notes lists on the endpoint ("<id>" in OpenCode references). analyst =
# mistral-large-4 (orchestration/analysis), counsel = ergo (alias flagship-best, the adversarial
# second opinion); the optional long-context evidence/radar pass uses nemotron-3-super-120b.
# Every model is overridable per role with `host.<role>.model`. The credential is still read
# only from its mode-600 file path: no key in code, logs or commits.
DEFAULT_MODELS = {"analyst": "mistral-large-4", "counsel": "ergo"}
RADAR_MODEL = "nemotron-3-super-120b"          # optional long-context evidence/radar passes
# The LLM host base URL (the owner's provider notes) and the chat endpoint the `api`
# host posts to; the API key itself is never in code: credential_var names
# the KEY=VALUE line of the credential file that is read at runtime.
LLM_BASE_URL = "https://<LLM_HOST>/v1"
LLM_CHAT_ENDPOINT = LLM_BASE_URL + "/chat/completions"
LLM_CREDENTIAL_VAR = "LLM_API_KEY"
FEEDER_NAMES = ("DataFeeder", "NewsFeeder", "Screener", "Registrar-Hub")
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
RATE_RE = re.compile(r"rate[_ -]?limit|too many requests|\b429\b", re.I)
TEXT_KEYS = ("result", "text", "response", "output")
MAX_OUT = 1_000_000


@dataclass(frozen=True)
class HostSpec:
    name: str                                    # api | claude | agy | opencode | hermes
    vendor: str                                  # the vendor id the settings use (analyst_vendor / counsel_vendor)
    endpoint: str | None = None                  # the vendor endpoint URL (allow-list); for api the chat endpoint itself
    command: tuple | None = None                 # agent: argv (executable first)
    workdir: Path | None = None                  # agent: skills, MCP config, system prompt live here
    time_limit_seconds: int | None = None
    credential_file: Path | None = None          # mode 600, the Desk OS user's
    credential_var: str | None = None            # KEY=VALUE secrets file:
                                                 # read this line at runtime
    credential_env: str | None = None            # agent: the one variable the child gets the credential in (optional)
    ca_cert: str | None = None                   # api: endpoint CA bundle;
                                                 # TLS verify stays ON
    params: tuple = ()                           # ((key, value), ...): sent in the api body; hashed for an agent


def _need(spec: HostSpec, *fields):
    miss = [f for f in fields if getattr(spec, f) in (None, (), "") and not (f == "params")]
    if miss:
        raise Refused(f"missing_setting:host.{spec.name}.{miss[0]}", f"host {spec.name} ({spec.vendor}): unset {', '.join(miss)} (the owner's configuration; no default)")


def _endpoint_hostport(url: str) -> str:
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("https", "http") or not u.hostname:
        raise ConfigError("a host endpoint must be an http(s) URL")
    if u.scheme == "http" and u.hostname not in LOOPBACK:
        raise ConfigError("a host endpoint must be https (http only for loopback)")
    return f"{u.hostname}:{u.port or (443 if u.scheme == 'https' else 80)}"


# --- working directory hash ----------------------------------------------------------------------------------------------------
def workdir_hash(spec: HostSpec) -> str:
    """sha256 over every file of the working directory (path and content), the command and the parameters. Symbolic links are refused:
    the hash could not vouch for what they point to."""
    wd = Path(spec.workdir) if spec.workdir else None
    if wd is None or not wd.is_dir():
        raise ConfigError("the host working directory does not exist")
    files = []
    for root, dirs, names in os.walk(wd, followlinks=False):
        for n in sorted(dirs + names):
            if (Path(root) / n).is_symlink():
                raise ConfigError("the host working directory holds a symbolic link")
        dirs.sort()
        for n in sorted(names):
            p = Path(root) / n
            files.append([p.relative_to(wd).as_posix(), hashlib.sha256(p.read_bytes()).hexdigest()])
    doc = {"host": spec.name, "files": sorted(files), "command": list(spec.command or ()), "params": [[str(k), str(v)] for k, v in spec.params]}
    return hashlib.sha256(json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


# --- usage envelope ------------------------------------------------------------------------------------------------------------
def _dec(v):
    if isinstance(v, bool) or v is None:
        return None
    try:
        d = Decimal(str(v))
    except InvalidOperation:
        return None
    return d if d.is_finite() and d >= 0 else None            # negative or NaN/Infinity is an unreadable figure


def _int(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else None


def parse_envelope(raw: str) -> tuple[str, Usage | None, bool]:
    """(text, usage, is_error). Not JSON, or JSON without usable usage, gives usage None."""
    try:
        obj = json.loads(raw, parse_float=Decimal)
    except ValueError:
        return raw, None, False
    if not isinstance(obj, dict):
        return raw, None, False
    text = next((obj[k] for k in TEXT_KEYS if isinstance(obj.get(k), str)), "")
    u = obj.get("usage") if isinstance(obj.get("usage"), dict) else {}
    tin = _int(u.get("input_tokens", u.get("prompt_tokens")))
    tout = _int(u.get("output_tokens", u.get("completion_tokens")))
    cost = _dec(obj.get("total_cost_usd", u.get("cost", obj.get("cost"))))
    usage = Usage(tin, tout, cost) if (tin is not None or tout is not None or cost is not None) else None
    return text, usage, bool(obj.get("is_error"))


def _complete(u: Usage | None) -> bool:
    return u is not None and (u.cost is not None or (u.tokens_in is not None and u.tokens_out is not None))


def _stop_text(secret: str | None, text: str) -> str:
    return scrub(text, secret or "")[:200]


# --- adapters ------------------------------------------------------------------------------------------------------------------
class _Base:
    def __init__(self, spec: HostSpec):
        self.spec, self.reports_usage = spec, True
        self._secret = None
        self.credential = None
        if spec.credential_file is not None:
            if spec.credential_var:
                self.credential = load_env_credential(
                    Path(spec.credential_file), spec.credential_var)
            else:
                self.credential = load_credential(Path(spec.credential_file))
            self._secret = self.credential.reveal()

    def describe(self) -> dict:
        s = self.spec
        return {"host": s.name, "kind": "api" if s.name == "api" else "agent", "vendor": s.vendor,
                "workdir_hash": workdir_hash(s) if s.name != "api" else None}


class AgentHost(_Base):
    def __init__(self, spec: HostSpec):
        super().__init__(spec)
        wd = Path(spec.workdir)
        if not wd.is_dir():
            raise ConfigError("the host working directory does not exist")
        workdir_hash(spec)                                           # refuses links
        if self._secret:
            for p in wd.rglob("*"):
                if p.is_file() and self._secret.encode() in p.read_bytes():
                    raise ConfigError("the host working directory holds the credential (R12)")
        self._exe = tuple(spec.command)

    def _env(self) -> dict:
        env = tool_env(os.environ)
        if os.environ.get("HOME"):
            env["HOME"] = os.environ["HOME"]
        if self.credential is not None and self.spec.credential_env:
            env[self.spec.credential_env] = self._secret
        return env

    def run_session(self, role: str, vendor: str, prompt: str, tools) -> HostResult:
        s = self.spec
        try:
            p = subprocess.Popen(list(self._exe), cwd=str(s.workdir), env=self._env(), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, start_new_session=True)
        except OSError:
            raise HostStop("host_failed", f"host {s.name}: the command could not be started") from None
        try:
            out, err = p.communicate(prompt, timeout=s.time_limit_seconds)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            p.communicate()
            raise HostStop("host_timeout", f"host {s.name} exceeded its time limit") from None
        out, err = out[:MAX_OUT], err[:MAX_OUT]
        text, usage, is_error = parse_envelope(out.strip())
        if p.returncode != 0 or is_error:
            if RATE_RE.search(out + "\n" + err):
                raise HostStop("rate_limited", f"host {s.name} answered rate_limited; the run stops, nothing is retried")
            raise HostStop("host_failed", f"host {s.name} failed (exit {p.returncode})")
        if not _complete(usage):
            self.reports_usage = False
        return HostResult(text, usage)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class ApiHost(_Base):
    def __init__(self, spec: HostSpec):
        super().__init__(spec)
        self.params = {str(k): v for k, v in spec.params}                    # JSON types kept (numbers, booleans)
        try:
            json.dumps(self.params)
        except (TypeError, ValueError):
            raise ConfigError("host api parameters must be JSON values") from None
        # direct to the allow-listed endpoint: no proxy, and a redirect is
        # an error (it could leave the allow-list). ca_cert (e.g. the LLM host
        # internal CA): verification stays CERT_REQUIRED, never disabled.
        handlers = [urllib.request.ProxyHandler({}), _NoRedirect()]
        if spec.ca_cert:
            try:
                ctx = ssl.create_default_context(cafile=str(spec.ca_cert))
            except (OSError, ssl.SSLError):
                raise ConfigError(
                    "host api: the ca_cert file cannot be loaded; "
                    "TLS verify is never disabled") from None
            assert ctx.verify_mode == ssl.CERT_REQUIRED
            handlers.append(urllib.request.HTTPSHandler(context=ctx))
        self._opener = urllib.request.build_opener(*handlers)

    def run_session(self, role: str, vendor: str, prompt: str, tools) -> HostResult:
        s = self.spec
        body = json.dumps({**self.params, "messages": [{"role": "user", "content": prompt}]}).encode()
        req = urllib.request.Request(s.endpoint, data=body, method="POST",
                                     headers={"Content-Type": "application/json", "Authorization": "Bearer " + self._secret})
        try:
            with self._opener.open(req, timeout=s.time_limit_seconds) as r:
                raw = r.read(MAX_OUT).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            e.close()
            if e.code == 429:
                raise HostStop("rate_limited", f"host api ({s.vendor}) answered 429 rate_limited; the run stops, nothing is retried") from None
            raise HostStop("host_failed", f"host api ({s.vendor}) answered HTTP {e.code}") from None
        except TimeoutError:
            raise HostStop("host_timeout", "host api exceeded its time limit") from None
        except (urllib.error.URLError, OSError):
            raise HostStop("host_failed", f"host api ({s.vendor}) is unreachable") from None
        try:
            obj = json.loads(raw, parse_float=Decimal)
            text = obj["choices"][0]["message"]["content"]
            if not isinstance(text, str):
                raise TypeError
        except (ValueError, KeyError, IndexError, TypeError):
            raise HostStop("host_failed", "host api returned a reply of an unknown shape") from None
        u = obj.get("usage") if isinstance(obj.get("usage"), dict) else {}
        usage = Usage(_int(u.get("prompt_tokens", u.get("input_tokens"))), _int(u.get("completion_tokens", u.get("output_tokens"))), _dec(u.get("cost"))) \
            if u else None
        if not _complete(usage):
            self.reports_usage = False
        return HostResult(text, usage)


def build_host(spec: HostSpec):
    if spec.name not in NAMES:
        raise ConfigError(f"unknown host {spec.name!r}; one of {', '.join(NAMES)}")
    if spec.name == "api":
        _need(spec, "endpoint", "credential_file", "time_limit_seconds")
        if not dict(spec.params).get("model"):
            raise Refused("missing_setting:host.api.model", "host api: the model parameter is unset (the owner's configuration; no default)")
        _endpoint_hostport(spec.endpoint)
        return ApiHost(spec)
    _need(spec, "endpoint", "command", "workdir", "time_limit_seconds")
    _endpoint_hostport(spec.endpoint)
    return AgentHost(spec)


# --- host construction from the owner's settings (D45) ------------------------------------------------------------------------
def missing_keys(st) -> list[str]:
    """Every setting key a run needs to build its two hosts and reach the four Server services; nothing is
    defaulted except the model (an unset host.<role>.model falls back to DEFAULT_MODELS[role])."""
    miss = []
    for role in ROLES:
        for k in (f"{role}_host", f"{role}_vendor"):
            if st.get(k) is None:
                miss.append(k)
        need = ("endpoint", "credential_file", "time_limit_seconds") if st.get(f"{role}_host") == "api" \
            else ("endpoint", "command", "workdir", "time_limit_seconds")
        if st.get(f"{role}_host") is not None:
            miss += [f"host.{role}.{f}" for f in need if st.get(f"host.{role}.{f}") is None]
            if st.get(f"{role}_host") != "api":                        # an agent's credential needs both its file and its variable
                f_, e_ = (st.get(f"host.{role}.credential_{x}") for x in ("file", "env"))
                if (f_ is None) != (e_ is None):
                    miss.append(f"host.{role}.credential_{'env' if e_ is None else 'file'}")
    miss += [f"feeder_url.{n}" for n in FEEDER_NAMES if st.get(f"feeder_url.{n}") is None]
    return miss


def from_settings(st) -> "RoleHosts":
    """Builds the RoleHosts the settings describe. Refuses naming EVERY missing key (`missing_setting:<first>`)."""
    miss = missing_keys(st)
    if miss:
        raise Refused(f"missing_setting:{miss[0]}", f"unset: {', '.join(miss)} (the owner's configuration, `desk settings set`; only the model defaults)")
    specs = []
    for role in ROLES:
        g = lambda f, role=role: st.get(f"host.{role}.{f}")
        name = st.get(f"{role}_host")
        model = g("model") or DEFAULT_MODELS[role]                     # Desk LLM host default; host.<role>.model overrides it
        if name == "api":                                              # an api role ignores fields that belong to an agent
            params = [("model", model)]
            temp = g("temperature")                                    # optional; unset = the provider's default
            if temp is not None:
                params.append(("temperature", float(temp)))
            specs.append(HostSpec(name=name, vendor=st.get(f"{role}_vendor"),
                                  endpoint=g("endpoint"),
                                  time_limit_seconds=g("time_limit_seconds"),
                                  credential_file=Path(g("credential_file")),
                                  credential_var=g("credential_var"),
                                  ca_cert=g("ca_cert"), params=tuple(params)))
            continue
        try:
            command = tuple(shlex.split(g("command")))
        except ValueError:
            raise ConfigError(f"host.{role}.command in the settings file is not a command line") from None
        specs.append(HostSpec(
            name=name, vendor=st.get(f"{role}_vendor"), endpoint=g("endpoint"), command=command, workdir=Path(g("workdir")),
            time_limit_seconds=g("time_limit_seconds"), credential_file=Path(g("credential_file")) if g("credential_file") else None,
            credential_var=g("credential_var"),
            credential_env=g("credential_env"), params=(("model", model),)))
    return RoleHosts(*specs)


def api_host_settings(credential_file, ca_cert, time_limit_seconds=600) -> dict:
    """The D-2026-12-26-12 wiring as settings keys: both roles on the LLM host
    `api` host (endpoint above, models from DEFAULT_MODELS), the key read at
    runtime from `credential_file`'s LLM_API_KEY line, TLS verified against
    `ca_cert`. Returns the key/value dict; nothing is stored or defaulted
    here (`desk settings api-host` writes it via Settings.set)."""
    out: dict = {}
    for role in ROLES:
        out[f"{role}_host"] = "api"
        # vendors must differ (same_vendor): one provider, two role ids
        out[f"{role}_vendor"] = f"api-host-{role}"
        out[f"host.{role}.endpoint"] = LLM_CHAT_ENDPOINT
        out[f"host.{role}.credential_file"] = str(credential_file)
        out[f"host.{role}.credential_var"] = LLM_CREDENTIAL_VAR
        out[f"host.{role}.ca_cert"] = str(ca_cert)
        out[f"host.{role}.time_limit_seconds"] = time_limit_seconds
    return out


def feeders_from_settings(st) -> dict:
    return {n: st.get(f"feeder_url.{n}") for n in FEEDER_NAMES}


# --- one host per role ---------------------------------------------------------------------------------------------------------
class RoleHosts:
    """The AgentHost the run job uses: dispatches by role, refuses equal vendors, and describes itself for the run record."""

    def __init__(self, analyst, counsel):
        specs = [x if isinstance(x, HostSpec) else x.spec for x in (analyst, counsel)]
        if specs[0].vendor == specs[1].vendor:
            raise Refused("same_vendor", "the Analyst and the Counsel must be different vendors (F2)")
        self.hosts = {r: (build_host(x) if isinstance(x, HostSpec) else x) for r, x in zip(ROLES, (analyst, counsel))}

    @property
    def reports_usage(self) -> bool:
        return all(h.reports_usage for h in self.hosts.values())

    def vendors(self) -> tuple[str, str]:
        return self.hosts["analyst"].spec.vendor, self.hosts["counsel"].spec.vendor

    def run_session(self, role: str, vendor: str, prompt: str, tools) -> HostResult:
        h = self.hosts[role]
        if vendor != h.spec.vendor:
            raise Refused("host_vendor_mismatch", f"the {role} host serves vendor {h.spec.vendor}, settings say {vendor}")
        return h.run_session(role, vendor, prompt, tools)

    def describe(self) -> dict:
        return {r: h.describe() for r, h in self.hosts.items()}

    def allow_list(self, feeders: dict) -> list[str]:
        """The run job's network allow-list (host:port): the four Server services and each configured host's vendor endpoint."""
        miss = [n for n in FEEDER_NAMES if not feeders.get(n)]
        if miss:
            raise Refused(f"missing_setting:feeder_url.{miss[0]}", f"unset: {', '.join(miss)} (the Server service URLs the run job may reach)")
        urls = [feeders[n] for n in FEEDER_NAMES] + [h.spec.endpoint for h in self.hosts.values()]
        return sorted({_endpoint_hostport(u) for u in urls})
