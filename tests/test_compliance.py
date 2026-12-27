"""Deterministic compliance scan helper: secrets, PII, policy markers, dedupe, files."""

from pathlib import Path

import pytest

from staffd.compliance import (
    PII_PATTERNS,
    POLICY_MARKERS,
    SECRET_PATTERNS,
    scan_draft,
    scan_text,
)

FAKE_SECRETS = [
    ("openai-style key", "sk-" + "A" * 20),
    ("github token", "ghp_" + "b" * 30),
    ("aws access key", "AKIA" + "Z" * 16),
    ("private key block", "-----BEGIN RSA PRIVATE KEY-----"),
    ("bearer token", "Bearer " + "c" * 25),
    ("slack token", "xoxb-1234567890-abc"),
]


@pytest.mark.parametrize(("label", "text"), FAKE_SECRETS)
def test_scan_text_detects_each_secret_pattern(label, text):
    assert f"secret: {label}" in scan_text(text)


def test_scan_text_plain_text_has_no_findings():
    assert scan_text("Quarterly briefing: priorities, owners and next steps.") == []


def test_pattern_tables_cover_expected_labels():
    assert [label for label, _ in SECRET_PATTERNS] == [
        "openai-style key",
        "github token",
        "aws access key",
        "private key block",
        "bearer token",
        "slack token",
    ]
    assert [label for label, _ in PII_PATTERNS] == ["email address", "phone number"]
    assert POLICY_MARKERS == ("linkedin_send_message", "connect_with_person")


def test_scan_text_detects_email_and_phone():
    assert scan_text("Reply to user@example.com") == ["pii: email address"]
    assert scan_text("Call +91 98765 43210") == ["pii: phone number"]


def test_scan_text_detects_policy_markers():
    assert scan_text("call linkedin_send_message after review") == [
        "policy: linkedin_send_message"
    ]
    assert scan_text("call connect_with_person") == ["policy: connect_with_person"]


def test_scan_text_dedupes_and_orders_secrets_pii_policy():
    text = (
        "linkedin_send_message user@example.com user@example.com "
        + "sk-" + "A" * 20 + " " + "sk-" + "A" * 20
    )
    assert scan_text(text) == [
        "secret: openai-style key",
        "pii: email address",
        "policy: linkedin_send_message",
    ]


def test_scan_draft_reads_file_and_returns_findings(tmp_path: Path):
    path = tmp_path / "draft.md"
    path.write_text("Contact user@example.com about the launch.\n")

    out = scan_draft(path)

    assert out == {"path": str(path), "findings": ["pii: email address"]}


def test_scan_draft_missing_file_returns_error(tmp_path: Path):
    path = tmp_path / "missing.md"

    out = scan_draft(path)

    assert out == {"path": str(path), "findings": [], "error": "file not found"}
