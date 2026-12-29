import logging

from langchain_core.messages import BaseMessage
from langchain_core.runnables import RunnableConfig

from .config import AppConfig
from .dispatch import make_dispatch_tool
from .models import invoke_with_resilience
from .skills import SkillInfo, skill_catalog
from .staff.tool_loop import merge_toolset_tools, run_tool_loop
from .state import StaffState
from .tools.opencode_dispatch import opencode_dispatch_tool
from .tools.skills import load_skill_tool

logger = logging.getLogger("staffd.supervisor")

ROSTER = ("ops", "researcher", "drafter", "executor", "reviewer", "planner", "recon", "fixer")

PROMPT = (
    "You are the supervisor of a staff of agents. Choose which staff member handles the user's request: "
    f"{ROSTER}. Reply with exactly one staff name, or FINISH if the work is done. "
    "If the request is ambiguous, multi-step, or needs decomposition, choose planner "
    "first; then dispatch each step it names. "
    "For PentAGI, recon or pentest work on a target, choose recon. "
    "For bugs, defects, or broken configs/services that need diagnosis and a fix, "
    "choose fixer. "
    'You can load a skill with {"tool": "load_skill", "args": {"name": "<skill>"}}. '
    'You can delegate work with {"tool": "dispatch_agent", "args": {"agent": "<staff>", "prompt": "<task>"}}'
    ' (optional "skills": ["<skill-name>"] loads those skills into the sub-agent). '
    "After a dispatch the result arrives as a Tool result message: keep going with it. "
    "Never answer with a status like 'I will wait' - do not finish until you have the "
    "sub-agent's actual deliverable and can report it (including any file path written). "
    "For tasks that need both reading files and writing output, choose executor directly."
)

OPENCODE_PROMPT = (
    'You can run an opencode agent on this Mac with {{"tool": "opencode_dispatch", '
    '"args": {{"agent": "<agent>", "prompt": "<task>"}}}} (allow-listed agents: {agents}). '
    "Use it when that agent is better suited than the staff; its output comes back as a "
    "Tool result."
)


def _validate(name: str, args: dict) -> str | None:
    if name in ("dispatch_agent", "opencode_dispatch"):
        for field in ("agent", "prompt"):
            value = args.get(field)
            if not isinstance(value, str) or not value.strip():
                return f"missing or non-string '{field}'"
        if name == "dispatch_agent" and args.get("skills") is not None:
            skills = args.get("skills")
            if not isinstance(skills, list) or not all(
                isinstance(s, str) and s.strip() for s in skills
            ):
                return "'skills' must be a list of skill names"
        return None
    skill = args.get("name")
    if not isinstance(skill, str) or not skill.strip():
        return "missing or non-string 'name'"
    return None


def supervisor_node(state: StaffState, config: RunnableConfig) -> dict:
    cfg: AppConfig = config["configurable"]["app_config"]
    skills: dict[str, SkillInfo] = config["configurable"].get("skills") or {}
    runner = config["configurable"].get("dispatch_runner")
    depth = state.get("dispatch_depth", 0)

    def invoke(messages: list[BaseMessage]) -> BaseMessage:
        return invoke_with_resilience("supervisor", cfg.models, messages)

    configured = config["configurable"].get("toolset_tools", {}).get("supervisor", {})
    tools, extra = merge_toolset_tools(
        {"load_skill": load_skill_tool(skills, cfg.skills.max_chars)}, configured
    )
    if runner is not None:
        dispatchable = sorted(name for name in cfg.staff if name != "supervisor")
        tools["dispatch_agent"] = make_dispatch_tool(
            dispatchable,
            runner,
            depth,
            dict(config["configurable"]),
            skills=skills,
            max_skill_chars=cfg.skills.max_chars,
        )
    prompt = PROMPT
    catalog = skill_catalog(skills)
    if catalog:
        prompt += "\n\n" + catalog
    pod_names = sorted(cfg.pods.pods)
    roster = (*ROSTER, *pod_names)
    if pod_names:
        prompt += (
            f" You can also route to these pods (each is a sub-supervisor over its "
            f"member staff): {', '.join(pod_names)}."
        )
    if cfg.opencode.agents:
        tools["opencode_dispatch"] = opencode_dispatch_tool(
            timeout=float(cfg.opencode.timeout_s)
        )
        prompt += " " + OPENCODE_PROMPT.format(agents=", ".join(cfg.opencode.agents))
    out = run_tool_loop(invoke, prompt, state.get("messages", []), tools, _validate)
    reply = out["result"].strip()
    first_line = reply.splitlines()[0].strip().strip(".,:") if reply else ""
    if first_line in roster:
        choice = first_line
    elif first_line.lower() == "finish":
        choice = "FINISH"
    else:
        logger.warning("supervisor reply is not an exact role: %r -> FINISH", reply[:80])
        choice = "FINISH"
    # Keep the tool-loop messages (loaded skill bodies, dispatch results) in the
    # graph state so they reach later staff and the job result.
    return {
        "next": choice if choice in roster else "FINISH",
        "messages": out.get("messages") or [],
    }
