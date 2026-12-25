"""Spend ledger: record_call, caps, summary, models integration, and the /spend endpoint."""

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

import staffd.models as models
from staffd.api import create_app
from staffd.config import BudgetConfig, ModelSpec, ModelsConfig, Provider
from staffd.models import invoke_with_resilience
from staffd.spend import (
    BudgetExceeded,
    check_budget,
    configure,
    estimate_tokens,
    record_call,
    reset,
    scoped,
    summary,
)


@pytest.fixture(autouse=True)
def _reset_spend():
    reset()
    yield
    reset()


def _config_dir(tmp_path: Path) -> Path:
    src = Path(__file__).parents[1] / "config"
    dst = tmp_path / "config"
    dst.mkdir()
    for name in ("models.yaml", "permissions.yaml"):
        (dst / name).write_text((src / name).read_text())
    staff = yaml.safe_load((src / "staff.yaml").read_text())
    staff["workspace"] = str(tmp_path / "workspace")
    (dst / "staff.yaml").write_text(yaml.safe_dump(staff))
    return dst


def test_record_call_and_summary(tmp_path):
    db = tmp_path / "spend.db"
    configure(db, BudgetConfig())
    cost = record_call(
        role="ops",
        provider="cloud",
        model="subq",
        input_tokens=1_000_000,
        output_tokens=100_000,
        price_in_per_m=0.05,
        price_out_per_m=0.25,
    )
    assert cost == pytest.approx(0.075)

    s = summary()
    assert s["budget"] == {"daily_usd": 0.0, "monthly_usd": 0.0, "job_usd": 0.0}
    assert s["today_usd"] == pytest.approx(0.075)
    assert s["month_usd"] == pytest.approx(0.075)
    assert s["by_role_today"]["ops"] == pytest.approx(0.075)
    entry = s["recent"][0]
    assert entry["scope"] == ""
    assert entry["role"] == "ops"
    assert entry["model"] == "subq"
    assert entry["input_tokens"] == 1_000_000
    assert entry["output_tokens"] == 100_000
    assert entry["cost_usd"] == pytest.approx(0.075)

    assert estimate_tokens(10) == 3
    cost2 = record_call(
        role="ops",
        provider="cloud",
        model="subq",
        input_chars=10,
        output_chars=0,
        price_in_per_m=0.05,
        price_out_per_m=0.0,
    )
    assert cost2 == pytest.approx(3 / 1_000_000 * 0.05)
    assert summary()["recent"][0]["input_tokens"] == 3


def test_daily_cap_blocks(tmp_path):
    db = tmp_path / "spend.db"
    configure(db, BudgetConfig(daily_usd=0.05))
    record_call(
        role="ops",
        provider="cloud",
        model="m",
        input_tokens=1_000_000,
        output_tokens=100_000,
        price_in_per_m=0.05,
        price_out_per_m=0.25,
    )
    with pytest.raises(BudgetExceeded) as exc:
        check_budget("ops")
    assert "daily" in str(exc.value)


def test_monthly_cap_blocks(tmp_path):
    db = tmp_path / "spend.db"
    configure(db, BudgetConfig(daily_usd=0.0, monthly_usd=0.05))
    record_call(
        role="ops",
        provider="cloud",
        model="m",
        input_tokens=1_000_000,
        output_tokens=100_000,
        price_in_per_m=0.05,
        price_out_per_m=0.25,
    )
    with pytest.raises(BudgetExceeded) as exc:
        check_budget()
    assert "monthly" in str(exc.value)


def test_job_cap_blocks(tmp_path):
    db = tmp_path / "spend.db"
    configure(db, BudgetConfig(job_usd=0.05))
    with scoped("job-1"):
        record_call(
            role="ops",
            provider="cloud",
            model="m",
            input_tokens=1_000_000,
            output_tokens=100_000,
            price_in_per_m=0.05,
            price_out_per_m=0.25,
        )
        with pytest.raises(BudgetExceeded) as exc:
            check_budget()
        assert "job" in str(exc.value)
    with scoped("job-2"):
        check_budget()


def test_zero_caps_disable_checks(tmp_path):
    db = tmp_path / "spend.db"
    configure(db, BudgetConfig())
    record_call(
        role="ops",
        provider="cloud",
        model="m",
        input_tokens=1_000_000_000,
        output_tokens=100_000_000,
        price_in_per_m=1.0,
        price_out_per_m=1.0,
    )
    check_budget()
    check_budget("ops")


def test_invoke_with_resilience_records_and_enforces(monkeypatch, tmp_path):
    db = tmp_path / "spend.db"
    configure(db, BudgetConfig())
    monkeypatch.setattr(models, "_BREAKER", models.CircuitBreaker())

    class _FakeModel:
        def __init__(self) -> None:
            self.calls = 0

        def invoke(self, messages):
            self.calls += 1
            return AIMessage(
                content="hi",
                usage_metadata={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
            )

    fake = _FakeModel()
    monkeypatch.setattr("staffd.models.build_model_for_spec", lambda spec, env: fake)

    cfg = ModelsConfig(
        default_role="role",
        roles={
            "role": ModelSpec(
                provider=Provider.cloud,
                model="m",
                base_url="http://x",
                price_in_per_m=1.0,
                price_out_per_m=2.0,
            )
        },
    )
    reply = invoke_with_resilience("role", cfg, [HumanMessage("x" * 40)], env={})
    assert reply.content == "hi"
    assert fake.calls == 1
    s = summary()
    assert s["today_usd"] == pytest.approx(100 / 1_000_000 * 1.0 + 10 / 1_000_000 * 2.0)
    assert s["recent"][0]["role"] == "role"

    configure(db, BudgetConfig(daily_usd=0.000001))
    with pytest.raises(BudgetExceeded):
        invoke_with_resilience("role", cfg, [HumanMessage("x" * 40)], env={})
    assert fake.calls == 1


def test_spend_endpoint(monkeypatch, tmp_path):
    monkeypatch.setenv("STAFFD_API_TOKEN", "t")
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    record_call(
        role="ops",
        provider="cloud",
        model="m",
        input_tokens=100,
        output_tokens=10,
        price_in_per_m=1.0,
        price_out_per_m=2.0,
    )
    r = client.get("/spend", headers={"Authorization": "Bearer t"})
    assert r.status_code == 200
    body = r.json()
    assert body["today_usd"] > 0
    assert body["budget"] == {"daily_usd": 1.0, "monthly_usd": 4.0, "job_usd": 0.25}
    r2 = client.get("/spend")
    assert r2.status_code == 401


def test_sync_run_uses_thread_scope(monkeypatch, tmp_path):
    class _ScopeProbe:
        def invoke(self, state, config=None):
            record_call(
                role="probe",
                provider="local",
                model="probe",
                input_tokens=1,
                output_tokens=1,
                price_in_per_m=0.0,
                price_out_per_m=0.0,
            )
            return {"result": "ok"}

    monkeypatch.setattr(
        "staffd.api.build_graph", lambda cfg, checkpointer: _ScopeProbe()
    )
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    r = client.post("/run", json={"thread_id": "ts-1", "message": "hi", "mode": "sync"})
    assert r.status_code == 200
    assert r.json() == {"thread_id": "ts-1", "result": "ok"}
    assert summary()["recent"][0]["scope"] == "ts-1"
