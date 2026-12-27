"""Deterministic, LLM-free scanner for secrets, PII and policy markers in text."""

from __future__ import annotations

import re
from pathlib import Path

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("openai-style key", re.compile(r"sk-[A-Za-z0-9_-]{16,}")),
    ("github token", re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}")),
    ("aws access key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("private key block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("bearer token", re.compile(r"Bearer\s+[A-Za-z0-9._-]{20,}")),
    ("slack token", re.compile(r"xox[baprs]-[A-Za-z0-9-]{10,}")),
]
PII_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("email address", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("phone number", re.compile(r"(?<!\d)\+?[0-9][0-9 ()-]{8,}[0-9](?!\d)")),
]
POLICY_MARKERS: tuple[str, ...] = ("linkedin_send_message", "connect_with_person")


def scan_text(text: str) -> list[str]:
    """Return deduplicated findings as 'secret: ...', 'pii: ...', 'policy: ...'."""
    findings: list[str] = []
    seen: set[str] = set()

    def _add(finding: str) -> None:
        if finding not in seen:
            seen.add(finding)
            findings.append(finding)

    for label, pattern in SECRET_PATTERNS:
        if pattern.search(text):
            _add(f"secret: {label}")
    for label, pattern in PII_PATTERNS:
        if pattern.search(text):
            _add(f"pii: {label}")
    for marker in POLICY_MARKERS:
        if marker in text:
            _add(f"policy: {marker}")
    return findings


def scan_draft(path: Path) -> dict:
    """Scan a draft file and return its path plus findings (never matched values)."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return {"path": str(path), "findings": [], "error": "file not found"}
    except OSError as exc:
        return {"path": str(path), "findings": [], "error": str(exc)}
    return {"path": str(path), "findings": scan_text(text)}
