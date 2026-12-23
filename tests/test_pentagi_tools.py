"""PentAGI toolset: API calls, approval gating, registry scope, evidence writes."""

import json

import httpx
import pytest

from staffd.config import PentagiConfig
from staffd.tools import pentagi


@pytest.fixture(autouse=True)
def _pentagi_env(monkeypatch, tmp_path):
    monkeypatch.setenv("PENTAGI_API_TOKEN", "test-token")
    pentagi.configure_pentagi(
        PentagiConfig(
            base_url="https://127.0.0.1:8443",
            ca_bundle=None,
            targets_file=tmp_path / "targets.yaml",
            evidence_root="~/recon/results",
        )
    )
    yield


@pytest.fixture
def mock_pentagi(monkeypatch):
    def install(handler):
        real_client = httpx.Client

        def factory(*args, **kwargs):
            kwargs["transport"] = httpx.MockTransport(handler)
            return real_client(*args, **kwargs)

        monkeypatch.setattr("staffd.tools.pentagi.httpx.Client", factory)

    return install


def _flows_handler(request: httpx.Request) -> httpx.Response:
    assert request.headers["authorization"] == "Bearer test-token"
    if request.url.path == "/api/v1/flows":
        return httpx.Response(
            200,
            json=[
                {"id": 7, "status": "running", "title": "recon x-nch.com"},
                {"id": 3, "status": "finished", "title": "old"},
            ],
        )
    if request.url.path == "/api/v1/flows/7":
        return httpx.Response(200, json={"id": 7, "status": "running", "title": "recon x-nch.com"})
    return httpx.Response(404, json={"error": "not found"})


def test_list_flows(mock_pentagi):
    mock_pentagi(_flows_handler)
    out = pentagi.pentagi_list_flows.invoke({"limit": 10})
    assert "#7 running recon x-nch.com" in out
    assert "#3 finished old" in out


def test_get_flow(mock_pentagi):
    mock_pentagi(_flows_handler)
    out = pentagi.pentagi_get_flow.invoke({"flow_id": 7})
    assert "#7" in out and "running" in out


def test_auth_failure_is_explained(mock_pentagi):
    mock_pentagi(lambda request: httpx.Response(401))
    out = pentagi.pentagi_list_flows.invoke({})
    assert "auth failed" in out and "Settings -> API" in out


def test_unreachable_is_reported_not_raised(monkeypatch):
    def boom(*args, **kwargs):
        raise httpx.ConnectError("down")

    monkeypatch.setattr("staffd.tools.pentagi.httpx.Client", boom)
    out = pentagi.pentagi_list_flows.invoke({})
    assert out.startswith("pentagi unavailable")
