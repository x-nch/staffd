"""SendMessage: job creation, context handling, skill selection, dedupe and waiting."""

import re
import sqlite3
import threading
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from staffd.a2a import errors
from staffd.a2a.errors import A2aError
from staffd.a2a.rpc import client_identity, send_message
from staffd.api import create_app
from staffd.config import (
    A2aConfig,
    A2aPolicy,
    AppConfig,
    ModelsConfig,
    PermissionsConfig,
    ServiceConfig,
)
from staffd.jobs import A2aJobOutcome, JobStatus, JobStore


def _cfg(**card) -> AppConfig:
    return AppConfig(
        staff={},
        models=ModelsConfig(default_role="default", roles={}),
        permissions=PermissionsConfig(roles={}),
        service=ServiceConfig(),
        a2a=A2aPolicy(card=A2aConfig(**card)),
    )


class _Pool:
    """Worker-pool stand-in: records submissions and optionally acts on them."""

    def __init__(self, on_submit=None) -> None:
        self.submitted = []
        self._on_submit = on_submit

    def submit(self, job) -> None:
        self.submitted.append(job)
        if self._on_submit is not None:
            self._on_submit(job)


def _message(**overrides) -> dict:
    message = {"messageId": "m-1", "role": "user", "parts": [{"text": "hello"}]}
    message.update(overrides)
    return message


def _params(**overrides) -> dict:
    params = {"message": _message(), "configuration": {"returnImmediately": True}}
    params.update(overrides)
    return params


def _send(store, pool, cfg=None, params=None, client="a2a") -> dict:
    return send_message(
        _params() if params is None else params,
        store=store,
        pool=pool,
        cfg=_cfg() if cfg is None else cfg,
        client=client,
    )


def _finished(store: JobStore, thread_id: str = "ctx-1"):
    job = store.create(thread_id, "researcher", "first")
    store.set_status(job.id, JobStatus.running)
    store.set_status(job.id, JobStatus.done)
    return job


# --- happy path -------------------------------------------------------------


def test_send_creates_and_submits_one_a2a_job(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()

    result = _send(store, pool)

    assert len(pool.submitted) == 1
    job = pool.submitted[0]
    assert job.thread_id.startswith("a2a-")
    assert job.agent == "researcher"
    assert job.prompt == "hello"
    assert job.origin == "a2a:a2a"
    assert store.get(job.id) is not None
    assert result["task"]["id"] == job.id
    assert result["task"]["contextId"] == job.thread_id
    assert result["task"]["status"]["state"] == "TASK_STATE_SUBMITTED"


def test_text_parts_are_joined_with_newlines(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()

    _send(
        store,
        pool,
        params=_params(message=_message(parts=[{"text": "one"}, {"text": "two"}])),
    )

    assert pool.submitted[0].prompt == "one\ntwo"


def test_origin_is_derived_from_the_client(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()

    _send(store, pool, client="alpha")

    assert pool.submitted[0].origin == "a2a:alpha"


def test_submit_failure_frees_the_context(tmp_path):
    store = JobStore(tmp_path / "jobs.db")

    class _BrokenPool:
        def submit(self, job):
            raise RuntimeError("queue closed")

    with pytest.raises(RuntimeError, match="queue closed"):
        _send(store, _BrokenPool())

    failed = store.list()[0]
    assert failed.status is JobStatus.failed
    assert "queue closed" in failed.error

    pool = _Pool()
    _send(store, pool, params=_params(message=_message(messageId="m-2"),
                                     contextId=failed.thread_id))
    assert pool.submitted[0].thread_id == failed.thread_id


# --- message validation -----------------------------------------------------


@pytest.mark.parametrize(
    "part",
    [
        {"file": {"uri": "file:///etc/passwd"}},
        {"data": {"a": 1}},
        {"kind": "file", "file": {"name": "x"}},
        {},
    ],
)
def test_non_text_part_is_content_type_not_supported(part, tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()

    with pytest.raises(A2aError) as exc:
        _send(store, pool, params=_params(message=_message(parts=[part])))

    assert exc.value.code == errors.CONTENT_TYPE_NOT_SUPPORTED
    assert pool.submitted == []


def test_text_over_the_cap_is_rejected(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()

    with pytest.raises(A2aError) as exc:
        _send(
            store,
            pool,
            cfg=_cfg(max_text_chars=4),
            params=_params(message=_message(parts=[{"text": "12345"}])),
        )

    assert exc.value.code == errors.INVALID_PARAMS
    assert pool.submitted == []


def test_text_at_the_cap_is_accepted(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()

    _send(
        store,
        pool,
        cfg=_cfg(max_text_chars=5),
        params=_params(message=_message(parts=[{"text": "12345"}])),
    )

    assert pool.submitted[0].prompt == "12345"


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"message": None},
        {"message": "hi"},
        {"message": {"role": "user", "parts": [{"text": "hi"}]}},
        {"message": {"messageId": "", "role": "user", "parts": [{"text": "hi"}]}},
        {"message": {"messageId": "m", "role": "agent", "parts": [{"text": "hi"}]}},
        {"message": {"messageId": "m", "role": "user", "parts": []}},
        {"message": {"messageId": "m", "role": "user"}},
        {"message": {"messageId": "m", "role": "user", "parts": [{"text": 5}]}},
        {"message": {"messageId": "m", "role": "user", "parts": [{"text": "  "}]}},
    ],
)
def test_malformed_message_is_invalid_params(params, tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()

    with pytest.raises(A2aError) as exc:
        _send(store, pool, params=params)

    assert exc.value.code == errors.INVALID_PARAMS


# --- skill selection --------------------------------------------------------


def test_message_metadata_skill_selects_the_agent(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()

    _send(store, pool, params=_params(message=_message(metadata={"skill": "reviewer"})))

    assert pool.submitted[0].agent == "reviewer"


def test_default_skill_is_used_without_metadata(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()
    cfg = _cfg(default_skill="reviewer", exposed_skills=["researcher", "reviewer"])

    _send(store, pool, cfg=cfg)

    assert pool.submitted[0].agent == "reviewer"


@pytest.mark.parametrize("skill", ["ops", "supervisor", ""])
def test_unexposed_skill_is_rejected(skill, tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()

    with pytest.raises(A2aError) as exc:
        _send(store, pool, params=_params(message=_message(metadata={"skill": skill})))

    assert exc.value.code == errors.INVALID_PARAMS
    assert pool.submitted == []


# --- context handling -------------------------------------------------------


def test_new_context_is_generated(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()

    _send(store, pool)

    assert re.fullmatch(r"a2a-[0-9a-f-]{36}", pool.submitted[0].thread_id)


def test_existing_context_is_reused(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()
    _finished(store, "ctx-1")

    _send(store, pool, params=_params(contextId="ctx-1"))

    assert pool.submitted[0].thread_id == "ctx-1"


def test_message_level_context_id_is_honored(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()
    _finished(store, "ctx-msg")

    _send(store, pool, params=_params(message=_message(contextId="ctx-msg")))

    assert pool.submitted[0].thread_id == "ctx-msg"


def test_unknown_context_is_rejected(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()

    with pytest.raises(A2aError) as exc:
        _send(store, pool, params=_params(contextId="does-not-exist"))

    assert exc.value.code == errors.INVALID_PARAMS
    assert pool.submitted == []


@pytest.mark.parametrize(
    "status", [JobStatus.queued, JobStatus.running, JobStatus.awaiting_approval]
)
def test_busy_context_is_rejected(status, tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()
    job = store.create("ctx-busy", "researcher", "work")
    if status is not JobStatus.queued:
        store.set_status(job.id, JobStatus.running)
    if status is JobStatus.awaiting_approval:
        store.set_status(job.id, JobStatus.awaiting_approval)

    with pytest.raises(A2aError) as exc:
        _send(store, pool, params=_params(contextId="ctx-busy"))

    assert exc.value.code == errors.INVALID_PARAMS
    assert "busy" in exc.value.message
    assert pool.submitted == []


def test_concurrent_creates_on_one_context_make_exactly_one_job(tmp_path):
    store = JobStore(tmp_path / "jobs.db")
    barrier = threading.Barrier(2)
    outcomes, failures = [], []

    def send(message_id: str) -> None:
        barrier.wait()
        try:
            outcome, _job = store.create_a2a_job(
                client="a2a",
                message_id=message_id,
                thread_id="ctx-race",
                agent="researcher",
                prompt="work",
                origin="a2a:a2a",
            )
        except Exception as exc:  # noqa: BLE001 - surfaced through the assert below
            failures.append(exc)
            return
        outcomes.append(outcome)

    threads = [threading.Thread(target=send, args=(f"m-{i}",)) for i in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert failures == []
    assert sorted(outcomes) == [A2aJobOutcome.busy, A2aJobOutcome.created]
    assert len(store.list()) == 1


def test_dangling_dedupe_row_is_replaced(tmp_path):
    db = tmp_path / "jobs.db"
    store = JobStore(db)
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO a2a_messages (client, message_id, job_id) "
            "VALUES ('a2a', 'm-1', 'gone')"
        )
    pool = _Pool()

    _send(store, pool)

    assert len(pool.submitted) == 1
    assert store.a2a_message_job("a2a", "m-1") == pool.submitted[0].id


# --- dedupe -----------------------------------------------------------------

def test_dedupe_returns_the_same_task_and_does_not_resubmit(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()

    first = _send(store, pool)
    second = _send(store, pool)

    assert second == first
    assert len(pool.submitted) == 1
    assert len(store.list()) == 1


def test_dedupe_wins_over_the_busy_context_rule(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()
    first = _send(store, pool)  # the job stays queued: the context is busy

    second = _send(store, pool)

    assert second == first
    assert len(pool.submitted) == 1


def test_dedupe_returns_the_current_task_state(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()
    _send(store, pool)
    store.set_status(pool.submitted[0].id, JobStatus.running)

    again = _send(store, pool)

    assert again["task"]["status"]["state"] == "TASK_STATE_WORKING"


def test_dedupe_is_scoped_per_client(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()

    first = _send(store, pool, client="alpha")
    second = _send(store, pool, client="beta")

    assert first["task"]["id"] != second["task"]["id"]
    assert len(pool.submitted) == 2


def test_dedupe_survives_a_new_store_instance(tmp_path):
    db = tmp_path / "jobs.db"
    first = _send(JobStore(db), _Pool())

    second = _send(JobStore(db), _Pool())

    assert second == first


# --- returnImmediately vs wait ---------------------------------------------


def test_return_immediately_returns_the_submitted_snapshot(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()

    result = _send(store, pool)  # _params sets returnImmediately True

    assert result["task"]["status"]["state"] == "TASK_STATE_SUBMITTED"


def test_return_immediately_must_be_an_actual_true(tmp_path, monkeypatch):
    waits = []

    def record(store, job):
        waits.append(job.id)
        return job

    monkeypatch.setattr("staffd.a2a.rpc._wait_for_release", record)
    store = JobStore(tmp_path / "jobs.db")

    for i, value in enumerate(["yes", 1, "true", False]):
        _send(
            store,
            _Pool(),
            params=_params(message=_message(messageId=f"m-{i}"),
                           configuration={"returnImmediately": value}),
        )
    assert len(waits) == 4

    _send(
        store,
        _Pool(),
        params=_params(message=_message(messageId="m-true"),
                       configuration={"returnImmediately": True}),
    )
    assert len(waits) == 4


def test_absent_configuration_waits_for_completion(tmp_path):
    store = JobStore(tmp_path / "jobs.db")

    def finish(job):
        store.set_status(job.id, JobStatus.running)
        store.set_status(job.id, JobStatus.done)

    result = _send(store, _Pool(on_submit=finish), params=_params(configuration={}))

    assert result["task"]["status"]["state"] == "TASK_STATE_COMPLETED"


def test_wait_returns_auth_required_for_a_parked_approval(tmp_path, monkeypatch):
    monkeypatch.setattr("staffd.a2a.rpc._WAIT_POLL_SECONDS", 0.001)
    store = JobStore(tmp_path / "jobs.db")

    def park(job):
        store.set_status(job.id, JobStatus.running)
        store.set_status(job.id, JobStatus.awaiting_approval, draft_slug="reply-1")

    result = _send(store, _Pool(on_submit=park), params=_params(configuration={}))

    assert result["task"]["status"]["state"] == "TASK_STATE_AUTH_REQUIRED"
    assert "reply-1" in result["task"]["status"]["message"]["parts"][0]["text"]


def test_wait_gives_up_after_the_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr("staffd.a2a.rpc._WAIT_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr("staffd.a2a.rpc._WAIT_POLL_SECONDS", 0.01)
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()

    result = _send(store, pool, params=_params(configuration={}))

    assert result["task"]["status"]["state"] == "TASK_STATE_SUBMITTED"


# --- client identity --------------------------------------------------------


def test_client_identity_defaults_to_a2a():
    assert client_identity({}) == "a2a"
    assert client_identity({"metadata": {}}) == "a2a"
    assert client_identity({"metadata": "not-a-dict"}) == "a2a"


def test_client_identity_uses_metadata_client_id():
    assert client_identity({"metadata": {"clientId": "alpha-1"}}) == "alpha-1"
    assert client_identity({"metadata": {"clientId": "x" * 32}}) == "x" * 32


@pytest.mark.parametrize("bad", ["Alpha", "a_b", "", "x" * 33, 5, None])
def test_invalid_client_id_is_rejected(bad):
    with pytest.raises(A2aError) as exc:
        client_identity({"metadata": {"clientId": bad}})

    assert exc.value.code == errors.INVALID_PARAMS


# --- the /a2a route ---------------------------------------------------------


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


def _app(tmp_path, monkeypatch, a2a_token="a2a-secret"):
    monkeypatch.setenv("STAFFD_A2A_TOKEN", a2a_token)
    return create_app(config_dir=_config_dir(tmp_path), checkpointer=InMemorySaver())


def _rpc_body(params=None, method="SendMessage", request_id="req-1") -> dict:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": method,
        "params": _params() if params is None else params,
    }


def test_a2a_route_requires_the_a2a_token(tmp_path, monkeypatch):
    client = TestClient(_app(tmp_path, monkeypatch))

    assert client.post("/a2a", json=_rpc_body()).status_code == 401
    assert (
        client.post(
            "/a2a", json=_rpc_body(), headers={"Authorization": "Bearer wrong"}
        ).status_code
        == 401
    )


def test_a2a_route_rejects_the_operator_token(tmp_path, monkeypatch):
    monkeypatch.setenv("STAFFD_API_TOKEN", "op-secret")
    client = TestClient(_app(tmp_path, monkeypatch))

    r = client.post(
        "/a2a",
        json=_rpc_body(),
        headers={"A2A-Version": "1.0", "Authorization": "Bearer op-secret"},
    )

    assert r.status_code == 401


def test_a2a_route_sendmessage_creates_a_job(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    client = TestClient(app)

    r = client.post(
        "/a2a",
        json=_rpc_body(params=_params(metadata={"clientId": "smoke-1"})),
        headers={"A2A-Version": "1.0", "Authorization": "Bearer a2a-secret"},
    )

    assert r.status_code == 200
    reply = r.json()
    assert reply["jsonrpc"] == "2.0"
    assert reply["id"] == "req-1"
    task = reply["result"]["task"]
    job = app.state.store.get(task["id"])
    assert job is not None
    assert job.origin == "a2a:smoke-1"
    assert job.agent == "researcher"
    assert job.thread_id == task["contextId"]


def test_a2a_route_checks_the_version_header(tmp_path, monkeypatch):
    client = TestClient(_app(tmp_path, monkeypatch))

    r = client.post(
        "/a2a", json=_rpc_body(), headers={"Authorization": "Bearer a2a-secret"}
    )

    assert r.status_code == 200
    assert r.json()["error"]["code"] == errors.VERSION_NOT_SUPPORTED


def test_a2a_route_rejects_unknown_methods(tmp_path, monkeypatch):
    client = TestClient(_app(tmp_path, monkeypatch))

    r = client.post(
        "/a2a",
        json=_rpc_body(method="Bogus"),
        headers={"A2A-Version": "1.0", "Authorization": "Bearer a2a-secret"},
    )

    assert r.json()["error"]["code"] == errors.METHOD_NOT_FOUND
