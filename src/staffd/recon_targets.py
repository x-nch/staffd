"""PentAGI target registry: which targets are in scope, and on what basis."""

from dataclasses import dataclass
from pathlib import Path

import ipaddress
import yaml

BASES = frozenset({"owned", "authorized", "lab", "other"})


class RegistryError(ValueError):
    """The target registry is missing or malformed - callers must fail closed."""


@dataclass(frozen=True)
class TargetEntry:
    target: str
    basis: str
    note: str = ""


def normalize_target(value: str) -> str:
    """Lowercase a host/URL and strip scheme, path, port and trailing dot."""
    text = value.strip().lower()
    for scheme in ("https://", "http://"):
        if text.startswith(scheme):
            text = text[len(scheme):]
    text = text.split("/", 1)[0]
    host, sep, port = text.rpartition(":")
    if sep and port.isdigit():
        text = host
    return text.rstrip(".")


def load_registry(path: Path) -> list[TargetEntry]:
    p = Path(path).expanduser()
    if not p.exists():
        raise RegistryError(f"target registry not found: {p}")
    try:
        raw = yaml.safe_load(p.read_text()) or {}
    except yaml.YAMLError as exc:
        raise RegistryError(f"target registry is not valid YAML: {exc}") from exc
    items = raw.get("targets") if isinstance(raw, dict) else None
    if not isinstance(items, list):
        raise RegistryError("target registry must contain a 'targets' list")
    entries: list[TargetEntry] = []
    for item in items:
        if not isinstance(item, dict) or not item.get("target"):
            raise RegistryError(f"invalid registry entry: {item!r}")
        basis = str(item.get("basis") or "")
        if basis not in BASES:
            raise RegistryError(f"invalid basis {basis!r}; use one of {sorted(BASES)}")
        entries.append(
            TargetEntry(
                target=str(item["target"]),
                basis=basis,
                note=str(item.get("note") or ""),
            )
        )
    return entries


def match_target(entries: list[TargetEntry], target: str) -> TargetEntry | None:
    """Return the registry entry covering `target`, or None. Exact hosts only."""
    candidate = normalize_target(target)
    if not candidate:
        return None
    for entry in entries:
        scope = entry.target.strip()
        if "/" in scope:
            try:
                network = ipaddress.ip_network(scope, strict=False)
                address = ipaddress.ip_address(candidate)
            except ValueError:
                continue
            if address in network:
                return entry
        elif normalize_target(scope) == candidate:
            return entry
    return None
