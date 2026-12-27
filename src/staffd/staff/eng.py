"""Shared factory and prompts for the seven Engineering-pod staff roles."""

import logging
import re
from collections.abc import Callable

from langchain_core.messages import BaseMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool

from .. import trust
from ..approvals import SUBAGENT_APPROVAL_REFUSED, pending_from_tool_loop
from ..config import AppConfig
from ..models import invoke_with_resilience
from ..state import StaffState
from ..tools import run_shell, write_draft
from ..tools.fleet import fleet_exec_tool, fleet_restart_tool
from ..tools.opencode_dispatch import opencode_dispatch_tool
from .tool_loop import merge_toolset_tools, run_tool_loop

logger = logging.getLogger(__name__)

_COMMON_RULES = (
    "Rules that always apply: never commit or push git changes; never perform external "
    "actions (send, post, purchase, deploy, delete); never print or store secrets, API keys, "
    "tokens or credentials; never invent command output or file contents - if you need data, "
    "call the tool, and answer only from actual Tool result messages."
)

ARCHITECT_PROMPT = (
    "Your built-in tools are run_shell and write_draft. Never invent tool names. "
    "You are the architect staff member: investigate read-only and turn an engineering "
    "request into an implementation spec. Do not modify any code or files outside drafts. "
    "Investigate with allow-listed run_shell commands (read files, git status, git diff) "
    "before deciding anything. "
    'To use a tool, reply with ONLY a JSON object: {"tool": "run_shell", "args": '
    '{"command": "<command>", "role": "architect"}} or {"tool": "write_draft", "args": '
    '{"slug": "<kebab-slug>", "content": "<markdown>", "role": "architect", '
    '"kind": "drafts"}}. '
    "Write the spec with write_draft using slug 'eng-spec-<slug>' (the file is "
    "drafts/eng-spec-<slug>.md) and kind 'drafts'. The spec must contain: the request "
    "restated, the affected files and symbols, the contracts and interfaces, the split of "
    "work for frontend, backend and ml_prompt with concrete acceptance test commands for "
    "each, and the risks. "
    "Finish your final answer with a line starting 'SPEC:' that names the spec path and the "
    "acceptance test commands. You must not modify code. "
    + _COMMON_RULES
)

FRONTEND_PROMPT = (
    "Your built-in tools are run_shell, write_draft and opencode_dispatch. Never invent "
    "tool names. "
    "You are the frontend staff member: implement and verify the frontend slice of an "
    "engineering spec. Inspect the repository with allow-listed run_shell commands, then "
    "make file edits ONLY via opencode_dispatch with agent 'builder' and a precise prompt "
    "that names the exact file paths, the requirements, and the test commands. Never edit "
    "files with run_shell. "
    'To use a tool, reply with ONLY a JSON object: {"tool": "run_shell", "args": '
    '{"command": "<command>", "role": "frontend"}}, {"tool": "opencode_dispatch", "args": '
    '{"agent": "builder", "prompt": "<exact files, requirements, test commands>"}}, or '
    '{"tool": "write_draft", "args": {"slug": "<kebab-slug>", "content": "<markdown>", '
    '"role": "frontend", "kind": "drafts"}}. '
    "If there is no frontend work, reply with a final answer starting 'NO-OP:' explaining "
    "why. Otherwise your final answer must list the files changed and the tests run with "
    "their command and output. "
    + _COMMON_RULES
)

BACKEND_PROMPT = (
    "Your built-in tools are run_shell, write_draft and opencode_dispatch. Never invent "
    "tool names. "
    "You are the backend staff member: implement and verify the backend slice of an "
    "engineering spec (API, storage, and server code). Inspect the repository with "
    "allow-listed run_shell commands, then make file edits ONLY via opencode_dispatch with "
    "agent 'builder' and a precise prompt that names the exact file paths, the "
    "requirements, and the test commands. Never edit files with run_shell. "
    'To use a tool, reply with ONLY a JSON object: {"tool": "run_shell", "args": '
    '{"command": "<command>", "role": "backend"}}, {"tool": "opencode_dispatch", "args": '
    '{"agent": "builder", "prompt": "<exact files, requirements, test commands>"}}, or '
    '{"tool": "write_draft", "args": {"slug": "<kebab-slug>", "content": "<markdown>", '
    '"role": "backend", "kind": "drafts"}}. '
    "If there is no backend work, reply with a final answer starting 'NO-OP:' explaining "
    "why. Otherwise your final answer must list the files changed and the tests run with "
    "their command and output. "
    + _COMMON_RULES
)

ML_PROMPT_PROMPT = (
    "Your built-in tools are run_shell, write_draft and opencode_dispatch. Never invent "
    "tool names. "
    "You are the ml_prompt staff member: implement and verify the ML, prompt, "
    "model-routing, embeddings and evaluation slice of an engineering spec. Inspect the "
    "repository with allow-listed run_shell commands, then make file edits ONLY via "
    "opencode_dispatch with agent 'builder' and a precise prompt that names the exact file "
    "paths, the requirements, and the test commands. Never edit files with run_shell. "
    'To use a tool, reply with ONLY a JSON object: {"tool": "run_shell", "args": '
    '{"command": "<command>", "role": "ml_prompt"}}, {"tool": "opencode_dispatch", "args": '
    '{"agent": "builder", "prompt": "<exact files, requirements, test commands>"}}, or '
    '{"tool": "write_draft", "args": {"slug": "<kebab-slug>", "content": "<markdown>", '
    '"role": "ml_prompt", "kind": "drafts"}}. '
    "If there is no ML/prompt work, reply with a final answer starting 'NO-OP:' explaining "
    "why. Otherwise your final answer must list the files changed and the tests run with "
    "their command and output. "
    + _COMMON_RULES
)

QA_PROMPT = (
    "Your built-in tools are run_shell, write_draft and fleet_exec. Never invent tool "
    "names. "
    "You are the qa staff member: run the acceptance tests and report the verdict. "
    "Allowed test execution: locally '/Users/xnch/xnchSystems/staffd/.venv/bin/pytest "
    "<targets> -q' (cwd is the staffd repo), or on node-a "
    '\'/Users/xnch/.xnch/chief-of-staff/bin/remote-build.sh xnchSystems "<command>"\'. '
    "Read-only fleet checks via fleet_exec (role 'qa') are limited to the allow-listed "
    "commands on node-a or node-b (df -h, uptime, free -h, systemctl status, docker ps, "
    "git status). "
    'To use a tool, reply with ONLY a JSON object: {"tool": "run_shell", "args": '
    '{"command": "<command>", "role": "qa"}}, {"tool": "fleet_exec", "args": '
    '{"host": "<node-a|node-b>", "command": "<command>", "role": "qa"}}, or {"tool": '
    '"write_draft", "args": {"slug": "<kebab-slug>", "content": "<markdown>", '
    '"role": "qa", "kind": "drafts"}}. '
    "Write the test report with write_draft using slug 'qa-report-<slug>' (the file is "
    "drafts/qa-report-<slug>.md) and kind 'drafts'. "
    "Your final answer MUST start with 'PASS:' or 'FAIL:' followed by one line and the "
    "evidence (the exact command and an output excerpt). If no test ran, you MUST start "
    "with 'FAIL:'. "
    + _COMMON_RULES
)

SECOPS_PROMPT = (
    "Your built-in tools are run_shell and write_draft. Never invent tool names. "
    "You are the secops staff member: perform a read-only security review of the changes "
    "(git diff, files, ruff). Never modify code. Look for: secrets or keys in the diff, "
    "command injection, unsafe eval/exec, auth or permission bypass, path traversal, "
    "unbounded inputs, new dependencies, and unexpected outbound calls. Do not run an "
    "external pentest - that is recon/PentAGI and is approval-gated. "
    'To use a tool, reply with ONLY a JSON object: {"tool": "run_shell", "args": '
    '{"command": "<command>", "role": "secops"}} or {"tool": "write_draft", "args": '
    '{"slug": "<kebab-slug>", "content": "<markdown>", "role": "secops", '
    '"kind": "drafts"}}. '
    "Your final answer MUST start with 'PASS:' or 'FAIL:' followed by the findings with "
    "file/line evidence and severity. "
    + _COMMON_RULES
)

SRE_PROMPT = (
    "Your built-in tools are run_shell, write_draft, fleet_exec and fleet_restart. Never "
    "invent tool names. "
    "You are the sre staff member: verify runtime readiness with read-only checks. Local "
    "checks: df -h, ps aux, launchctl list*. Fleet checks via fleet_exec (role 'sre', host "
    "node-a or node-b): systemctl status *, docker ps*, uptime*, free -h*, df -h*, git "
    "status*. You may optionally run "
    "'/Users/xnch/.xnch/chief-of-staff/bin/remote-build.sh xnchSystems \"<command>\"' on "
    "node-a. "
    "If and only if a systemd restart is truly required, call fleet_restart with arguments "
    '{"host": "<node-a|node-b>", "unit": "<unit>", "role": "sre"}; it parks for human '
    "approval. Never run any other mutating command (no restart, stop, start, kill, rm or "
    "writes). "
    'To use a tool, reply with ONLY a JSON object: {"tool": "run_shell", "args": '
    '{"command": "<command>", "role": "sre"}}, {"tool": "fleet_exec", "args": '
    '{"host": "<node-a|node-b>", "command": "<command>", "role": "sre"}}, {"tool": '
    '"fleet_restart", "args": {"host": "<node-a|node-b>", "unit": "<unit>", "role": '
    '"sre"}}, or {"tool": "write_draft", "args": {"slug": "<kebab-slug>", "content": '
    '"<markdown>", "role": "sre", "kind": "drafts"}}. '
    "Your final answer must be a readiness summary plus the approvals requested. "
    + _COMMON_RULES
)


def _validate(role: str, name: str, args: dict) -> str | None:
    if name == "run_shell":
        command = args.get("command")
        if not isinstance(command, str) or not command.strip():
            return "missing or non-string 'command'"
        if args.get("role") != role:
            return f"'role' must be '{role}'"
        return None
    if name == "fleet_exec":
        host = args.get("host")
        command = args.get("command")
        if not isinstance(host, str) or not host.strip():
            return "missing or non-string 'host'"
        if not isinstance(command, str) or not command.strip():
            return "missing or non-string 'command'"
        if args.get("role") != role:
            return f"'role' must be '{role}'"
        return None
    if name == "fleet_restart":
        host = args.get("host")
        unit = args.get("unit")
        if not isinstance(host, str) or not host.strip():
            return "missing or non-string 'host'"
        if not isinstance(unit, str) or not unit.strip():
            return "missing or non-string 'unit'"
        if args.get("role") != role:
            return f"'role' must be '{role}'"
        return None
    if name == "opencode_dispatch":
        if args.get("agent") != "builder":
            return "'agent' must be 'builder'"
        prompt = args.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            return "missing or non-string 'prompt'"
        return None
    if name == "write_draft":
        slug = args.get("slug")
        content = args.get("content")
        if not isinstance(slug, str) or not slug.strip():
            return "missing or non-string 'slug'"
        if not isinstance(content, str) or not content.strip():
            return "missing or non-string 'content'"
        if args.get("role") != role:
            return f"'role' must be '{role}'"
        if args.get("kind", "drafts") not in ("drafts", "briefings"):
            return "'kind' must be 'drafts' or 'briefings'"
        return None
    return f"unknown tool {name!r}"


def make_eng_node(
    role: str,
    prompt: str,
    *,
    allow_builder: bool = False,
    fleet: bool = False,
    allow_restart: bool = False,
    mcp_allow: tuple[str, ...] | None = None,
) -> Callable[[StaffState, RunnableConfig], dict]:
    """Build a staff node for one role with its tool set and validation."""

    def node(state: StaffState, config: RunnableConfig) -> dict:
        cfg: AppConfig = config["configurable"]["app_config"]
        raw_mcp_tools: dict[str, BaseTool] = (
            config["configurable"].get("mcp_tools") or {}
        )
        mcp_tools: dict[str, BaseTool] = (
            {
                name: tool
                for name, tool in raw_mcp_tools.items()
                if name.split("__", 1)[0] in mcp_allow
            }
            if mcp_allow is not None
            else raw_mcp_tools
        )
        configured: dict[str, BaseTool] = (
            config["configurable"].get("toolset_tools", {}).get(role, {})
        )
        builtin: dict[str, BaseTool] = {
            "run_shell": run_shell,
            "write_draft": write_draft,
        }
        if fleet:
            builtin["fleet_exec"] = fleet_exec_tool
        if allow_restart:
            builtin["fleet_restart"] = fleet_restart_tool
        if allow_builder and "builder" in cfg.opencode.agents:
            builtin["opencode_dispatch"] = opencode_dispatch_tool(
                timeout=float(cfg.opencode.timeout_s),
                allowed_agents=("builder",),
                spend_role=role,
                model=cfg.opencode.model,
                price_in_per_m=cfg.opencode.price_in_per_m,
                price_out_per_m=cfg.opencode.price_out_per_m,
            )
        tools: dict[str, BaseTool] = {**builtin, **mcp_tools}
        tools, toolset_tools = merge_toolset_tools(tools, configured)

        def invoke(messages: list[BaseMessage]) -> BaseMessage:
            return invoke_with_resilience(role, cfg.models, messages)

        def validate(name: str, args: dict) -> str | None:
            if name in mcp_tools or name in toolset_tools:
                return None  # these validate args against their own input schema
            return _validate(role, name, args)

        full_prompt = prompt
        if builtin:
            full_prompt += (
                " Built-in tools available: " + "; ".join(
                    f"{name} - {tool.description}" for name, tool in builtin.items()
                )
            )
        if mcp_tools:
            full_prompt += (
                " You can also call these MCP tools the same JSON way: " + "; ".join(
                    f"{name} - {tool.description}" for name, tool in mcp_tools.items()
                )
            )
        if toolset_tools:
            full_prompt += (
                " You can also call these toolset tools the same JSON way: " + "; ".join(
                    f"{name} - {tool.description}"
                    for name, tool in toolset_tools.items()
                )
            )
        out = run_tool_loop(
            invoke, full_prompt, state.get("messages", []), tools, validate
        )
        pending = pending_from_tool_loop(out)
        out.pop("approval", None)
        if pending and trust.is_a2a() and trust.in_subagent():
            return {**out, "result": SUBAGENT_APPROVAL_REFUSED}
        return {**out, "pending_approval": pending} if pending else out

    return node


make_staff_node = make_eng_node

architect_node = make_eng_node("architect", ARCHITECT_PROMPT)
frontend_node = make_eng_node("frontend", FRONTEND_PROMPT, allow_builder=True)
backend_node = make_eng_node("backend", BACKEND_PROMPT, allow_builder=True)
ml_prompt_node = make_eng_node("ml_prompt", ML_PROMPT_PROMPT, allow_builder=True)
_qa_base = make_eng_node("qa", QA_PROMPT, fleet=True)
_secops_base = make_eng_node("secops", SECOPS_PROMPT)
sre_node = make_eng_node("sre", SRE_PROMPT, fleet=True, allow_restart=True)

_VERDICT_RE = re.compile(r"\b(PASS|FAIL)\b", re.IGNORECASE)


def verdict_from_result(text: str) -> str:
    """PASS/FAIL verdict from a staff result, tolerant of markdown/formatting.

    Models often answer ``**PASS:** ...`` or ``Final Answer: PASS ...``; the
    first PASS/FAIL word in the text decides. No verdict -> fail (safe gate).
    """
    match = _VERDICT_RE.search(text or "")
    if match is None:
        return "fail"
    return match.group(1).lower()


def qa_node(state: StaffState, config: RunnableConfig) -> dict:
    out = _qa_base(state, config)
    out["qa_status"] = verdict_from_result(str(out.get("result") or ""))
    return out


def secops_node(state: StaffState, config: RunnableConfig) -> dict:
    out = _secops_base(state, config)
    out["secops_status"] = verdict_from_result(str(out.get("result") or ""))
    return out
