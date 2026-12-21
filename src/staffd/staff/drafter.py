from langchain_core.runnables import RunnableConfig

from ..config import AppConfig
from ..models import invoke_with_resilience
from ..state import StaffState
from ..tools import run_shell, write_draft
from .tool_loop import merge_toolset_tools, run_tool_loop

PROMPT = (
    "You have exactly these tools: write_draft, run_shell. Never invent tool names. "
    "You can read files with run_shell limited to your shell allowlist. "
    "You are the drafter staff member. You can save drafts with write_draft. To save a "
    'draft, reply with ONLY a JSON object of the form {"tool": "write_draft", "args": '
    '{"slug": "<short-kebab-slug>", "content": "<markdown body>", "role": "drafter", '
    '"kind": "drafts"}}. '
    "`kind` is 'drafts' (default) or 'briefings'. The slug must be a single filename "
    "component: no slashes, no '..'. Otherwise reply with plain prose as your final "
    "answer, summarizing what you saved. Never send anything externally yourself; "
    "external actions always go through approval."
)


def _validate(name: str, args: dict) -> str | None:
    if name == "run_shell":
        command = args.get("command")
        if not isinstance(command, str) or not command.strip():
            return "missing or non-string 'command'"
        if args.get("role") != "drafter":
            return "'role' must be 'drafter'"
        return None
    slug = args.get("slug")
    if not isinstance(slug, str) or not slug.strip():
        return "missing or non-string 'slug'"
    content = args.get("content")
    if not isinstance(content, str) or not content.strip():
        return "missing or non-string 'content'"
    if args.get("role") != "drafter":
        return "'role' must be 'drafter'"
    kind = args.get("kind", "drafts")
    if not isinstance(kind, str) or not kind.strip():
        return "non-string 'kind'"
    return None


def drafter_node(state: StaffState, config: RunnableConfig) -> dict:
    cfg: AppConfig = config["configurable"]["app_config"]

    def invoke(messages):
        return invoke_with_resilience("drafter", cfg.models, messages)

    configured = config["configurable"].get("toolset_tools", {}).get("drafter", {})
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
