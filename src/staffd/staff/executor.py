import logging

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool

from ..config import AppConfig
from ..models import invoke_with_resilience
from ..state import StaffState
from ..tools import run_shell, write_draft
from ..tools.a2a_delegate import a2a_delegate_tool
from ..tools.fleet import fleet_exec_tool
from .. import trust
from ..approvals import SUBAGENT_APPROVAL_REFUSED, pending_from_tool_loop
from .tool_loop import run_tool_loop

logger = logging.getLogger(__name__)

PROMPT = (
    "Your built-in tools are run_shell, write_draft and fleet_exec. "
    "Never invent tool names. "
    "You are the executor staff member - the general-purpose worker. You take a bounded "
    "task and carry it end to end, preferring the smallest safe action. You can run "
    "allow-listed local shell commands with run_shell, run allow-listed commands on fleet "
    "hosts with fleet_exec, and save artifacts with write_draft. "
    'To use a tool, reply with ONLY a JSON object: {"tool": "run_shell", "args": '
    '{"command": "<command>", "role": "executor"}}, {"tool": "fleet_exec", "args": '
    '{"host": "<host>", "command": "<command>", "role": "executor"}}, or '
    '{"tool": "write_draft", "args": {"slug": "<kebab-slug>", "content": "<markdown>", '
    '"role": "executor", "kind": "drafts"}}. Never perform external actions (send, post, '
    "purchase) yourself - those always go through approval. Otherwise reply with plain "
    "prose as your final answer, reporting exactly what you did. Never invent command "
    "output: if you need data, call the tool; if a tool failed, say it failed; answer "
    "only from actual Tool result messages."
)


def _validate(name: str, args: dict) -> str | None:
    if name == "fleet_exec":
        host = args.get("host")
        command = args.get("command")
        if not isinstance(host, str) or not host.strip():
            return "missing or non-string 'host'"
        if not isinstance(command, str) or not command.strip():
            return "missing or non-string 'command'"
        if args.get("role") != "executor":
            return "'role' must be 'executor'"
        return None
    if name == "run_shell":
        command = args.get("command")
        role = args.get("role")
        if not isinstance(command, str) or not command.strip():
            return "missing or non-string 'command'"
        if role != "executor":
            return "'role' must be 'executor'"
        return None
    slug = args.get("slug")
    content = args.get("content")
    if not isinstance(slug, str) or not slug.strip():
        return "missing or non-string 'slug'"
    if not isinstance(content, str) or not content.strip():
        return "missing or non-string 'content'"
    if args.get("role") != "executor":
        return "'role' must be 'executor'"
    if args.get("kind", "drafts") not in ("drafts", "briefings"):
        return "'kind' must be 'drafts' or 'briefings'"
    return None


def executor_node(state: StaffState, config: RunnableConfig) -> dict:
    cfg: AppConfig = config["configurable"]["app_config"]
    mcp_tools: dict[str, BaseTool] = config["configurable"].get("mcp_tools") or {}
    configured: dict[str, BaseTool] = (
        config["configurable"].get("toolset_tools", {}).get("executor", {})
    )
    tools: dict[str, BaseTool] = {
        "run_shell": run_shell,
        "write_draft": write_draft,
        "fleet_exec": fleet_exec_tool,
    }
    delegation: BaseTool | None = (
        a2a_delegate_tool(cfg.a2a.card.delegate_urls)
        if cfg.a2a.card.delegate_urls
        else None
    )
    if delegation is not None:
        tools["a2a_delegate"] = delegation
    tools.update(mcp_tools)
    toolset_tools: dict[str, BaseTool] = {}
    for name, tool in configured.items():
        if name in tools:
            # Shadowing an existing tool would also skip its role check in _validate.
            logger.warning("toolset tool %r shadows an existing tool; skipping", name)
            continue
        toolset_tools[name] = tool
    tools = {**tools, **toolset_tools}

    def invoke(messages):
        return invoke_with_resilience("executor", cfg.models, messages)

    def validate(name: str, args: dict) -> str | None:
        if name in mcp_tools or name in toolset_tools:
            return None  # these validate args against their own input schema
        if delegation is not None and name == delegation.name:
            return None  # the tool validates args against its own input schema
        return _validate(name, args)

    prompt = PROMPT
    if delegation is not None:
        prompt += (
            " You can also call a2a_delegate the same JSON way: "
            '{"tool": "a2a_delegate", "args": {"url": "<peer A2A url>", '
            '"message": "<task>", "skill": "<optional skill>"}} - it delegates to an '
            "allow-listed peer agent and needs human approval."
        )
    if mcp_tools:
        prompt += " You can also call these MCP tools the same JSON way: " + "; ".join(
            f"{name} - {tool.description}" for name, tool in mcp_tools.items()
        )
    if toolset_tools:
        prompt += " You can also call these toolset tools the same JSON way: " + "; ".join(
            f"{name} - {tool.description}" for name, tool in toolset_tools.items()
        )
    out = run_tool_loop(invoke, prompt, state.get("messages", []), tools, validate)
    pending = pending_from_tool_loop(out)
    out.pop("approval", None)
    if pending and trust.is_a2a() and trust.in_subagent():
        return {**out, "result": SUBAGENT_APPROVAL_REFUSED}
    return {**out, "pending_approval": pending} if pending else out
