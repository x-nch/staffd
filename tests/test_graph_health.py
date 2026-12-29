"""Circuit-breaker health snapshot and the ``GET /graph/health`` endpoint."""

from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from staffd.api import create_app
from staffd.metrics import MODEL_COST_USD
from staffd.models import _BREAKER
from staffd.routing import CircuitBreaker


def _config_dir(tmp_path: Path) -> Path:
    src = Path(__file__).parents[1] / "config"
    dst = tmp_path / "config"
    dst.mkdir()
    for name in ("models.yaml", "permissions.yaml"):
        (dst / name).write_text((src / name).read_text())
    staff = yaml.safe_load((src / "staff.yaml").read_text())
    staff["workspace"] = str(tmp_path / "workspace")
    staff.setdefault("service", {})["allow_unauthenticated"] = False
    (dst / "staff.yaml").write_text(yaml.safe_dump(staff))
    return dst


def _fresh_breaker():
    _BREAKER._failures.clear()
    _BREAKER._opened_at.clear()
    _BREAKER._calls.clear()
    _BREAKER._last_failures.clear()
    MODEL_COST_USD._values.clear()


def test_snapshot_closed_state():
    now = [0.0]
    b = CircuitBreaker(threshold=2, cooldown_s=60, clock=lambda: now[0])
    assert b.snapshot() == []

    b.record_failure("prov:http://x:m")
    snap = {s["key"]: s for s in b.snapshot()}
    e = snap["prov:http://x:m"]
    assert e["state"] == "closed"
    assert e["failures"] == 1
    assert e["calls"] == 1
    assert e["provider"] == "prov"
    assert e["model"] == "m"
    assert e["cooldown_remaining_s"] == 0.0
    assert e["last_failures"] == [{"model": None, "latency_ms": None, "reason": None, "at": None}]


def test_snapshot_open_state():
    now = [0.0]
    b = CircuitBreaker(threshold=2, cooldown_s=60, clock=lambda: now[0])
    b.record_failure("k")
    b.record_failure("k")
    snap = {s["key"]: s for s in b.snapshot()}
    e = snap["k"]
    assert e["state"] == "open"
    assert e["failures"] == 2
    assert e["calls"] == 2
    assert e["cooldown_remaining_s"] == 60.0

    now[0] = 30.0
    e = {s["key"]: s for s in b.snapshot()}["k"]
    assert e["state"] == "open"
    assert e["cooldown_remaining_s"] == 30.0


def test_snapshot_half_open_state():
    now = [0.0]
    b = CircuitBreaker(threshold=1, cooldown_s=60, clock=lambda: now[0])
    b.record_failure("k")
    assert not b.allow("k")
    now[0] = 61.0
    assert b.allow("k")
    snap = {s["key"]: s for s in b.snapshot()}
    assert snap["k"]["state"] == "half-open"
    assert snap["k"]["cooldown_remaining_s"] == 0.0


def test_snapshot_success_closes_and_keeps_calls_cumulative():
    now = [0.0]
    b = CircuitBreaker(threshold=1, cooldown_s=60, clock=lambda: now[0])
    b.record_failure("k")
    b.record_success("k")
    snap = {s["key"]: s for s in b.snapshot()}
    e = snap["k"]
    assert e["state"] == "closed"
    assert e["failures"] == 0
    assert e["calls"] == 2


def test_last_failures_bounded_to_three():
    b = CircuitBreaker(clock=lambda: 0.0)
    for i in range(5):
        b.record_failure("k", model="m", latency_ms=i, reason=f"r{i}", at=f"t{i}")
    last = b.snapshot()[0]["last_failures"]
    assert len(last) == 3
    assert last == [
        {"model": "m", "latency_ms": 2, "reason": "r2", "at": "t2"},
        {"model": "m", "latency_ms": 3, "reason": "r3", "at": "t3"},
        {"model": "m", "latency_ms": 4, "reason": "r4", "at": "t4"},
    ]


def test_record_failure_backward_compat():
    b = CircuitBreaker(threshold=1)
    b.record_failure("k")
    assert b.is_open("k")
    snap = b.snapshot()[0]
    assert snap["last_failures"] == [
        {"model": None, "latency_ms": None, "reason": None, "at": None}
    ]


def test_snapshot_is_thread_safe():
    import threading

    b = CircuitBreaker(threshold=1000, cooldown_s=60)

    def hammer():
        for _ in range(200):
            b.record_failure("k")
            b.record_success("k")

    threads = [threading.Thread(target=hammer) for _ in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    snap = b.snapshot()
    assert len(snap) == 1
    assert snap[0]["calls"] == 1600


def test_graph_health_requires_token(tmp_path):
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    assert client.get("/graph/health").status_code == 401


def test_graph_health_shape(tmp_path, monkeypatch):
    monkeypatch.setenv("STAFFD_API_TOKEN", "s3cret")
    _fresh_breaker()
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    r = client.get("/graph/health", headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"endpoints", "model_cost_usd"}
    assert body["endpoints"] == []
    assert body["model_cost_usd"] == {}


def test_graph_health_reflects_recorded_failures(tmp_path, monkeypatch):
    monkeypatch.setenv("STAFFD_API_TOKEN", "s3cret")
    _fresh_breaker()
    key = "llm-stack:http://127.0.0.1:8765:qwen"
    for _ in range(3):
        _BREAKER.record_failure(
            key,
            model="qwen",
            latency_ms=42,
            reason="boom",
            at=datetime.now(timezone.utc).isoformat(),
        )
    MODEL_COST_USD.inc(0.5, role="ops", model="qwen")
    MODEL_COST_USD.inc(0.25, role="ops", model="qwen")
    MODEL_COST_USD.inc(1.0, role="chat", model="ornith")

    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    r = client.get("/graph/health", headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 200
    body = r.json()
    endpoints = {e["key"]: e for e in body["endpoints"]}
    e = endpoints[key]
    assert e["state"] == "open"
    assert e["failures"] == 3
    assert e["calls"] == 3
    assert e["provider"] == "llm-stack"
    assert e["model"] == "qwen"
    assert 0.0 < e["cooldown_remaining_s"] <= 60.0
    assert len(e["last_failures"]) == 3
    assert e["last_failures"][0]["reason"] == "boom"
    assert body["model_cost_usd"] == {"qwen": 0.75, "ornith": 1.0}
