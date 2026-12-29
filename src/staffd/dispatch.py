from collections.abc import Callable

from langchain_core.tools import BaseTool, tool

from .skills import SkillInfo, skill_blocks

DispatchRunner = Callable[[str, str, dict], str]  # (agent, prompt, config) -> result text
MAX_DISPATCH_DEPTH = 2


def make_dispatch_tool(
    agent_names: list[str],
    runner: DispatchRunner,
    depth: int,
    parent_config: dict,
    skills: dict[str, SkillInfo] | None = None,
    max_skill_chars: int = 8000,
) -> BaseTool:
    available_skills: dict[str, SkillInfo] = skills or {}

    @tool
    def dispatch_agent(agent: str, prompt: str, skills: list[str] | None = None) -> str:
        """Run another staff agent as an isolated sub-session and return its result."""
        if depth >= MAX_DISPATCH_DEPTH:
            return "dispatch refused: max depth reached"
        if agent not in agent_names:
            return f"unknown agent: {agent} (available: {', '.join(agent_names)})"
        sub_config = {**parent_config, "dispatch_depth": depth + 1}
        requested = [s for s in (skills or []) if isinstance(s, str)]
        unknown = [s for s in requested if s not in available_skills]
        blocks = skill_blocks(available_skills, requested, max_chars=max_skill_chars)
        full_prompt = prompt
        if blocks:
            full_prompt = "\n\n".join(blocks) + "\n\n" + prompt
        if unknown:
            known = ", ".join(sorted(available_skills)) or "none"
            full_prompt = (
                f"[unknown skills ignored: {', '.join(unknown)}; available: {known}]\n"
                + full_prompt
            )
        return runner(agent, full_prompt, sub_config)

    return dispatch_agent
