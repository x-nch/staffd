from collections.abc import Callable

from langchain_core.tools import BaseTool, tool

DispatchRunner = Callable[[str, str, dict], str]  # (agent, prompt, config) -> result text
MAX_DISPATCH_DEPTH = 2


def make_dispatch_tool(
    agent_names: list[str],
    runner: DispatchRunner,
    depth: int,
    parent_config: dict,
) -> BaseTool:
    @tool
    def dispatch_agent(agent: str, prompt: str) -> str:
        """Run another staff agent as an isolated sub-session and return its result."""
        if depth >= MAX_DISPATCH_DEPTH:
            return "dispatch refused: max depth reached"
        if agent not in agent_names:
            return f"unknown agent: {agent} (available: {', '.join(agent_names)})"
        sub_config = {**parent_config, "dispatch_depth": depth + 1}
        return runner(agent, prompt, sub_config)

    return dispatch_agent
