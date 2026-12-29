"""Job dispatch trace: GET /jobs/{id}/trace and the turns_for query."""

from pathlib import Path

import yaml
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from staffd.api import create_app
from staffd.jobs import JobStatus
from staffd.traces import TraceStore


def _config_dir(tmp_path: Path) -> Path:
    src = Path(__file__).parents[1] / "config"
    dst = tmp_path / "config"
    dst.mkdir(exist_ok=True)
    for name in ("models.yaml", "permissions.yaml"):
        (dst / name).write_text((src / name).read_text())
    staff = yaml.safe_load((src / "staff.yaml").read_text())
    staff["workspace"] = str(tmp_path / "workspace")
    (dst / "staff.yaml").write_text(yaml.safe_dump(staff))
    return dst


def test_turns_for_returns_ordered_turns(tmp_path: Path):
    store = TraceStore(tmp_path / "traces.db")
    store.record_turn(
        "job-1", role="supervisor", model="m1", provider="llm-stack",
        messages=[], completion="ops", latency_ms=100,
    )
    store.record_turn(
        "job-1", role="ops", model="m2", provider="llm-stack",
        messages=[], completion="all services up", latency_ms=50,
    )
    store.record_turn(
        "job-2", role="supervisor", model="m1", provider="llm-stack",
        messages=[], completion="FINISH",
    )
    rows = store.turns_for("job-1")
    assert [row["role"] for row in rows] == ["supervisor", "ops"]
    assert rows[1]["completion"] == "all services up"
    assert store.turns_for("job-9") == []


def test_job_trace_endpoint_joins_turns_and_events(tmp_path: Path):
    from staffd import traces

    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)

    r = client.post(
        "/run", json={"thread_id": "trace-1", "message": "check services", "mode": "background"}
    )
    assert r.status_code == 202
    job_id = r.json()["job_id"]

    # Seed the turns the graph would have recorded (deterministic, no model).
    store = traces.store()
    assert store is not None
    store.record_turn(
        job_id, role="supervisor", model="qwen3-14b", provider="llm-stack",
        messages=[], completion="ops",
    )
    store.record_turn(
        job_id, role="ops", model="ornith", provider="llm-stack",
        messages=[], completion="all services up",
    )
    # Drive the job to done so a status event exists.
    client.app.state.store.set_status(job_id, JobStatus.running)
    client.app.state.store.set_status(job_id, JobStatus.done, result_path="/tmp/result.md")

    r = client.get(f"/jobs/{job_id}/trace")
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"job", "turns", "events"}
    assert body["job"]["id"] == job_id
    assert body["job"]["status"] == "done"
    assert [turn["role"] for turn in body["turns"]] == ["supervisor", "ops"]
    assert body["turns"][1]["completion"] == "all services up"
    assert body["events"][-1]["payload"]["status"] == "done"


def test_job_trace_unknown_job_returns_404(tmp_path: Path):
    app = create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())
    client = TestClient(app)
    r = client.get("/jobs/nope/trace")
    assert r.status_code == 404
