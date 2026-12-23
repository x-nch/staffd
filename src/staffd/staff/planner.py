from langchain_core.runnables import RunnableConfig

from ..config import AppConfig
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
    "The slug must be a single filename component: no slashes, no '..'. Then reply "
    "with the plan itself. You never take external actions."
)


def _validate(name: str, args: dict) -> str | None:
    if name == "run_shell":
        command = args.get("command")
        if not isinstance(command, str) or not command.strip():
            return "missing or non-string 'command'"
        if args.get("role") != "planner":
            return "'role' must be 'planner'"
        return None
    slug = args.get("slug")
    if not isinstance(slug, str) or not slug.strip():
        return "missing or non-string 'slug'"
    content = args.get("content")
    if not isinstance(content, str) or not content.strip():
        return "missing or non-string 'content'"
    if args.get("role") != "planner":
        return "'role' must be 'planner'"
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
    prompt = PROMPT
    if extra:
        prompt += " You can also call these toolset tools the same JSON way: " + "; ".join(
            f"{name} - {tool.description}" for name, tool in extra.items()
        )

    def validate(name: str, args: dict) -> str | None:
        if name in extra:
            return None
        return _validate(name, args)

    return run_tool_loop(invoke, prompt, state.get("messages", []), tools, validate)
