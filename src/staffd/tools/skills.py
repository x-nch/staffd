from langchain_core.tools import BaseTool, tool

from ..skills import SkillInfo


def load_skill_tool(skills: dict[str, SkillInfo], max_chars: int = 8000) -> BaseTool:
    @tool
    def load_skill(name: str) -> str:
        """Load a skill's instructions by name."""
        info = skills.get(name)
        if info is None:
            available = ", ".join(sorted(skills)) or "none"
            return f"unknown skill: {name} (available: {available})"
        return f"# Skill: {name}\n{info.body[:max_chars]}"

    return load_skill
