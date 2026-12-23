"""PentAGI toolset: API calls, approval gating, registry scope, evidence writes."""

import json
import subprocess

import httpx
import pytest

from staffd.approval_protocol import ApprovalRequired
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
    if request.url.path == "/api/v1/flows/":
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


def _write_registry(tmp_path, body="targets:\n- target: x-nch.com\n  basis: owned\n"):
    path = tmp_path / "targets.yaml"
    path.write_text(body)
    return path


def test_start_flow_requires_approval_with_scoped_args(tmp_path):
    _write_registry(tmp_path)
    with pytest.raises(ApprovalRequired) as exc:
        pentagi.pentagi_start_flow.invoke({"target": "x-nch.com", "objective": "passive recon"})
    assert exc.value.tool == "pentagi_start_flow"
    assert exc.value.arguments == {
        "target": "x-nch.com",
        "objective": "passive recon",
        "provider": "openai",
        "basis": "owned",
    }


def test_start_flow_refuses_unregistered_target(tmp_path):
    _write_registry(tmp_path)
    out = pentagi.pentagi_start_flow.invoke({"target": "evil.example", "objective": "x"})
    assert "is not registered" in out
    assert "evil.example" in out


def test_start_flow_refuses_missing_registry(tmp_path):
    out = pentagi.pentagi_start_flow.invoke({"target": "x-nch.com", "objective": "x"})
    assert "registry unusable" in out


def test_create_flow_posts_scoped_input(mock_pentagi):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/api/v1/flows/"
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"id": 42, "status": "created", "title": "recon"})

    mock_pentagi(handler)
    out = pentagi.create_flow(
        {"target": "x-nch.com", "objective": "passive recon", "provider": "openai", "basis": "owned"}
    )
    assert "42" in out
    assert "Target: x-nch.com" in seen["input"]
    assert "Scope: owned" in seen["input"]
    assert "Objective: passive recon" in seen["input"]
    assert seen["provider"] == "openai"


def test_stop_flow_requires_approval_then_puts_stop(mock_pentagi):
    with pytest.raises(ApprovalRequired) as exc:
        pentagi.pentagi_stop_flow.invoke({"flow_id": 42})
    assert exc.value.arguments == {"flow_id": 42}

    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "PUT"
        assert request.url.path == "/api/v1/flows/42"
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"id": 42, "status": "failed"})

    mock_pentagi(handler)
    out = pentagi.stop_flow({"flow_id": 42})
    assert seen == {"action": "stop"}
    assert "42" in out


def test_approved_executors_cover_the_approval_tools():
    assert set(pentagi.APPROVED_EXECUTORS) == {"pentagi_start_flow", "pentagi_stop_flow"}


def _report_handler(request: httpx.Request) -> httpx.Response:
    assert request.method == "PUT"
    assert request.url.path == "/api/v1/flows/7"
    assert json.loads(request.content) == {"action": "report"}
    return httpx.Response(200, json={"report": "# Findings\n\nopen port 443", "tasks": []})


def test_pull_report_writes_evidence_to_node_b(mock_pentagi, monkeypatch):
    calls = []

    def fake_run(argv, input=None, capture_output=None, text=None, timeout=None, check=False):
        calls.append((argv, input))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr("staffd.tools.pentagi.subprocess.run", fake_run)
    mock_pentagi(_report_handler)

    out = pentagi.pentagi_pull_report.invoke({"flow_id": 7, "slug": "X-NCH.com"})

    assert "saved evidence to node-b ~/recon/results/x-nch.com" in out
    first_argv, first_input = calls[0]
    assert first_argv[:5] == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]
    assert first_argv[5] == "node-b"
    assert first_argv[6] == "mkdir -p ~/recon/results/x-nch.com/raw && cat > ~/recon/results/x-nch.com/findings.md"
    assert "open port 443" in first_input
    assert calls[1][0][6] == "cat > ~/recon/results/x-nch.com/raw/flow-7.json"


def test_pull_report_refuses_unsafe_slug(mock_pentagi, monkeypatch):
    monkeypatch.setattr(
        "staffd.tools.pentagi.subprocess.run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 0, "", ""),
    )
    mock_pentagi(_report_handler)
    out = pentagi.pentagi_pull_report.invoke({"flow_id": 7, "slug": "../escape"})
    assert out.startswith("refused: unsafe evidence slug")


def test_pull_report_surfaces_write_failure(mock_pentagi, monkeypatch):
    def fake_run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 255, "", "ssh: connect failed")

    monkeypatch.setattr("staffd.tools.pentagi.subprocess.run", fake_run)
    mock_pentagi(_report_handler)
    out = pentagi.pentagi_pull_report.invoke({"flow_id": 7, "slug": "x-nch.com"})
    assert "evidence write failed" in out
    assert "ssh: connect failed" in out
