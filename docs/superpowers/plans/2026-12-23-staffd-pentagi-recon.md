# staffd PentAGI Recon Agent Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a `recon` staff member to staffd that launches, monitors and harvests PentAGI flows, with every launch gated by a target registry and a human approval.

**Architecture:** A new `pentagi` Python toolset (`src/staffd/tools/pentagi.py`) wraps PentAGI's REST API over the existing node-b SSH tunnel. Launch/stop tools raise `ApprovalRequired`, which the existing approval node turns into a draft + interrupt; approved calls are dispatched by `_approved_action` in `api.py`. A new `recon` LangGraph node gets the toolset, and a target-registry module (`src/staffd/recon_targets.py`) decides scope before anything can launch. Evidence is written to node-b only, via a fixed-argv ssh call inside the tool.

**Tech Stack:** Python 3.13, LangChain/LangGraph, httpx (already a dependency), PyYAML, pytest.

**Spec:** `staffd/docs/superpowers/specs/2026-12-23-staffd-pentagi-recon-design.md`

## Global Constraints

- Run everything from `~/xnchSystems/staffd` (`pytest`, `ruff check src tests`, `mypy src` if configured).
- Python 3.13: relative imports inside the package, full type annotations, `list[...]`/`dict[...]` lowercase generics, no absolute sibling imports.
- No new third-party dependencies: httpx, PyYAML and LangChain are already in the project.
- No secrets in the repo or the CoS workspace: `PENTAGI_API_TOKEN` lives in `~/.xnch/config/env/secrets.env` (chmod 600) and reaches staffd through `bin/staffd.sh`, which sources it.
- Repo rule: **do not commit or push** unless the owner explicitly asks. Task steps therefore end with tests, not commits; Task 8 has one optional commit gated on owner approval.
- Every external call in tests is mocked (httpx.MockTransport / monkeypatched subprocess). No test touches node-b or PentAGI.
- Evidence is written to node-b only. The CoS workspace receives nothing except the approval draft.

---

### Task 1: PentAGI config block

**Files:**
- Modify: `src/staffd/config.py` (add `PentagiConfig`, add `pentagi` to `AppConfig`, load it in `load_config`)
- Modify: `config/staff.yaml` (add a `pentagi:` block)
- Test: `tests/test_pentagi_config.py` (new)

**Interfaces:**
- Produces: `PentagiConfig` with fields `base_url: str`, `provider: str`, `token_env: str`, `ca_bundle: Path | None`, `targets_file: Path`, `ssh_host: str`, `evidence_root: str`; `AppConfig.pentagi: PentagiConfig`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_pentagi_config.py
"""PentAGI settings load from staff.yaml with safe defaults."""

from pathlib import Path

import yaml

from staffd.config import load_config

SRC = Path(__file__).parents[1] / "config"


def _config_dir(tmp_path: Path, pentagi: dict | None = None) -> Path:
    dst = tmp_path / "config"
    dst.mkdir()
    for name in ("models.yaml", "permissions.yaml"):
        (dst / name).write_text((SRC / name).read_text())
    staff = yaml.safe_load((SRC / "staff.yaml").read_text())
    staff["workspace"] = str(tmp_path / "workspace")
    if pentagi is not None:
        staff["pentagi"] = pentagi
    else:
        staff.pop("pentagi", None)
    (dst / "staff.yaml").write_text(yaml.safe_dump(staff))
    return dst


def test_pentagi_defaults_when_block_missing(tmp_path):
    cfg = load_config(_config_dir(tmp_path))
    assert cfg.pentagi.base_url == "https://127.0.0.1:8443"
    assert cfg.pentagi.token_env == "PENTAGI_API_TOKEN"
    assert cfg.pentagi.ssh_host == "node-b"
    assert cfg.pentagi.evidence_root == "~/recon/results"


def test_pentagi_block_overrides(tmp_path):
    cfg = load_config(
        _config_dir(tmp_path, {"base_url": "https://127.0.0.1:9443", "provider": "local"})
    )
    assert cfg.pentagi.base_url == "https://127.0.0.1:9443"
    assert cfg.pentagi.provider == "local"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_pentagi_config.py -v`
Expected: FAIL with `AttributeError: 'AppConfig' object has no attribute 'pentagi'`.

- [ ] **Step 3: Implement**

In `src/staffd/config.py`, next to `AudioConfig`:

```python
class PentagiConfig(BaseModel):
    """PentAGI API access and evidence-store settings."""

    base_url: str = "https://127.0.0.1:8443"
    provider: str = "openai"  # must match a provider configured in PentAGI
    token_env: str = "PENTAGI_API_TOKEN"
    ca_bundle: Path | None = None
    targets_file: Path = Path("~/.xnch/chief-of-staff/state/pentagi-targets.yaml")
    ssh_host: str = "node-b"
    evidence_root: str = "~/recon/results"  # path ON node-b, never expanduser'd locally
```

Add to `AppConfig` (after `audio`):

```python
    pentagi: PentagiConfig = Field(default_factory=PentagiConfig)
```

In `load_config`, next to `audio = ...`:

```python
    pentagi = PentagiConfig(**(staff_raw.get("pentagi") or {}))
```

and add `pentagi=pentagi,` to the `AppConfig(...)` return.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_pentagi_config.py tests/test_config.py -v`
Expected: PASS.

- [ ] **Step 5: Add the block to `config/staff.yaml`**

```yaml
pentagi:
  base_url: https://127.0.0.1:8443
  provider: openai                 # must match a provider name configured in PentAGI
  token_env: PENTAGI_API_TOKEN
  ca_bundle: ~/.xnch/config/pentagi-ca.crt
  targets_file: ~/.xnch/chief-of-staff/state/pentagi-targets.yaml
  ssh_host: node-b
  evidence_root: ~/recon/results
```

Run: `pytest tests/test_pentagi_config.py -v` (the test strips the block for defaults, so it still passes).

---

### Task 2: Target registry

**Files:**
- Create: `src/staffd/recon_targets.py`
- Test: `tests/test_recon_targets.py` (new)

**Interfaces:**
- Produces: `TargetEntry(target: str, basis: str, note: str)`, `RegistryError`, `BASES`, `normalize_target(value: str) -> str`, `load_registry(path: Path) -> list[TargetEntry]`, `match_target(entries: list[TargetEntry], target: str) -> TargetEntry | None`.
- Consumed by: `staffd/tools/pentagi.py` (Task 4).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_recon_targets.py
"""Target registry: scope entries and fail-closed matching."""

from pathlib import Path

import pytest

from staffd.recon_targets import (
    RegistryError,
    TargetEntry,
    load_registry,
    match_target,
    normalize_target,
)


def _registry(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "targets.yaml"
    path.write_text(body)
    return path


def test_normalize_strips_scheme_path_port_case():
    assert normalize_target("https://X-NCH.com:443/recon?q=1") == "x-nch.com"
    assert normalize_target("192.168.50.2") == "192.168.50.2"


def test_exact_hostname_matches(tmp_path):
    entries = load_registry(_registry(tmp_path, "targets:\n- target: x-nch.com\n  basis: owned\n"))
    assert match_target(entries, "https://X-NCH.com/recon").basis == "owned"


def test_subdomain_needs_an_explicit_entry(tmp_path):
    entries = load_registry(_registry(tmp_path, "targets:\n- target: x-nch.com\n  basis: owned\n"))
    assert match_target(entries, "api.x-nch.com") is None


def test_explicit_subdomain_matches(tmp_path):
    entries = load_registry(
        _registry(tmp_path, "targets:\n- target: api.x-nch.com\n  basis: authorized\n")
    )
    assert match_target(entries, "api.x-nch.com").basis == "authorized"


def test_cidr_matches_addresses_only(tmp_path):
    entries = load_registry(_registry(tmp_path, "targets:\n- target: 192.168.50.0/24\n  basis: lab\n"))
    assert match_target(entries, "192.168.50.2").basis == "lab"
    assert match_target(entries, "192.168.1.9") is None
    assert match_target(entries, "not-an-ip") is None


def test_missing_registry_raises(tmp_path):
    with pytest.raises(RegistryError):
        load_registry(tmp_path / "nope.yaml")


def test_malformed_registry_raises(tmp_path):
    with pytest.raises(RegistryError):
        load_registry(_registry(tmp_path, "targets: not-a-list\n"))


def test_invalid_basis_raises(tmp_path):
    with pytest.raises(RegistryError):
        load_registry(_registry(tmp_path, "targets:\n- target: a.com\n  basis: whatever\n"))


def test_match_is_case_and_dot_insensitive(tmp_path):
    entries = [TargetEntry(target="X-NCH.com.", basis="owned")]
    assert match_target(entries, "x-nch.com") is not None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_recon_targets.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'staffd.recon_targets'`.

- [ ] **Step 3: Implement**

```python
# src/staffd/recon_targets.py
"""PentAGI target registry: which targets are in scope, and on what basis."""

from dataclasses import dataclass
from pathlib import Path

import ipaddress
import yaml

BASES = frozenset({"owned", "authorized", "lab", "other"})


class RegistryError(ValueError):
    """The target registry is missing or malformed - callers must fail closed."""


@dataclass(frozen=True)
class TargetEntry:
    target: str
    basis: str
    note: str = ""


def normalize_target(value: str) -> str:
    """Lowercase a host/URL and strip scheme, path, port and trailing dot."""
    text = value.strip().lower()
    for scheme in ("https://", "http://"):
        if text.startswith(scheme):
            text = text[len(scheme):]
    text = text.split("/", 1)[0]
    host, sep, port = text.rpartition(":")
    if sep and port.isdigit():
        text = host
    return text.rstrip(".")


def load_registry(path: Path) -> list[TargetEntry]:
    p = Path(path).expanduser()
    if not p.exists():
        raise RegistryError(f"target registry not found: {p}")
    try:
        raw = yaml.safe_load(p.read_text()) or {}
    except yaml.YAMLError as exc:
        raise RegistryError(f"target registry is not valid YAML: {exc}") from exc
    items = raw.get("targets") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        raise RegistryError("target registry must contain a 'targets' list")
    entries: list[TargetEntry] = []
    for item in items:
        if not isinstance(item, dict) or not item.get("target"):
            raise RegistryError(f"invalid registry entry: {item!r}")
        basis = str(item.get("basis") or "")
        if basis not in BASES:
            raise RegistryError(f"invalid basis {basis!r}; use one of {sorted(BASES)}")
        entries.append(
            TargetEntry(
                target=str(item["target"]),
                basis=basis,
                note=str(item.get("note") or ""),
            )
        )
    return entries


def match_target(entries: list[TargetEntry], target: str) -> TargetEntry | None:
    """Return the registry entry covering `target`, or None. Exact hosts only."""
    candidate = normalize_target(target)
    if not candidate:
        return None
    for entry in entries:
        scope = entry.target.strip()
        if "/" in scope:
            try:
                network = ipaddress.ip_network(scope, strict=False)
                address = ipaddress.ip_address(candidate)
            except ValueError:
                continue
            if address in network:
                return entry
        elif normalize_target(scope) == candidate:
            return entry
    return None
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_recon_targets.py -v`
Expected: PASS.

---

### Task 3: PentAGI client and read-only tools

**Files:**
- Create: `src/staffd/tools/pentagi.py`
- Test: `tests/test_pentagi_tools.py` (new)

**Interfaces:**
- Produces: `configure_pentagi(cfg: PentagiConfig) -> None`, `_client() -> httpx.Client`, tools `pentagi_list_flows(limit: int = 20) -> str`, `pentagi_get_flow(flow_id: int) -> str`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_pentagi_tools.py
"""PentAGI toolset: API calls, approval gating, registry scope, evidence writes."""

import json

import httpx
import pytest

from staffd.config import PentagiConfig
from staffd.tools import pentagi


@pytest.fixture(autouse=True)
def _pentagi_env(monkeypatch, tmp_path):
    monkeypatch.setenv("PENTAGI_API_TOKEN", "test-token")
    pentagi.configure_pentagi(
        PentagiConfig(
            base_url="https://127.0.0.1:8443",
            ca_bundle=None,
            targets_file=tmp_path / "targets.yaml",
            evidence_root="~/recon/results",
        )
    )
    yield


@pytest.fixture
def mock_pentagi(monkeypatch):
    def install(handler):
        real_client = httpx.Client

        def factory(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            return real_client(*args, **kwargs)

        monkeypatch.setattr("staffd.tools.pentagi.httpx.Client", factory)

    return install


def _flows_handler(request: httpx.Request) -> httpx.Response:
    assert request.headers["authorization"] == "Bearer test-token"
    if request.url.path == "/api/v1/flows":
        return httpx.Response(
            200,
            json=[
                {"id": 7, "status": "running", "title": "recon x-nch.com"},
                {"id": 3, "status": "finished", "title": "old"},
            ],
        )
    if request.url.path == "/api/v1/flows/7":
        return httpx.Response(200, json={"id": 7, "status": "running", "title": "recon x-nch.com"})
    return httpx.Response(404, json={"error": "not found"})


def test_list_flows(mock_pentagi):
    mock_pentagi(_flows_handler)
    out = pentagi.pentagi_list_flows.invoke({"limit": 10})
    assert "#7 running recon x-nch.com" in out
    assert "#3 finished old" in out


def test_get_flow(mock_pentagi):
    mock_pentagi(_flows_handler)
    out = pentagi.pentagi_get_flow.invoke({"flow_id": 7})
    assert "#7" in out and "running" in out


def test_auth_failure_is_explained(mock_pentagi):
    mock_pentagi(lambda request: httpx.Response(401))
    out = pentagi.pentagi_list_flows.invoke({})
    assert "auth failed" in out and "Settings -> API" in out


def test_unreachable_is_reported_not_raised(monkeypatch):
    def boom(*args, **kwargs):
        raise httpx.ConnectError("down")

    monkeypatch.setattr("staffd.tools.pentagi.httpx.Client", boom)
    out = pentagi.pentagi_list_flows.invoke({})
    assert out.startswith("pentagi unavailable")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_pentagi_tools.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'staffd.tools.pentagi'`.

- [ ] **Step 3: Implement**

```python
# src/staffd/tools/pentagi.py
"""PentAGI tools - the only code that talks to the PentAGI instance on node-b."""

import os

import httpx
from langchain_core.tools import tool

from ..config import PentagiConfig

TIMEOUT = 20.0
_config: PentagiConfig | None = None


def configure_pentagi(cfg: PentagiConfig) -> None:
    global _config
    _config = cfg


def _cfg() -> PentagiConfig:
    if _config is None:
        raise RuntimeError("pentagi not configured")
    return _config


def _client() -> httpx.Client:
    cfg = _cfg()
    token = os.environ.get(cfg.token_env, "")
    verify: bool | str = str(cfg.ca_bundle.expanduser()) if cfg.ca_bundle else True
    return httpx.Client(
        base_url=cfg.base_url,
        timeout=TIMEOUT,
        verify=verify,
        headers={"Authorization": f"Bearer {token}"} if token else {},
    )


def _failure(resp: httpx.Response) -> str | None:
    if resp.status_code in (401, 403):
        return "pentagi auth failed - recreate the API token in PentAGI Settings -> API"
    if resp.status_code >= 400:
        return f"pentagi error {resp.status_code}"
    return None


def _flows(payload: object) -> list[dict]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict) and isinstance(payload.get("flows"), list):
        return [item for item in payload["flows"] if isinstance(item, dict)]
    return []


@tool
def pentagi_list_flows(limit: int = 20) -> str:
    """List recent PentAGI flows (read-only): id, status, title."""
    try:
        with _client() as client:
            resp = client.get("/api/v1/flows")
    except httpx.HTTPError as exc:
        return f"pentagi unavailable ({exc.__class__.__name__})"
    problem = _failure(resp)
    if problem:
        return problem
    try:
        flows = _flows(resp.json())
    except ValueError:
        return "pentagi returned a non-JSON response"
    lines = [f"#{f.get('id')} {f.get('status')} {f.get('title') or ''}".rstrip() for f in flows[:limit]]
    return "\n".join(lines) if lines else "no flows"


@tool
def pentagi_get_flow(flow_id: int) -> str:
    """Read one PentAGI flow's status and title (read-only)."""
    try:
        with _client() as client:
            resp = client.get(f"/api/v1/flows/{flow_id}")
    except httpx.HTTPError as exc:
        return f"pentagi unavailable ({exc.__class__.__name__})"
    problem = _failure(resp)
    if problem:
        return problem
    try:
        flow = resp.json()
    except ValueError:
        return "pentagi returned a non-JSON response"
    if not isinstance(flow, dict):
        return f"pentagi returned an unexpected flow payload for #{flow_id}"
    return (
        f"#{flow.get('id')} status={flow.get('status')} title={flow.get('title') or ''} "
        f"created={flow.get('created_at') or ''}"
    ).rstrip()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_pentagi_tools.py -v`
Expected: PASS (4 tests).

---

### Task 4: Approval-gated launch and stop

**Files:**
- Modify: `src/staffd/tools/pentagi.py`
- Test: `tests/test_pentagi_tools.py`

**Interfaces:**
- Consumes: `recon_targets.load_registry`, `match_target`, `RegistryError`; `approval_protocol.ApprovalRequired`.
- Produces: tools `pentagi_start_flow(target: str, objective: str, provider: str = "") -> str`, `pentagi_stop_flow(flow_id: int) -> str`; executors `create_flow(arguments: dict) -> str`, `stop_flow(arguments: dict) -> str`; `APPROVED_EXECUTORS: dict[str, Callable[[dict], str]]`.

- [ ] **Step 1: Write the failing tests**

Add to the top imports of `tests/test_pentagi_tools.py`:

```python
from staffd.approval_protocol import ApprovalRequired
```

Then append:

```python


def _write_registry(tmp_path, body="targets:\n- target: x-nch.com\n  basis: owned\n"):
    path = tmp_path / "targets.yaml"
    path.write_text(body)
    return path


def test_start_flow_requires_approval_with_scoped_args(tmp_path):
    _write_registry(tmp_path)
    with pytest.raises(ApprovalRequired) as exc:
        pentagi.pentagi_start_flow.invoke({"target": "x-nch.com", "objective": "passive recon"})
    assert exc.value.tool == "pentagi_start_flow"
    assert exc.value.arguments == {
        "target": "x-nch.com",
        "objective": "passive recon",
        "provider": "openai",
        "basis": "owned",
    }


def test_start_flow_refuses_unregistered_target(tmp_path):
    _write_registry(tmp_path)
    out = pentagi.pentagi_start_flow.invoke({"target": "evil.example", "objective": "x"})
    assert "is not registered" in out
    assert "evil.example" in out


def test_start_flow_refuses_missing_registry(tmp_path):
    out = pentagi.pentagi_start_flow.invoke({"target": "x-nch.com", "objective": "x"})
    assert "registry unusable" in out


def test_create_flow_posts_scoped_input(mock_pentagi):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/api/v1/flows"
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"id": 42, "status": "created", "title": "recon"})

    mock_pentagi(handler)
    out = pentagi.create_flow(
        {"target": "x-nch.com", "objective": "passive recon", "provider": "openai", "basis": "owned"}
    )
    assert "42" in out
    assert "Target: x-nch.com" in seen["input"]
    assert "Scope: owned" in seen["input"]
    assert "Objective: passive recon" in seen["input"]
    assert seen["provider"] == "openai"


def test_stop_flow_requires_approval_then_puts_stop(mock_pentagi):
    with pytest.raises(ApprovalRequired) as exc:
        pentagi.pentagi_stop_flow.invoke({"flow_id": 42})
    assert exc.value.arguments == {"flow_id": 42}

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT"
        assert request.url.path == "/api/v1/flows/42"
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"id": 42, "status": "failed"})

    mock_pentagi(handler)
    out = pentagi.stop_flow({"flow_id": 42})
    assert seen == {"action": "stop"}
    assert "42" in out


def test_approved_executors_cover_the_approval_tools():
    assert set(pentagi.APPROVED_EXECUTORS) == {"pentagi_start_flow", "pentagi_stop_flow"}
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_pentagi_tools.py -v`
Expected: FAIL with `AttributeError: module 'staffd.tools.pentagi' has no attribute 'pentagi_start_flow'`.

- [ ] **Step 3: Implement**

Add to `src/staffd/tools/pentagi.py` (imports at top: `from collections.abc import Callable`, `from ..approval_protocol import ApprovalRequired`, `from ..recon_targets import RegistryError, load_registry, match_target`):

```python
def _scoped_input(arguments: dict) -> str:
    return (
        f"Target: {arguments['target']}\n"
        f"Scope: {arguments['basis']} (registered target)\n"
        f"Objective: {arguments['objective']}\n"
        "Stay strictly within this target and objective. Prefer passive techniques "
        "unless the objective explicitly authorizes active testing."
    )


@tool
def pentagi_start_flow(target: str, objective: str, provider: str = "") -> str:
    """Launch a PentAGI flow on a REGISTERED target. Requires human approval."""
    cfg = _cfg()
    try:
        entries = load_registry(cfg.targets_file)
    except RegistryError as exc:
        return f"target registry unusable ({exc}) - refusing to launch"
    entry = match_target(entries, target)
    if entry is None:
        return f"target {target!r} is not registered in {cfg.targets_file} - refusing to launch"
    raise ApprovalRequired(
        "pentagi_start_flow",
        {
            "target": target.strip(),
            "objective": objective,
            "provider": provider or cfg.provider,
            "basis": entry.basis,
        },
    )


def create_flow(arguments: dict) -> str:
    """Execute an approved launch: POST /api/v1/flows."""
    payload = {"input": _scoped_input(arguments), "provider": arguments["provider"]}
    try:
        with _client() as client:
            resp = client.post("/api/v1/flows", json=payload)
    except httpx.HTTPError as exc:
        return f"pentagi unavailable ({exc.__class__.__name__})"
    problem = _failure(resp)
    if problem:
        return problem
    try:
        flow = resp.json()
    except ValueError:
        return "pentagi accepted the flow but returned a non-JSON response"
    flow_id = flow.get("id") if isinstance(flow, dict) else None
    return f"started flow #{flow_id} for {arguments['target']} - poll with pentagi_get_flow"


@tool
def pentagi_stop_flow(flow_id: int) -> str:
    """Stop a running PentAGI flow. Requires human approval."""
    raise ApprovalRequired("pentagi_stop_flow", {"flow_id": flow_id})


def stop_flow(arguments: dict) -> str:
    """Execute an approved stop: PUT /api/v1/flows/{id} {action: stop}."""
    flow_id = arguments["flow_id"]
    try:
        with _client() as client:
            resp = client.put(f"/api/v1/flows/{flow_id}", json={"action": "stop"})
    except httpx.HTTPError as exc:
        return f"pentagi unavailable ({exc.__class__.__name__})"
    problem = _failure(resp)
    if problem:
        return problem
    return f"stop requested for flow #{flow_id}"


APPROVED_EXECUTORS: dict[str, Callable[[dict], str]] = {
    "pentagi_start_flow": create_flow,
    "pentagi_stop_flow": stop_flow,
}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_pentagi_tools.py -v`
Expected: PASS (10 tests).

---

### Task 5: Evidence pull

**Files:**
- Modify: `src/staffd/tools/pentagi.py`
- Test: `tests/test_pentagi_tools.py`

**Interfaces:**
- Produces: tool `pentagi_pull_report(flow_id: int, slug: str = "") -> str`; helper `_evidence_slug(flow_id: int, slug: str | None) -> str`.

- [ ] **Step 1: Write the failing tests**

Add `import subprocess` to the top imports of `tests/test_pentagi_tools.py`, then append:

```python
def _report_handler(request: httpx.Request) -> httpx.Response:
    assert request.method == "PUT"
    assert request.url.path == "/api/v1/flows/7"
    assert json.loads(request.content) == {"action": "report"}
    return httpx.Response(200, json={"report": "# Findings\n\nopen port 443", "tasks": []})


def test_pull_report_writes_evidence_to_node_b(mock_pentagi, monkeypatch):
    calls = []

    def fake_run(argv, input=None, capture_output=None, text=None, timeout=None, check=False):
        calls.append((argv, input))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr("staffd.tools.pentagi.subprocess.run", fake_run)
    mock_pentagi(_report_handler)

    out = pentagi.pentagi_pull_report.invoke({"flow_id": 7, "slug": "X-NCH.com"})

    assert "saved evidence to node-b ~/recon/results/x-nch.com" in out
    first_argv, first_input = calls[0]
    assert first_argv[:5] == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]
    assert first_argv[5] == "node-b"
    assert first_argv[6] == "mkdir -p ~/recon/results/x-nch.com/raw && cat > ~/recon/results/x-nch.com/findings.md"
    assert "open port 443" in first_input
    assert calls[1][0][6] == "cat > ~/recon/results/x-nch.com/raw/flow-7.json"


def test_pull_report_refuses_unsafe_slug(mock_pentagi, monkeypatch):
    monkeypatch.setattr(
        "staffd.tools.pentagi.subprocess.run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 0, "", ""),
    )
    mock_pentagi(_report_handler)
    out = pentagi.pentagi_pull_report.invoke({"flow_id": 7, "slug": "../escape"})
    assert out.startswith("refused: unsafe evidence slug")


def test_pull_report_surfaces_write_failure(mock_pentagi, monkeypatch):
    def fake_run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 255, "", "ssh: connect failed")

    monkeypatch.setattr("staffd.tools.pentagi.subprocess.run", fake_run)
    mock_pentagi(_report_handler)
    out = pentagi.pentagi_pull_report.invoke({"flow_id": 7, "slug": "x-nch.com"})
    assert "evidence write failed" in out
    assert "ssh: connect failed" in out
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest tests/test_pentagi_tools.py -k pull_report -v`
Expected: FAIL with `AttributeError: module 'staffd.tools.pentagi' has no attribute 'pentagi_pull_report'`.

- [ ] **Step 3: Implement**

Add to `src/staffd/tools/pentagi.py` (imports: `import json`, `import re`, `import subprocess`):

```python
def _evidence_slug(flow_id: int, slug: str | None) -> str:
    raw = (slug or f"flow-{flow_id}").strip().lower()
    if ".." in raw or "/" in raw or "\\" in raw or "\x00" in raw:
        raise ValueError(f"unsafe evidence slug {slug!r}")
    name = re.sub(r"[^a-z0-9._-]+", "-", raw).strip("-.")
    if not name:
        raise ValueError("empty evidence slug")
    return name[:80]


def _write_evidence(remote_command: str, data: str, ssh_host: str) -> subprocess.CompletedProcess[str]:
    argv = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", ssh_host, remote_command]
    return subprocess.run(
        argv, input=data, capture_output=True, text=True, timeout=30, check=False
    )


@tool
def pentagi_pull_report(flow_id: int, slug: str = "") -> str:
    """Fetch a flow's report and save it to the node-b evidence store (read-only on the target)."""
    cfg = _cfg()
    try:
        name = _evidence_slug(flow_id, slug or None)
    except ValueError as exc:
        return f"refused: {exc}"
    try:
        with _client() as client:
            resp = client.put(f"/api/v1/flows/{flow_id}", json={"action": "report"})
    except httpx.HTTPError as exc:
        return f"pentagi unavailable ({exc.__class__.__name__})"
    problem = _failure(resp)
    if problem:
        return problem
    try:
        payload = resp.json()
    except ValueError:
        payload = {"report": resp.text}
    report = payload.get("report") if isinstance(payload, dict) else None
    if not isinstance(report, str) or not report.strip():
        report = json.dumps(payload, indent=2, sort_keys=True)
    raw = json.dumps(payload, indent=2, sort_keys=True)
    root = f"{cfg.evidence_root.rstrip('/')}/{name}"
    first = _write_evidence(
        f"mkdir -p {root}/raw && cat > {root}/findings.md", report, cfg.ssh_host
    )
    if first.returncode != 0:
        detail = first.stderr.strip() or f"exit {first.returncode}"
        return f"evidence write failed ({detail}); report not persisted:\n{report}"
    second = _write_evidence(
        f"cat > {root}/raw/flow-{flow_id}.json", raw, cfg.ssh_host
    )
    if second.returncode != 0:
        detail = second.stderr.strip() or f"exit {second.returncode}"
        return f"findings saved to {root}/findings.md but raw dump failed ({detail})"
    return f"saved evidence to node-b {root}/findings.md (+ raw/flow-{flow_id}.json)"
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_pentagi_tools.py -v`
Expected: PASS (13 tests).

---

### Task 6: Route approved toolset actions in the API

**Files:**
- Modify: `src/staffd/api.py` (`_approved_action`, import)
- Test: `tests/test_approval_roundtrip.py`

**Interfaces:**
- Consumes: `pentagi.APPROVED_EXECUTORS` (Task 4).
- Produces: `_approved_action` dispatches A2A → PentAGI executors → MCP registry.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_approval_roundtrip.py`:

```python
def test_approved_actions_executor_runs_once(tmp_path):
    app = _graph()
    calls = []

    def execute(tool, arguments):
        calls.append((tool, arguments))
        return "flow 42 started"

    cfg = {
        "configurable": {
            "thread_id": "p1",
            "workspace": tmp_path,
            "approved_actions": execute,
        }
    }
    app.invoke(
        {
            "pending_approval": {
                "slug": "pentagi-launch",
                "action": "PentAGI flow launch",
                "target": "x-nch.com",
                "body": "{}",
                "tool": "pentagi_start_flow",
                "arguments": {"target": "x-nch.com", "provider": "openai"},
            }
        },
        config=cfg,
    )
    out = app.invoke(Command(resume="yes"), config=cfg)

    assert calls == [("pentagi_start_flow", {"target": "x-nch.com", "provider": "openai"})]
    assert "flow 42 started" in out["result"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_approval_roundtrip.py::test_approved_actions_executor_runs_once -v`
Expected: PASS already? The approval node already supports `approved_actions`; this test pins the behavior the recon flow relies on. If it passes, keep it as a regression pin. The real new behavior is the dispatch in `_approved_action`:

```python
def test_approved_action_prefers_pentagi_executor(monkeypatch):
    from staffd import api
    from staffd.tools import pentagi

    calls = []
    monkeypatch.setattr(
        pentagi, "APPROVED_EXECUTORS", {"pentagi_start_flow": lambda args: calls.append(args) or "ok"}
    )
    # _approved_action is a closure inside create_app; exercise the mapping it uses.
    assert api.pentagi_tools.APPROVED_EXECUTORS["pentagi_start_flow"]({"target": "x"}) == "ok"
    assert calls == [{"target": "x"}]
```

Run: `pytest tests/test_approval_roundtrip.py -k "approved_action" -v`
Expected: FAIL with `AttributeError: module 'staffd.api' has no attribute 'pentagi_tools'`.

- [ ] **Step 3: Implement**

In `src/staffd/api.py`, add to the imports:

```python
from .tools import pentagi as pentagi_tools
```

Change `_approved_action`:

```python
    def _approved_action(tool: str, arguments: dict) -> str:
        """Execute one human-approved call: A2A, PentAGI toolsets, then MCP."""
        if tool == "a2a_delegate":
            return _a2a_delegate(arguments)
        executor = pentagi_tools.APPROVED_EXECUTORS.get(tool)
        if executor is not None:
            return executor(arguments)
        return registry.execute_approved(tool, arguments)
```

In `create_app`, next to the other `configure_*` calls:

```python
    pentagi_tools.configure_pentagi(cfg.pentagi)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_approval_roundtrip.py tests/test_pentagi_tools.py -v`
Expected: PASS.

---

### Task 7: Recon staff node and wiring

**Files:**
- Create: `src/staffd/staff/recon.py`
- Modify: `src/staffd/graph.py`, `src/staffd/supervisor.py`
- Modify: `config/staff.yaml`, `config/models.yaml`, `config/permissions.yaml`
- Create: `config/toolsets.yaml`
- Test: `tests/test_recon.py` (new)

**Interfaces:**
- Consumes: the `pentagi` toolset tools (Tasks 3-5) via `toolset_tools["recon"]`.
- Produces: `recon.recon_node(state, config) -> dict`; `"recon"` in `supervisor.ROSTER`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_recon.py
"""Recon staff node: drives the PentAGI toolset and surfaces approvals."""

from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from staffd.approval_protocol import ApprovalRequired
from staffd.staff import recon


@tool
def pentagi_list_flows(limit: int = 20) -> str:
    """List flows."""
    return "#1 running demo"


@tool
def pentagi_start_flow(target: str) -> str:
    """Start a flow."""
    raise ApprovalRequired("pentagi_start_flow", {"target": target})


def _cfg(toolset_tools: dict, responses: list[AIMessage], monkeypatch) -> dict:
    replies = iter(responses)
    monkeypatch.setattr(
        recon,
        "invoke_with_resilience",
        lambda role, models, messages: next(replies),
    )
    return {
        "configurable": {
            "app_config": SimpleNamespace(models=None),
            "toolset_tools": {"recon": toolset_tools},
        }
    }


def test_recon_runs_readonly_toolset_tool(monkeypatch):
    cfg = _cfg(
        {"pentagi_list_flows": pentagi_list_flows},
        [
            AIMessage(content='{"tool": "pentagi_list_flows", "args": {"limit": 5}}'),
            AIMessage(content="one flow is running"),
        ],
        monkeypatch,
    )
    out = recon.recon_node({"messages": [HumanMessage("what flows are running?")]}, cfg)
    assert out["result"] == "one flow is running"
    assert any("#1 running demo" in str(m.content) for m in out["messages"])


def test_recon_surfaces_approval(monkeypatch):
    cfg = _cfg(
        {"pentagi_start_flow": pentagi_start_flow},
        [AIMessage(content='{"tool": "pentagi_start_flow", "args": {"target": "x-nch.com"}}')],
        monkeypatch,
    )
    out = recon.recon_node({"messages": [HumanMessage("start recon on x-nch.com")]}, cfg)
    assert out["approval"] == {"tool": "pentagi_start_flow", "arguments": {"target": "x-nch.com"}}
    assert out["result"] == "approval required for pentagi_start_flow"


def test_recon_roster_and_graph():
    from staffd.graph import build_graph
    from staffd.supervisor import ROSTER
    from tests.test_graph_routing import make_cfg

    assert "recon" in ROSTER
    graph = build_graph(make_cfg(), InMemorySaver())
    assert "recon" in graph.get_graph().nodes
```

- [ ] **Step 2: Run test to verify it fails**

Run: `pytest tests/test_recon.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'staffd.staff.recon'`.

- [ ] **Step 3: Implement the node**

```python
# src/staffd/staff/recon.py
from langchain_core.runnables import RunnableConfig

from ..models import invoke_with_resilience
from ..state import StaffState
from .tool_loop import merge_toolset_tools, run_tool_loop

PROMPT = (
    "You are the recon staff member and the only operator of PentAGI, the pentest "
    "framework on node-b. Work only on targets registered in the owner's target "
    "registry and only within the owner's stated objective. "
    "pentagi_list_flows and pentagi_get_flow are read-only and free. "
    "pentagi_start_flow and pentagi_stop_flow require human approval: prepare the "
    "exact target, objective and provider, call the tool, and the approval gate "
    "takes over. After a flow finishes or fails, call pentagi_pull_report to save "
    "the evidence to node-b. Never contact the target yourself, never enter "
    "credentials, never exfiltrate data, and never retry a refused launch. Reply "
    "with flow id, status and evidence path."
)


def recon_node(state: StaffState, config: RunnableConfig) -> dict:
    cfg = config["configurable"]["app_config"]

    def invoke(messages):
        return invoke_with_resilience("recon", cfg.models, messages)

    configured = config["configurable"].get("toolset_tools", {}).get("recon", {})
    tools, extra = merge_toolset_tools({}, configured)
    prompt = PROMPT
    if extra:
        prompt += " You can also call these toolset tools the same JSON way: " + "; ".join(
            f"{name} - {tool.description}" for name, tool in extra.items()
        )

    def validate(name: str, args: dict) -> str | None:
        if name in extra:
            return None
        return f"unknown tool {name!r}"

    return run_tool_loop(invoke, prompt, state.get("messages", []), tools, validate)
```

- [ ] **Step 4: Wire the node**

`src/staffd/graph.py`:

```python
from .staff import assistant, drafter, executor, ops, planner, post_ideator, recon, researcher, reviewer
```

```python
    g.add_node("recon", recon.recon_node)
```

```python
    nodes = {name: name for name in ("supervisor", "ops", "researcher", "drafter", "executor", "reviewer", "planner", "recon", "post-ideator")}
```

```python
            "recon": "recon",
```

```python
    for name in ("ops", "researcher", "drafter", "executor", "reviewer", "planner", "recon", "post-ideator"):
```

`src/staffd/supervisor.py`:

```python
ROSTER = ("ops", "researcher", "drafter", "executor", "reviewer", "planner", "recon")
```

Add one sentence to `PROMPT` after the planner sentence:

```python
    "For PentAGI, recon or pentest work on a target, choose recon. "
```

- [ ] **Step 5: Add role config**

`config/staff.yaml` under `staff:`:

```yaml
  recon:
    mission: Drive PentAGI flows on registered targets, with approval on every launch.
    model_role: recon
```

`config/models.yaml` under `roles:` (mirror `planner`):

```yaml
  recon:
    provider: llm-stack
    model: ornith
    base_url: http://127.0.0.1:8765
    api_key_env: null
    fallback: [supervisor-local]
    capabilities: {native_tools: false, context_limit: 65536, max_prompt_chars: 24000}
    requires: {min_context: 8192}
```

`config/permissions.yaml` under `roles:`:

```yaml
  recon:
    shell_allow: []
    write_roots: []
    external: []
```

`config/toolsets.yaml` (new file):

```yaml
toolsets:
  pentagi:
    python:
      - staffd.tools.pentagi:pentagi_list_flows
      - staffd.tools.pentagi:pentagi_get_flow
      - staffd.tools.pentagi:pentagi_start_flow
      - staffd.tools.pentagi:pentagi_stop_flow
      - staffd.tools.pentagi:pentagi_pull_report
agents:
  roles:
    recon: [pentagi]
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `pytest tests/test_recon.py tests/test_graph_routing.py tests/test_config.py -v`
Expected: PASS.

---

### Task 8: Ops rollout (tunnel, CA, token, deploy, live smoke)

**Files:**
- Modify: `~/Library/LaunchAgents/com.xnch.node-b-tunnel.plist` (add the 8443 forward)
- Modify: `~/.xnch/config/env/secrets.env` (add `PENTAGI_API_TOKEN`)
- Modify: `~/.agents/skills/recon-ops/SKILL.md` (document the staffd driver)
- Modify: `docs/superpowers/specs/2026-12-23-staffd-pentagi-recon-design.md` (mark implemented)

- [ ] **Step 1: Extend the tunnel**

Add `-L 8443:127.0.0.1:8443` to the `ProgramArguments` in
`~/Library/LaunchAgents/com.xnch.node-b-tunnel.plist` (after the 8888 forward), then:

```bash
launchctl bootout gui/$UID/com.xnch.node-b-tunnel
launchctl bootstrap gui/$UID ~/Library/LaunchAgents/com.xnch.node-b-tunnel.plist
nc -z 127.0.0.1 8443 && echo tunnel-up
```

Expected: `tunnel-up`.

- [ ] **Step 2: Pin the TLS cert and add the token**

In the PentAGI UI (`https://127.0.0.1:8443`, Settings -> PentAGI API), create an API token.

```bash
mkdir -p ~/.xnch/config
openssl s_client -connect 127.0.0.1:8443 -servername localhost </dev/null 2>/dev/null \
  | openssl x509 > ~/.xnch/config/pentagi-ca.crt
chmod 600 ~/.xnch/config/env/secrets.env
printf '\nPENTAGI_API_TOKEN=<token>\n' >> ~/.xnch/config/env/secrets.env   # replace <token> with the UI value
```

Expected: `openssl x509 -in ~/.xnch/config/pentagi-ca.crt -noout -subject` prints a subject.

- [ ] **Step 3: Create the target registry**

```bash
cat > ~/.xnch/chief-of-staff/state/pentagi-targets.yaml <<'EOF'
targets:
  - target: x-nch.com
    basis: owned
    note: xnch-operated site
    added: 2026-12-23
EOF
```

- [ ] **Step 4: Deploy staffd**

Run the full suite first: `pytest` (from `~/xnchSystems/staffd`) and
`ruff check src tests`. Then restart:

```bash
launchctl kickstart -k gui/$UID/com.xnch.staffd
curl -s http://127.0.0.1:4700/health
```

Expected: health 200; `/staff` lists `recon`.

- [ ] **Step 5: Live smoke (read-only, then one approved launch)**

Read-only: submit a job asking recon to list flows; confirm the PentAGI UI shows the same flows.

Then one launch against an owned target with a passive objective. The job must park at `awaiting_approval`; inspect the draft under `~/.xnch/chief-of-staff/drafts/`, approve it with `/approve <slug>`, and watch:

```bash
curl -s http://127.0.0.1:4700/jobs | python3 -m json.tool | head -40
```

Expected: the flow appears in PentAGI; after it finishes, evidence exists at
`ssh node-b 'ls ~/recon/results/x-nch.com'` (`findings.md`, `raw/flow-<id>.json`).

Negative test: ask recon to launch on an unregistered target; expected refusal in the reply, and no approval draft created.

- [ ] **Step 6: Update docs and the skill**

Append a "staffd driver" section to `~/.agents/skills/recon-ops/SKILL.md` listing the five tools, the registry path and the approval rule. Mark the spec status as implemented.

- [ ] **Step 7 (optional, only if the owner asks): commit**

```bash
git -C ~/xnchSystems/staffd status -sb
git -C ~/xnchSystems/staffd add src/staffd/config.py src/staffd/recon_targets.py src/staffd/tools/pentagi.py \
  src/staffd/staff/recon.py src/staffd/graph.py src/staffd/supervisor.py src/staffd/api.py \
  config/staff.yaml config/models.yaml config/permissions.yaml config/toolsets.yaml \
  tests/test_pentagi_config.py tests/test_recon_targets.py tests/test_pentagi_tools.py \
  tests/test_recon.py tests/test_approval_roundtrip.py docs/superpowers/specs/2026-12-23-staffd-pentagi-recon-design.md \
  docs/superpowers/plans/2026-12-23-staffd-pentagi-recon.md
git -C ~/xnchSystems/staffd commit -m "feat(staff): recon node driving PentAGI behind a target registry and approval gate"
```
