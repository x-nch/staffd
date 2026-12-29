from dataclasses import dataclass
from pathlib import Path

import yaml


@dataclass(frozen=True)
class SkillInfo:
    name: str
    description: str
    path: Path
    body: str


def _split_skill(text: str) -> tuple[dict | None, str]:
    """Return (frontmatter, body); frontmatter is None when declared but malformed."""
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) != 3:
            return None, text
        try:
            meta = yaml.safe_load(parts[1]) or {}
        except yaml.YAMLError:
            return None, text
        if not isinstance(meta, dict):
            return None, text
        return meta, parts[2]
    return {}, text


def parse_skill_md(text: str) -> tuple[dict, str]:
    """Split YAML frontmatter from the body; never raises on malformed input."""
    meta, body = _split_skill(text)
    return (meta or {}), body


def discover_skills(dirs: list[Path]) -> dict[str, SkillInfo]:
    found: dict[str, SkillInfo] = {}
    for d in dirs:
        for path in sorted(Path(d).expanduser().glob("*/SKILL.md")):
            try:
                text = path.read_text()
            except (OSError, UnicodeDecodeError):
                continue
            meta, body = _split_skill(text)
            if meta is None:
                continue  # malformed frontmatter: skip this skill file

            raw_name = meta.get("name")
            name = raw_name if isinstance(raw_name, str) and raw_name else path.parent.name
            description = meta.get("description")
            found.setdefault(
                name,
                SkillInfo(name, description if isinstance(description, str) else "", path, body),
            )
    return found


def skill_catalog(
    skills: dict[str, SkillInfo],
    max_entries: int = 40,
    max_chars: int = 3000,
) -> str:
    """A bounded list of available skills (name + one-line description).

    This is what the supervisor sees so it knows which skills exist before
    choosing to call ``load_skill`` or pass one to ``dispatch_agent``. Returns
    "" when there are no skills or nothing fits in the budget.
    """
    if not skills:
        return ""
    header = "Available skills (load one with load_skill or pass it to dispatch_agent):"
    lines = [header]
    used = len(header)
    for name in sorted(skills):
        if len(lines) - 1 >= max_entries:
            break
        description = " ".join(skills[name].description.split())[:120]
        line = f"- {name}: {description}" if description else f"- {name}"
        if used + len(line) + 1 > max_chars:
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines) if len(lines) > 1 else ""


def skill_blocks(
    skills: dict[str, SkillInfo],
    names: list[str],
    max_chars: int = 8000,
) -> list[str]:
    """Resolve skill names into ``# Skill: <name>`` blocks, in the requested order.

    Unknown names are skipped (the caller reports them separately).
    """
    blocks: list[str] = []
    for name in names:
        info = skills.get(name)
        if info is None:
            continue
        blocks.append(f"# Skill: {name}\n{info.body[:max_chars]}")
    return blocks
