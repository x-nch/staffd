"""Target registry: scope entries and fail-closed matching."""

from pathlib import Path

import pytest

from staffd.recon_targets import (
    RegistryError,
    TargetEntry,
    load_registry,
    match_target,
    normalize_target,
)


def _registry(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "targets.yaml"
    path.write_text(body)
    return path


def test_normalize_strips_scheme_path_port_case():
    assert normalize_target("https://X-NCH.com:443/recon?q=1") == "x-nch.com"
    assert normalize_target("192.168.50.2") == "192.168.50.2"


def test_exact_hostname_matches(tmp_path):
    entries = load_registry(_registry(tmp_path, "targets:\n- target: x-nch.com\n  basis: owned\n"))
    assert match_target(entries, "https://X-NCH.com/recon").basis == "owned"


def test_subdomain_needs_an_explicit_entry(tmp_path):
    entries = load_registry(_registry(tmp_path, "targets:\n- target: x-nch.com\n  basis: owned\n"))
    assert match_target(entries, "api.x-nch.com") is None


def test_explicit_subdomain_matches(tmp_path):
    entries = load_registry(
        _registry(tmp_path, "targets:\n- target: api.x-nch.com\n  basis: authorized\n")
    )
    assert match_target(entries, "api.x-nch.com").basis == "authorized"


def test_cidr_matches_addresses_only(tmp_path):
    entries = load_registry(_registry(tmp_path, "targets:\n- target: 192.168.50.0/24\n  basis: lab\n"))
    assert match_target(entries, "192.168.50.2").basis == "lab"
    assert match_target(entries, "192.168.1.9") is None
    assert match_target(entries, "not-an-ip") is None


def test_missing_registry_raises(tmp_path):
    with pytest.raises(RegistryError):
        load_registry(tmp_path / "nope.yaml")


def test_malformed_registry_raises(tmp_path):
    with pytest.raises(RegistryError):
        load_registry(_registry(tmp_path, "targets: not-a-list\n"))


def test_invalid_basis_raises(tmp_path):
    with pytest.raises(RegistryError):
        load_registry(_registry(tmp_path, "targets:\n- target: a.com\n  basis: whatever\n"))


def test_match_is_case_and_dot_insensitive(tmp_path):
    entries = [TargetEntry(target="X-NCH.com.", basis="owned")]
    assert match_target(entries, "x-nch.com") is not None
