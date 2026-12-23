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
