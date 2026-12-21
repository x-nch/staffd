# staffd Phase 2 - Fleet Execution Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A `fleet_exec` tool that lets staff roles run policy-checked commands on node-a/node-b over ssh, with the same permission model as local shell.

**Architecture:** New `src/staffd/tools/fleet.py` owns host resolution (ssh / ssh -J), per-host policy checks and execution behind an injectable runner. `permissions.yaml` gains a per-role `fleet` block (hosts + command allowlists). ops/executor nodes gain the tool. Backend is swappable (`ssh` now, queue later).

**Tech Stack:** Python 3.13, pydantic, subprocess, ssh, pytest.

**Spec:** `docs/superpowers/specs/2026-12-19-staffd-fleet-architecture-design.md` (section "FleetExec tool")

## Global Constraints

- Work in `~/xnchSystems/staffd` on the Mac; no git commits (AGENTS.md).
- No new dependencies.
- Backward compatible: existing `permissions.yaml` without the `fleet` block loads unchanged (empty fleet policy = no fleet access).
- Safety: host allowlist, per-host command allowlist (fnmatch), same forbidden chaining tokens as local shell, timeout, output cap. Never run a command on a host not explicitly allowed for that role.
- Hosts: `node-a` = 192.168.1.10 (user x-nch), `node-b` = 192.168.50.2 via `ssh -J x-nch@192.168.1.10`.
- Tests: `.venv/bin/python -m pytest` when `.venv` exists, else `python3 -m pytest`.

---

### Task 1: Fleet policy config

**Files:**
- Modify: `src/staffd/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces:

```python
class FleetHost(BaseModel):
    address: str
    user: str = "x-nch"
    jump: str | None = None          # e.g. "x-nch@192.168.1.10"

class FleetTarget(BaseModel):
    defaults: dict[str, FleetHost] = {}     # name -> host
    roles: dict[str, list[str]] = {}        # role -> allowed host names

class HostPolicy(BaseModel):
    shell_allow: list[str] = []

class PermissionSet(BaseModel):
    ...existing...
    fleet: HostPolicy = HostPolicy()   # per-role command allowlist for fleet hosts
```

- `PermissionsConfig` gains `hosts: FleetTarget = FleetTarget()`.

- [ ] **Step 1: Failing tests** (append to `tests/test_config.py`, reuse the file's `_load`-style helper)

```python
def test_fleet_permissions_parse_and_default(tmp_path):
    cfg = _load(tmp_path, permissions={
        "roles": {"ops": {"shell_allow": [], "fleet": {"shell_allow": ["df -h*"]}}},
        "hosts": {
            "defaults": {"node-b": {"address": "192.168.50.2", "jump": "x-nch@192.168.1.10"}},
            "roles": {"ops": ["node-b"]},
        },
    })
    assert cfg.permissions.roles["ops"].fleet.shell_allow == ["df -h*"]
    assert cfg.permissions.hosts.defaults["node-b"].jump == "x-nch@192.168.1.10"
    assert cfg.permissions.hosts.roles["ops"] == ["node-b"]
    # untouched role defaults to empty fleet policy
    assert cfg.permissions.roles.get("researcher") is None or cfg.permissions.roles["researcher"].fleet.shell_allow == []
```

(`_load` must now also accept a `permissions=` dict and write it as `permissions.yaml`; extend the Task 1 phase-1 helper if needed.)

- [ ] **Step 2: Verify failure** - `python3 -m pytest tests/test_config.py -q`.
- [ ] **Step 3: Implement** the models above in `config.py`; `PermissionSet.fleet: HostPolicy = Field(default_factory=HostPolicy)`; `PermissionsConfig.hosts: FleetTarget = Field(default_factory=FleetTarget)`; `FleetTarget.defaults/roles` use `Field(default_factory=dict)`.
- [ ] **Step 4: Verify pass.**

---

### Task 2: fleet_exec tool with injectable runner

**Files:**
- Create: `src/staffd/tools/fleet.py`
- Test: `tests/test_fleet_tool.py`

**Interfaces:**
- Consumes: `PermissionSet`, `FleetTarget`, `check_shell`-style forbidden-token rules (`staffd.permissions`).
- Produces:

```python
class FleetDenied(Exception): ...

@dataclass
class FleetResult:
    host: str
    command: str
    returncode: int
    stdout: str
    stderr: str

Runner = Callable[[list[str], float], subprocess.CompletedProcess]

def build_ssh_argv(host: FleetHost, command: str) -> list[str]: ...
def configure_fleet(target: FleetTarget) -> None: ...
def fleet_exec(host: str, command: str, role: str,
               runner: Runner | None = None, timeout: float = 30.0,
               max_output: int = 8000) -> str: ...
```

`build_ssh_argv` for `node-b`: `["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-J", "x-nch@192.168.1.10", "x-nch@192.168.50.2", command]`; without jump: `["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "x-nch@192.168.50.2", command]`.

`fleet_exec` policy order: host in `hosts.defaults` AND host in `hosts.roles[role]`; forbidden tokens (reuse `permissions._FORBIDDEN` via a shared helper); command matches one of `permissions.roles[role].fleet.shell_allow` globs. Output truncated to `max_output` with `[truncated]`.

- [ ] **Step 1: Failing tests**

```python
import subprocess
from staffd.config import FleetHost, FleetTarget, HostPolicy, PermissionSet
from staffd.tools.fleet import FleetDenied, build_ssh_argv, configure_fleet, fleet_exec


def _policy(hosts=("node-b",), allow=("df -h*",)):
    configure_fleet(FleetTarget(
        defaults={"node-b": FleetHost(address="192.168.50.2", jump="x-nch@192.168.1.10")},
        roles={"ops": list(hosts)},
    ))
    return PermissionSet(shell_allow=[], fleet=HostPolicy(shell_allow=list(allow)))


def _runner(calls, rc=0, out="ok"):
    def run(argv, timeout):
        calls.append((argv, timeout))
        return subprocess.CompletedProcess(argv, rc, stdout=out, stderr="")
    return run


def test_ssh_argv_with_and_without_jump():
    h = FleetHost(address="192.168.50.2", jump="x-nch@192.168.1.10")
    argv = build_ssh_argv(h, "uptime")
    assert argv[:6] == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]
    assert "-J" in argv and argv[-1] == "uptime"
    assert "-J" not in build_ssh_argv(FleetHost(address="192.168.1.10"), "uptime")


def test_exec_runs_allowed_command():
    calls = []
    out = fleet_exec("node-b", "df -h", "ops", runner=_runner(calls), policy=_policy())
    assert out == "ok"
    assert calls[0][0][-1] == "df -h"


def test_exec_denies_host_not_allowed_for_role():
    import pytest
    with pytest.raises(FleetDenied):
        fleet_exec("node-b", "df -h", "researcher", runner=_runner([]), policy=_policy())


def test_exec_denies_command_not_allowlisted():
    import pytest
    with pytest.raises(FleetDenied):
        fleet_exec("node-b", "rm -rf /", "ops", runner=_runner([]), policy=_policy())


def test_exec_denies_chaining_tokens():
    import pytest
    with pytest.raises(FleetDenied):
        fleet_exec("node-b", "df -h; reboot", "ops", runner=_runner([]), policy=_policy(allow=("df -h*",)))


def test_exec_truncates_output():
    out = fleet_exec("node-b", "df -h", "ops", runner=_runner([], out="x" * 9000),
                     policy=_policy(), max_output=100)
    assert len(out) <= 120 and "[truncated]" in out
```

- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** `fleet.py` per the interface; `fleet_exec` signature gains `policy: PermissionSet | None = None` (falls back to the configured one, like local shell). Default runner:

```python
def _default_runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
```

Non-zero return code: return formatted text `f"exit {rc}\n{stdout}\n{stderr}"` (truncated) rather than raising - the model sees the failure. Timeout (`subprocess.TimeoutExpired`): return `f"timeout after {timeout}s on {host}"`.

- [ ] **Step 4: Verify pass.**

---

### Task 3: Wire fleet_exec into ops and executor roles

**Files:**
- Modify: `src/staffd/staff/ops.py`, `src/staffd/staff/executor.py`
- Test: `tests/test_ops_fleet.py` (new) or extend `tests/test_graph_routing.py`

**Interfaces:**
- Consumes: `fleet_exec` (Task 2).
- Produces: both nodes expose `fleet_exec` in their tools dict with prompt text telling the model the JSON shape:

```json
{"tool": "fleet_exec", "args": {"host": "node-b", "command": "df -h", "role": "ops"}}
```

- [ ] **Step 1: Failing test** - with a stubbed `invoke` returning a tool-call message for `fleet_exec`, the ops node validates and invokes it (monkeypatch `staffd.tools.fleet.fleet_exec` or pass a fake tool dict). Assert: wrong role in args → validation error string; unknown host → permission-denied observation passes back to the model.
- [ ] **Step 2: Verify failure.**
- [ ] **Step 3: Implement** - add `fleet_exec` to the tools dict, extend the node prompt with the JSON shape, extend `_validate` (host and command must be non-empty strings).
- [ ] **Step 4: Full suite green.**

---

### Task 4: Real permissions.yaml fleet policy + docs

**Files:**
- Modify: `config/permissions.yaml`, `README.md`

- [ ] **Step 1:** Add conservative real policy (merge with existing content):

```yaml
hosts:
  defaults:
    node-a: {address: 192.168.1.10}
    node-b: {address: 192.168.50.2, jump: x-nch@192.168.1.10}
  roles:
    ops: [node-a, node-b]
    executor: [node-a, node-b]
roles:
  ops:
    fleet:
      shell_allow:
        - "df -h*"
        - "uptime*"
        - "free -h*"
        - "systemctl status *"
        - "docker ps*"
        - "git status*"
  executor:
    fleet:
      shell_allow:
        - "git status*"
        - "git log --oneline*"
        - "ls *"
```

- [ ] **Step 2:** Load-check with `load_config(Path("config"))`.
- [ ] **Step 3:** README section "Fleet execution": host map, per-role policy, safety rules (allowlist + no chaining + timeout + cap), and how to add a host or a command.
- [ ] **Step 4:** Full suite green.
