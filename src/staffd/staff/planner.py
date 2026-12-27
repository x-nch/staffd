from langchain_core.runnables import RunnableConfig

from ..config import AppConfig, fallback_names
from ..models import invoke_with_resilience
from ..state import StaffState
from ..tools import run_shell, write_draft
from .tool_loop import merge_toolset_tools, run_tool_loop

PROMPT = (
    "You have exactly these tools: write_draft, run_shell. Never invent tool names. "
    "You can read workspace files with run_shell limited to your shell allowlist. "
    "You are the planner staff member: turn the request into a short ordered plan "
    "before the staff executes it. Each step names exactly one staff member (ops, "
    "researcher, drafter, executor, reviewer) and its acceptance check; resolve "
    "unknowns as explicit first steps; at most 10 steps; if the request is already "
    "single-step, say so in one line. Save the plan first with write_draft: "
    '{"tool": "write_draft", "args": {"slug": "plan-<short-kebab-slug>", '
    '"content": "<markdown plan>", "role": "planner", "kind": "drafts"}}. '
    "The slug must be a single filename component: no slashes, no '..'. "
    "To use a tool, reply with ONLY a JSON object and put EVERY argument (including "
    "\"role\") inside \"args\": "
    '{"tool": "run_shell", "args": {"command": "<command>", "role": "planner"}} '
    "or "
    '{"tool": "write_draft", "args": {"slug": "plan-<short-kebab-slug>", '
    '"content": "<markdown plan>", "role": "planner", "kind": "drafts"}}. '
    "Never put \"role\" at the top level. Then reply with the plan itself. You never "
    "take external actions."
)

MODEL_ROUTING_NOTE = (
    " Model routing / cost: the routes below show each model role and cost_tier: "
    "cost_tier 0 = free (local llm-stack or OpenRouter ':free' tier), cost_tier >= 1 = "
    "paid. Prefer local and free models (e.g. ornith, qwen3-14b, free-glm, nemotron); "
    "only name a free alternative if a step needs a different model. Never plan paid "
    "cloud usage (e.g. subq) unless the user explicitly asks for it."
)


def model_routing_guide(cfg: AppConfig) -> str:
    """Staff -> model role -> model/tier lines, generated from the live config."""
    lines = ["Configured model routes (role: provider/model, cost_tier, fallback):"]
    for name in sorted(cfg.models.roles):
        spec = cfg.models.roles[name]
        fallbacks = ", ".join(fallback_names(spec)) or "none"
        lines.append(
            f"- {name}: {spec.provider.value}/{spec.model} "
            f"(cost_tier={spec.capabilities.cost_tier}, fallback: {fallbacks})"
        )
    staff = [name for name in sorted(cfg.staff) if name != "supervisor"]
    if staff:
        lines.append("Staff -> model role:")
        for name in staff:
            role = cfg.staff[name].model_role
            tier = (
                cfg.models.roles[role].capabilities.cost_tier
                if role in cfg.models.roles
                else "unknown"
            )
            lines.append(f"- {name}: {role} (cost_tier={tier})")
    return "\n".join(lines)


def shell_allowlist_note(cfg: AppConfig) -> str:
    """List the planner's allowed run_shell patterns so it does not try ping/dig/etc."""
    role_perm = cfg.permissions.roles.get("planner")
    if role_perm is not None and role_perm.shell_allow:
        patterns = "; ".join(role_perm.shell_allow)
        return (
            f"Allowed run_shell command patterns (the whole command must match one exactly; "
            f"no chaining, pipes or redirection): {patterns}. "
            f"If a check you want is not in this list (for example ping or dig), do NOT call "
            f"run_shell for it - make it a step for ops or executor instead."
        )
    return "Allowed run_shell commands: none. Do not call run_shell; put system checks as steps for ops or executor."


def _validate(name: str, args: dict) -> str | None:
    if name == "run_shell":
        command = args.get("command")
        if not isinstance(command, str) or not command.strip():
            return "missing or non-string 'command'"
        if args.get("role") != "planner":
            return "'role' must be 'planner' inside the \"args\" object"
        return None
    slug = args.get("slug")
    if not isinstance(slug, str) or not slug.strip():
        return "missing or non-string 'slug'"
    content = args.get("content")
    if not isinstance(content, str) or not content.strip():
        return "missing or non-string 'content'"
    if args.get("role") != "planner":
        return "'role' must be 'planner' inside the \"args\" object"
    kind = args.get("kind", "drafts")
    if not isinstance(kind, str) or not kind.strip():
        return "non-string 'kind'"
    if kind != "drafts":
        return "'kind' must be 'drafts' for the planner"
    return None


def planner_node(state: StaffState, config: RunnableConfig) -> dict:
    cfg: AppConfig = config["configurable"]["app_config"]

    def invoke(messages):
        return invoke_with_resilience("planner", cfg.models, messages)

    configured = config["configurable"].get("toolset_tools", {}).get("planner", {})
    tools, extra = merge_toolset_tools(
        {"write_draft": write_draft, "run_shell": run_shell}, configured
    )
    prompt = (
        PROMPT
        + "\n\n"
        + shell_allowlist_note(cfg)
        + "\n\n"
        + model_routing_guide(cfg)
        + "\n"
        + MODEL_ROUTING_NOTE
    )
    if extra:
        prompt += (
            " Additional tools available to you (beyond write_draft and run_shell): "
            + "; ".join(f"{name} - {tool.description}" for name, tool in extra.items())
            + '. Call them with ONLY a JSON object of the form '
            '{"tool": "<name>", "args": {...}}.'
        )

    def validate(name: str, args: dict) -> str | None:
        if name in extra:
            return None
        return _validate(name, args)

    return run_tool_loop(invoke, prompt, state.get("messages", []), tools, validate)
