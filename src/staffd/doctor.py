"""staffd doctor: validate configuration and environment without starting the server.

Run with ``python -m staffd.doctor`` (optional ``--config-dir DIR``).
Prints PASS / WARN / FAIL lines and exits 0 when there are no failures, 1 otherwise.
Secret values are never printed - only the names of missing env vars.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from .config import AppConfig, ModelSpec, Provider, load_config
from .routing import ModelRouter, probe_healthy
from .scheduler import CronError, parse_cron
from .skills import discover_skills


@dataclass
class DoctorReport:
    lines: list[str] = field(default_factory=list)
    passed: int = 0
    warnings: int = 0
    failures: int = 0

    def ok(self, message: str) -> None:
        self.passed += 1
        self.lines.append(f"PASS {message}")

    def warn(self, message: str) -> None:
        self.warnings += 1
        self.lines.append(f"WARN {message}")

    def fail(self, message: str) -> None:
        self.failures += 1
        self.lines.append(f"FAIL {message}")

    @property
    def exit_code(self) -> int:
        return 1 if self.failures else 0


def _check_models(
    cfg: AppConfig,
    report: DoctorReport,
    env: Mapping[str, str],
    probe: Callable[[ModelSpec], bool],
) -> None:
    router = ModelRouter(cfg.models, probe=probe)
    if cfg.models.default_role not in cfg.models.roles:
        report.fail(
            f"models.default_role {cfg.models.default_role!r} is not defined in models.yaml"
        )
    for name, spec in sorted(cfg.staff.items()):
        if spec.model_role not in cfg.models.roles:
            report.fail(
                f"staff {name!r} model_role {spec.model_role!r} is not defined in models.yaml"
            )
    for alias, role in sorted(cfg.models.chat_models.items()):
        if role not in cfg.models.roles:
            report.fail(
                f"models.chat_models {alias!r} -> {role!r} is not defined in models.yaml"
            )
    required = {
        cfg.models.default_role,
        *(spec.model_role for spec in cfg.staff.values()),
        *cfg.models.chat_models.values(),
    }
    for role in sorted(cfg.models.roles):
        spec = cfg.models.roles[role]
        if spec.api_key_env and not env.get(spec.api_key_env):
            report.warn(
                f"model role {role!r}: env {spec.api_key_env} is not set "
                "(primary endpoint skipped; fallbacks may still work)"
            )
        chain = router.chain(role, env=dict(env))
        if not chain:
            message = (
                f"model role {role!r}: no model endpoint available "
                "(check env vars, capability requirements and fallbacks)"
            )
            if role in required:
                report.fail(message)
            else:
                report.warn(message + " - role is not used by any staff/chat model")
            continue
        described = " -> ".join(f"{s.provider}/{s.model}@{s.base_url}" for s in chain)
        report.ok(f"model role {role!r}: {described}")
    seen: set[str] = set()
    for role in sorted(cfg.models.roles):
        for spec in router.chain(role, env=dict(env)):
            key = router.key(spec)
            if key in seen:
                continue
            seen.add(key)
            if spec.provider is Provider.llm_stack:
                up = probe(spec)
                if up:
                    report.ok(f"llm-stack endpoint {key} health probe: up")
                else:
                    report.warn(f"llm-stack endpoint {key} health probe: down")


def _check_permissions(cfg: AppConfig, report: DoctorReport) -> None:
    for name in sorted(cfg.staff):
        if name not in cfg.permissions.roles:
            report.warn(f"staff {name!r} has no role entry in permissions.yaml")
    for role, policy in sorted(cfg.permissions.roles.items()):
        if role not in cfg.staff:
            report.warn(f"permissions.yaml role {role!r} does not match a staff role")
        for pattern in policy.shell_allow:
            if pattern.strip() in ("*", "* *"):
                report.warn(
                    f"permissions role {role!r} allows any shell command via {pattern!r}"
                )
    for role, policy in sorted(cfg.permissions.roles.items()):
        report.ok(
            f"permissions role {role!r}: {len(policy.shell_allow)} shell patterns, "
            f"{len(policy.write_roots)} write roots, {len(policy.fleet.shell_allow)} fleet patterns"
        )
    for host, target in sorted(cfg.permissions.hosts.defaults.items()):
        report.ok(f"fleet host {host!r}: {target.user}@{target.address}")


def _check_mcp(cfg: AppConfig, report: DoctorReport) -> None:
    for server in cfg.mcp.servers:
        if not server.enabled:
            continue
        exe = server.command[0] if server.command else ""
        if not exe:
            report.fail(f"MCP server {server.name!r} has an empty command")
            continue
        if shutil.which(exe) or Path(exe).expanduser().exists():
            report.ok(
                f"MCP server {server.name!r}: {exe} "
                f"({len(server.read_only_tools)} read-only patterns)"
            )
        else:
            report.fail(f"MCP server {server.name!r}: command {exe!r} not found")


def _check_skills(cfg: AppConfig, report: DoctorReport) -> None:
    if not cfg.skills.dirs:
        report.warn("skills.dirs is empty; no skills will be discovered")
        return
    for directory in cfg.skills.dirs:
        if not directory.expanduser().is_dir():
            report.warn(f"skills dir {directory} does not exist")
    skills = discover_skills(cfg.skills.dirs)
    report.ok(
        f"skills discovered: {len(skills)} from "
        + ", ".join(str(d) for d in cfg.skills.dirs)
    )


def _check_schedules(cfg: AppConfig, report: DoctorReport) -> None:
    for entry in cfg.schedules.entries:
        try:
            parse_cron(entry.cron)
        except CronError as exc:
            report.fail(f"schedule {entry.name!r}: invalid cron {entry.cron!r}: {exc}")
            continue
        state = "enabled" if entry.enabled else "disabled"
        report.ok(
            f"schedule {entry.name!r}: cron {entry.cron!r} ({state}, "
            f"misfire={entry.misfire_policy.value})"
        )
    if not cfg.schedules.entries:
        report.warn("no schedules configured")


def _check_toolsets(cfg: AppConfig, report: DoctorReport) -> None:
    for role, names in sorted(cfg.toolsets.agents.roles.items()):
        if role not in cfg.staff:
            report.warn(f"toolsets.yaml assigns toolsets to unknown staff role {role!r}")
        for name in names:
            if name not in cfg.toolsets.toolsets:
                report.fail(
                    f"toolsets.yaml: role {role!r} references unknown toolset {name!r}"
                )
    for name, spec in sorted(cfg.toolsets.toolsets.items()):
        report.ok(
            f"toolset {name!r}: {len(spec.python)} python, "
            f"{len(spec.bash)} bash, {len(spec.mcp)} mcp tools"
        )


def _check_workspace(cfg: AppConfig, report: DoctorReport) -> None:
    workspaces = {
        Path(spec.workspace).expanduser()
        for spec in cfg.staff.values()
        if spec.workspace is not None
    }
    for workspace in sorted(workspaces):
        if workspace.is_dir():
            report.ok(f"workspace exists: {workspace}")
        else:
            report.warn(f"workspace does not exist yet: {workspace}")


def _check_opencode(cfg: AppConfig, report: DoctorReport) -> None:
    if not cfg.opencode.agents:
        return
    binary = shutil.which("opencode")
    if binary:
        report.ok(
            f"opencode binary: {binary} "
            f"(allowed agents: {', '.join(cfg.opencode.agents)})"
        )
    else:
        report.warn("opencode binary not on PATH; opencode_dispatch will fail")


def run_doctor(
    config_dir: Path,
    env: Mapping[str, str] | None = None,
    probe: Callable[[ModelSpec], bool] | None = None,
) -> DoctorReport:
    """Validate ``config_dir`` and return a structured report (no side effects)."""
    env = os.environ if env is None else env
    probe = probe or probe_healthy
    report = DoctorReport()
    try:
        cfg = load_config(config_dir)
    except Exception as exc:  # noqa: BLE001 - doctor must report, never traceback
        report.fail(f"config failed to load from {config_dir}: {exc}")
        return report
    report.ok(
        f"config loaded from {config_dir}: {len(cfg.staff)} staff, "
        f"{len(cfg.models.roles)} model roles, {len(cfg.mcp.servers)} MCP servers, "
        f"{len(cfg.schedules.entries)} schedules, {len(cfg.toolsets.toolsets)} toolsets"
    )
    _check_models(cfg, report, env, probe)
    _check_permissions(cfg, report)
    _check_mcp(cfg, report)
    _check_skills(cfg, report)
    _check_schedules(cfg, report)
    _check_toolsets(cfg, report)
    _check_workspace(cfg, report)
    _check_opencode(cfg, report)
    return report


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    config_dir = Path(__file__).parents[2] / "config"
    if "--config-dir" in args:
        index = args.index("--config-dir")
        if index + 1 >= len(args):
            print("--config-dir needs a path", file=sys.stderr)
            return 2
        config_dir = Path(args[index + 1]).expanduser()
    report = run_doctor(config_dir)
    print(f"staffd doctor - config dir: {config_dir}")
    for line in report.lines:
        print(line)
    print()
    print(
        f"Summary: {report.passed} passed, {report.warnings} warnings, "
        f"{report.failures} failed"
    )
    return report.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
