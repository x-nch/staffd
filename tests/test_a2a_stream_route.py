"""Streaming methods and the /a2a/stream SSE route.

``SendStreamingMessage`` reuses SendMessage's creation rules and streams from
seq 0; ``SubscribeToTask`` tails an owned, non-terminal task from its snapshot;
the route serves SSE behind the A2A token, re-identifies every frame with the
request id, and a closed response never cancels the job.
"""

import json
import time
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from staffd.a2a import errors
from staffd.a2a.errors import A2aError
from staffd.a2a.rpc import (
    dispatch_stream,
    handle_rpc_stream,
    send_streaming_message,
    subscribe_to_task,
)
from staffd.api import create_app
from staffd.config import (
    A2aConfig,
    A2aPolicy,
    AppConfig,
    ModelsConfig,
    PermissionsConfig,
    ServiceConfig,
)
from staffd.jobs import Job, JobStatus, JobStore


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
    params = {"message": _message()}
    params.update(overrides)
    return params


def _job(
    store: JobStore,
    *,
    origin: str = "a2a:alpha",
    thread: str = "ctx-1",
    status: JobStatus = JobStatus.queued,
) -> Job:
    job = store.create(thread, "researcher", "work", origin=origin)
    if status is not JobStatus.queued:
        store.set_status(job.id, JobStatus.running)
        if status is not JobStatus.running:
            store.set_status(job.id, status)
    return store.get(job.id)


def _chunk_frame(chunk: str) -> dict:
    assert chunk.startswith("data: ") and chunk.endswith("\n\n"), chunk
    return json.loads(chunk[len("data: "):-2])


def _line_frame(line: str) -> dict:
    assert line.startswith("data: "), line
    return json.loads(line[len("data: "):])


def _rpc_body(method: str = "SubscribeToTask", params: dict | None = None, request_id="req-1"):
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}


# --- SendStreamingMessage ---------------------------------------------------


def test_send_streaming_creates_one_job_and_streams_its_snapshot(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()

    gen = send_streaming_message(_params(), store=store, pool=pool, cfg=_cfg(), client="a2a")
    try:
        first = _chunk_frame(next(gen))
    finally:
        gen.close()

    assert len(pool.submitted) == 1
    job = pool.submitted[0]
    assert first["result"]["task"]["id"] == job.id
    assert first["result"]["task"]["status"]["state"] == "TASK_STATE_SUBMITTED"
    assert store.get(job.id) is not None


def test_send_streaming_has_send_message_creation_rules(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()

    gen = send_streaming_message(
        _params(message=_message(metadata={"skill": "reviewer"})),
        store=store,
        pool=pool,
        cfg=_cfg(exposed_skills=["researcher", "reviewer"]),
        client="a2a",
    )
    gen.close()

    assert pool.submitted[0].agent == "reviewer"
    assert pool.submitted[0].origin == "a2a:a2a"
    assert pool.submitted[0].thread_id.startswith("a2a-")


def test_send_streaming_replays_from_seq_zero(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()
    params = _params()

    first_gen = send_streaming_message(params, store=store, pool=pool, cfg=_cfg(), client="a2a")
    next(first_gen)  # the snapshot
    job = pool.submitted[0]
    store.set_status(job.id, JobStatus.running)
    first_gen.close()

    # A retried message is deduped to the same job, and the new stream starts
    # at seq 0 so the already-recorded WORKING event is replayed.
    retry = send_streaming_message(params, store=store, pool=pool, cfg=_cfg(), client="a2a")
    try:
        snapshot_frame = _chunk_frame(next(retry))
        working = _chunk_frame(next(retry))["result"]["statusUpdate"]
    finally:
        retry.close()

    assert len(pool.submitted) == 1
    assert snapshot_frame["result"]["task"]["id"] == job.id
    assert working["taskId"] == job.id
    assert working["status"]["state"] == "TASK_STATE_WORKING"


def test_send_streaming_rejects_a_bad_message(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()

    with pytest.raises(A2aError) as exc:
        send_streaming_message(
            _params(message=_message(parts=[{"file": {"uri": "file:///etc/passwd"}}])),
            store=store,
            pool=pool,
            cfg=_cfg(),
            client="a2a",
        )

    assert exc.value.code == errors.CONTENT_TYPE_NOT_SUPPORTED
    assert pool.submitted == []


# --- SubscribeToTask --------------------------------------------------------


def test_subscribe_streams_the_snapshot_then_only_new_events(tmp_path):
    store = JobStore(tmp_path / "jobs.db")
    job = _job(store, status=JobStatus.running)  # seq 1: the running event

    gen = subscribe_to_task({"id": job.id}, store=store, client="alpha")
    try:
        first = _chunk_frame(next(gen))["result"]["task"]
        store.set_status(job.id, JobStatus.done)  # seq 2
        done = _chunk_frame(next(gen))["result"]["statusUpdate"]
        assert next(gen, None) is None
    finally:
        gen.close()

    assert first["id"] == job.id
    assert first["status"]["state"] == "TASK_STATE_WORKING"
    # The running event is already reflected in the snapshot: not replayed.
    assert done["seq"] == 2
    assert done["status"]["state"] == "TASK_STATE_COMPLETED"
    assert done["final"] is True


@pytest.mark.parametrize(
    "status", [JobStatus.done, JobStatus.failed, JobStatus.cancelled]
)
def test_subscribe_to_a_terminal_task_is_unsupported(status, tmp_path):
    store = JobStore(tmp_path / "jobs.db")
    job = _job(store, status=status)

    with pytest.raises(A2aError) as exc:
        subscribe_to_task({"id": job.id}, store=store, client="alpha")

    assert exc.value.code == errors.UNSUPPORTED_OPERATION


def test_subscribe_to_a_foreign_task_is_not_found(tmp_path):
    store = JobStore(tmp_path / "jobs.db")
    job = _job(store, origin="a2a:beta")

    with pytest.raises(A2aError) as foreign:
        subscribe_to_task({"id": job.id}, store=store, client="alpha")
    with pytest.raises(A2aError) as unknown:
        subscribe_to_task({"id": "does-not-exist"}, store=store, client="alpha")

    assert foreign.value.code == errors.TASK_NOT_FOUND
    assert foreign.value.message == unknown.value.message


def test_subscribe_to_a_local_job_is_not_found(tmp_path):
    store = JobStore(tmp_path / "jobs.db")
    job = _job(store, origin="")

    with pytest.raises(A2aError) as exc:
        subscribe_to_task({"id": job.id}, store=store, client="alpha")

    assert exc.value.code == errors.TASK_NOT_FOUND


# --- dispatch_stream --------------------------------------------------------


def test_dispatch_stream_routes_the_streaming_methods(tmp_path):
    store, pool = JobStore(tmp_path / "jobs.db"), _Pool()
    metadata = {"clientId": "alpha"}

    sent = dispatch_stream(
        "SendStreamingMessage",
        {"message": _message(), "metadata": metadata},
        store=store,
        pool=pool,
        cfg=_cfg(),
    )
    try:
        first = _chunk_frame(next(sent))["result"]["task"]
    finally:
        sent.close()

    subscribed = dispatch_stream(
        "SubscribeToTask", {"id": first["id"], "metadata": metadata},
        store=store, pool=pool, cfg=_cfg(),
    )
    try:
        again = _chunk_frame(next(subscribed))["result"]["task"]
    finally:
        subscribed.close()

    assert again["id"] == first["id"]


@pytest.mark.parametrize("method", ["SendMessage", "GetTask", "ListTasks", "CancelTask", "Bogus"])
def test_dispatch_stream_rejects_non_streaming_methods(method, tmp_path):
    with pytest.raises(A2aError) as exc:
        dispatch_stream(
            method, {}, store=JobStore(tmp_path / "jobs.db"), pool=_Pool(), cfg=_cfg()
        )

    assert exc.value.code == errors.METHOD_NOT_FOUND


def test_dispatch_stream_checks_the_method_before_the_client_identity(tmp_path):
    with pytest.raises(A2aError) as exc:
        dispatch_stream(
            "Bogus",
            {"metadata": {"clientId": "NOT VALID"}},
            store=JobStore(tmp_path / "jobs.db"),
            pool=_Pool(),
            cfg=_cfg(),
        )

    assert exc.value.code == errors.METHOD_NOT_FOUND


# --- handle_rpc_stream ------------------------------------------------------


def test_stream_frames_carry_the_request_id(tmp_path):
    store = JobStore(tmp_path / "jobs.db")
    job = _job(store, status=JobStatus.running)

    gen = handle_rpc_stream(
        _rpc_body("SubscribeToTask", {"id": job.id}, request_id="req-42"),
        lambda method, params: subscribe_to_task(params, store=store, client="alpha"),
        version="1.0",
    )
    try:
        frame = _chunk_frame(next(gen))
    finally:
        gen.close()

    assert frame["jsonrpc"] == "2.0"
    assert frame["id"] == "req-42"
    assert frame["result"]["task"]["id"] == job.id


def test_keepalive_chunks_pass_through_unchanged():
    gen = handle_rpc_stream(
        _rpc_body(), lambda method, params: iter([": keepalive\n\n"]), version="1.0"
    )
    try:
        assert next(gen) == ": keepalive\n\n"
    finally:
        gen.close()


def test_stream_version_gate_is_one_error_frame():
    gen = handle_rpc_stream(_rpc_body(), lambda method, params: iter(()), version=None)

    frame = _chunk_frame(next(gen))

    assert frame["id"] == "req-1"
    assert frame["error"]["code"] == errors.VERSION_NOT_SUPPORTED
    assert next(gen, None) is None


def test_stream_dispatch_error_is_one_error_frame(tmp_path):
    store = JobStore(tmp_path / "jobs.db")
    job = _job(store, origin="a2a:beta")

    gen = handle_rpc_stream(
        _rpc_body("SubscribeToTask", {"id": job.id}),
        lambda method, params: subscribe_to_task(params, store=store, client="alpha"),
        version="1.0",
    )
    try:
        frame = _chunk_frame(next(gen))
    finally:
        gen.close()

    assert frame["id"] == "req-1"
    assert frame["error"]["code"] == errors.TASK_NOT_FOUND
    assert next(gen, None) is None


def _chunk_frame_source(result: dict) -> str:
    return f"data: {json.dumps({'jsonrpc': '2.0', 'id': None, 'result': result})}\n\n"


def test_stream_iteration_error_is_one_final_error_frame():
    def frames():
        yield _chunk_frame_source({"task": {"id": "t-1"}})
        raise A2aError(errors.TASK_NOT_FOUND, "Task not found")

    gen = handle_rpc_stream(_rpc_body(), lambda method, params: frames(), version="1.0")
    try:
        first = _chunk_frame(next(gen))
        second = _chunk_frame(next(gen))
    finally:
        gen.close()

    assert first["result"] == {"task": {"id": "t-1"}}
    assert second["error"]["code"] == errors.TASK_NOT_FOUND
    assert next(gen, None) is None


# --- the /a2a/stream route ---------------------------------------------------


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


def _app(tmp_path, monkeypatch, a2a_token="a2a-secret", a2a: dict | None = None):
    monkeypatch.setenv("STAFFD_A2A_TOKEN", a2a_token)
    config_dir = _config_dir(tmp_path)
    if a2a is not None:
        staff_path = config_dir / "staff.yaml"
        staff = yaml.safe_load(staff_path.read_text())
        staff["a2a"] = a2a
        staff_path.write_text(yaml.safe_dump(staff))
    return create_app(config_dir=config_dir, checkpointer=InMemorySaver())


_HEADERS = {"A2A-Version": "1.0", "Authorization": "Bearer a2a-secret"}

@pytest.fixture
def fast_stream(monkeypatch):
    """Shorten the stream's poll/keepalive so an early close returns quickly.

    A StreamingResponse cannot interrupt a sync generator blocked in a poll,
    so a disconnect waits for the next keepalive (15s by default).
    """
    from staffd.a2a import rpc as rpc_module

    real = rpc_module.event_stream

    def fast(*args, **kwargs):
        kwargs.setdefault("poll_s", 0.01)
        kwargs.setdefault("keepalive_s", 0.05)
        return real(*args, **kwargs)

    monkeypatch.setattr(rpc_module, "event_stream", fast)



def _subscribe_body(job_id: str, client: str = "smoke-1", request_id="req-1") -> dict:
    return _rpc_body(
        "SubscribeToTask",
        {"id": job_id, "metadata": {"clientId": client}},
        request_id=request_id,
    )


def test_stream_route_requires_the_a2a_token(tmp_path, monkeypatch):
    client = TestClient(_app(tmp_path, monkeypatch))

    r = client.post("/a2a/stream", json=_subscribe_body("t-1"))

    assert r.status_code == 401


def test_stream_route_serves_sse_with_the_snapshot_first(tmp_path, monkeypatch, fast_stream):
    app = _app(tmp_path, monkeypatch)
    job = _job(app.state.store, origin="a2a:smoke-1", status=JobStatus.running)

    with TestClient(app).stream(
        "POST", "/a2a/stream", json=_subscribe_body(job.id), headers=_HEADERS
    ) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-store"
        frame = _line_frame(next(response.iter_lines()))

    assert frame["jsonrpc"] == "2.0"
    assert frame["id"] == "req-1"
    assert frame["result"]["task"]["id"] == job.id
    assert frame["result"]["task"]["status"]["state"] == "TASK_STATE_WORKING"


def test_stream_route_subscribe_to_a_terminal_task_is_unsupported(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    job = _job(app.state.store, origin="a2a:smoke-1", status=JobStatus.done)

    with TestClient(app).stream(
        "POST", "/a2a/stream", json=_subscribe_body(job.id), headers=_HEADERS
    ) as response:
        frame = _line_frame(next(response.iter_lines()))

    assert frame["id"] == "req-1"
    assert frame["error"]["code"] == errors.UNSUPPORTED_OPERATION


def test_stream_route_subscribe_to_a_foreign_task_is_not_found(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    job = _job(app.state.store, origin="a2a:other", status=JobStatus.running)

    with TestClient(app).stream(
        "POST", "/a2a/stream", json=_subscribe_body(job.id), headers=_HEADERS
    ) as response:
        frame = _line_frame(next(response.iter_lines()))

    assert frame["error"]["code"] == errors.TASK_NOT_FOUND


def test_closing_the_response_early_does_not_cancel_the_job(tmp_path, monkeypatch, fast_stream):
    app = _app(tmp_path, monkeypatch)
    job = _job(app.state.store, origin="a2a:smoke-1", status=JobStatus.running)

    with TestClient(app).stream(
        "POST", "/a2a/stream", json=_subscribe_body(job.id), headers=_HEADERS
    ) as response:
        assert _line_frame(next(response.iter_lines()))["result"]["task"]["id"] == job.id
        # Leaving the block closes the response iterator: a client disconnect.

    assert app.state.store.get(job.id).status is JobStatus.running


def test_stream_route_caps_concurrent_streams(tmp_path, monkeypatch, fast_stream):
    app = _app(tmp_path, monkeypatch, a2a={"card": {"max_streams": 1}})
    job = _job(app.state.store, origin="a2a:smoke-1", status=JobStatus.running)
    body = _subscribe_body(job.id)

    with TestClient(app) as client:
        with client.stream("POST", "/a2a/stream", json=body, headers=_HEADERS) as first:
            assert first.status_code == 200
            # Keep the line iterator alive: httpx closes the response when the
            # generator is garbage-collected (so an inline next() would close
            # the stream and free the permit before the cap is checked).
            lines = first.iter_lines()
            assert _line_frame(next(lines))["result"]["task"]["id"] == job.id
            # The single permit is held by the open stream.
            refused = client.post("/a2a/stream", json=body, headers=_HEADERS)
            assert refused.status_code == 429
            assert "Retry-After" in refused.headers
        # The first stream is closed: its permit must be free again.
        for _ in range(200):
            with client.stream(
                "POST", "/a2a/stream", json=body, headers=_HEADERS
            ) as again:
                if again.status_code == 200:
                    frame = _line_frame(next(again.iter_lines()))
                    assert frame["result"]["task"]["id"] == job.id
                    return
            time.sleep(0.01)
        pytest.fail("the stream permit was not released")


def test_stream_permit_released_on_early_close_while_job_runs(
    tmp_path, monkeypatch, fast_stream
):
    """Closing the client stream returns the permit immediately, even if the job
    is still running (no waiting for the generator to be garbage-collected)."""
    app = _app(tmp_path, monkeypatch, a2a={"card": {"max_streams": 1}})
    job = _job(app.state.store, origin="a2a:smoke-1", status=JobStatus.running)
    body = _subscribe_body(job.id)

    with TestClient(app) as client:
        with client.stream("POST", "/a2a/stream", json=body, headers=_HEADERS) as first:
            assert first.status_code == 200
            lines = first.iter_lines()
            assert _line_frame(next(lines))["result"]["task"]["id"] == job.id
            assert app.state.a2a_streams._value == 0
        assert app.state.store.get(job.id).status is JobStatus.running
        assert app.state.a2a_streams._value == 1
