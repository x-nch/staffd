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
