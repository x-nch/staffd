from pathlib import Path

from langchain_core.tools import tool

from ..config import PermissionsConfig
from ..permissions import PermissionDenied
from ..trust import ensure_local_action

_permissions: PermissionsConfig | None = None


def configure_permissions(perms: PermissionsConfig) -> None:
    global _permissions
    _permissions = perms


def sanitize_slug(slug: str) -> str:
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


def _select_root(roots: list[Path], kind: str) -> Path:
    name = kind.strip()
    for root in roots:
        if root.expanduser().name == name:
            return root
    raise PermissionDenied(f"no write root named {kind!r} for this role")


@tool
def write_draft(
    slug: str, content: str, role: str, kind: str = "drafts", overwrite: bool = False
) -> str:
    """Write a draft markdown file under the role's write root named `kind`."""
    ensure_local_action("write")
    if _permissions is None:
        raise RuntimeError("permissions not configured")
    policy = _permissions.roles.get(role)
    if policy is None:
        raise PermissionDenied(f"unknown role: {role!r}")
    if not policy.write_roots:
        raise PermissionDenied(f"role {role!r} may not write drafts")
    root = _select_root(policy.write_roots, kind)
    path = _target(root, f"{sanitize_slug(slug)}.md")
    if path.exists():
        existing = path.read_text(errors="replace")
        if "Status: pending approval" in existing:
            raise PermissionDenied(
                f"draft {path} is pending approval and cannot be overwritten"
            )
        if not overwrite:
            return (
                f"refused: {path} already exists; pass overwrite=true to replace it "
                "or choose a new slug"
            )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return f"wrote {path}"
