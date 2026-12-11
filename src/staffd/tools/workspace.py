from pathlib import Path

from langchain_core.tools import tool

from ..config import PermissionsConfig
from ..permissions import PermissionDenied

_permissions: PermissionsConfig | None = None


def configure_permissions(perms: PermissionsConfig) -> None:
    global _permissions
    _permissions = perms


def _sanitize_slug(slug: str) -> str:
    if not isinstance(slug, str):
        raise PermissionDenied("draft slug must be a string")
    cleaned = slug.strip()
    if (
        not cleaned
        or cleaned.startswith(".")
        or "/" in cleaned
        or "\\" in cleaned
        or ".." in cleaned
        or "\x00" in cleaned
    ):
        raise PermissionDenied(f"unsafe draft slug: {slug!r}")
    return cleaned


def _target(root: Path, filename: str) -> Path:
    base = root.expanduser().resolve()
    path = (base / filename).resolve()
    if not path.is_relative_to(base):
        raise PermissionDenied(f"draft path escapes write root: {base}")
    return path


@tool
def write_draft(slug: str, content: str, role: str) -> str:
    """Write a draft markdown file under the role's first allowed write root."""
    if _permissions is None:
        raise RuntimeError("permissions not configured")
    policy = _permissions.roles.get(role)
    if policy is None:
        raise PermissionDenied(f"unknown role: {role!r}")
    if not policy.write_roots:
        raise PermissionDenied(f"role {role!r} may not write drafts")
    path = _target(policy.write_roots[0], f"{_sanitize_slug(slug)}.md")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return f"wrote {path}"
