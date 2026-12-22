"""GetTask / ListTasks / CancelTask: origin scoping, pagination and cancellation."""

from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from staffd.a2a import errors
from staffd.a2a.errors import A2aError
from staffd.a2a.rpc import cancel_task, dispatch, get_task, list_tasks
from staffd.api import create_app
from staffd.config import AppConfig, ModelsConfig, PermissionsConfig, ServiceConfig
from staffd.jobs import Job, JobStatus, JobStore
from staffd.worker import WorkerPool


def _store(tmp_path: Path) -> JobStore:
    return JobStore(tmp_path / "jobs.db")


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


def _pool(store: JobStore, tmp_path: Path) -> WorkerPool:
    # cancel() only touches the store and its own lock, so no graph is needed.
    return WorkerPool(store, graph=None, workspace=tmp_path, config_for=lambda _: {})


def _cfg() -> AppConfig:
    return AppConfig(
        staff={},
        models=ModelsConfig(default_role="default", roles={}),
        permissions=PermissionsConfig(roles={}),
        service=ServiceConfig(),
    )


# --- GetTask ----------------------------------------------------------------


def test_get_task_returns_the_task_snapshot(tmp_path):
    store = _store(tmp_path)
    job = _job(store)

    result = get_task({"id": job.id}, store=store, client="alpha")

    task = result["task"]
    assert task["id"] == job.id
    assert task["contextId"] == "ctx-1"
    assert task["status"]["state"] == "TASK_STATE_SUBMITTED"


def test_get_task_reflects_the_current_state(tmp_path):
    store = _store(tmp_path)
    job = _job(store, status=JobStatus.running)

    assert (
        get_task({"id": job.id}, store=store, client="alpha")["task"]["status"]["state"]
        == "TASK_STATE_WORKING"
    )

    store.set_status(job.id, JobStatus.done)
    assert (
        get_task({"id": job.id}, store=store, client="alpha")["task"]["status"]["state"]
        == "TASK_STATE_COMPLETED"
    )


@pytest.mark.parametrize("params", [{}, {"id": None}, {"id": ""}, {"id": 7}, {"id": ["x"]}])
def test_get_task_without_a_usable_id_is_not_found(params, tmp_path):
    with pytest.raises(A2aError) as exc:
        get_task(params, store=_store(tmp_path), client="alpha")

    assert exc.value.code == errors.TASK_NOT_FOUND


def test_get_task_unknown_id_is_not_found(tmp_path):
    with pytest.raises(A2aError) as exc:
        get_task({"id": "does-not-exist"}, store=_store(tmp_path), client="alpha")

    assert exc.value.code == errors.TASK_NOT_FOUND


def test_get_task_of_another_client_is_the_same_not_found(tmp_path):
    store = _store(tmp_path)
    job = _job(store, origin="a2a:beta")

    with pytest.raises(A2aError) as foreign:
        get_task({"id": job.id}, store=store, client="alpha")
    with pytest.raises(A2aError) as unknown:
        get_task({"id": "does-not-exist"}, store=store, client="alpha")

    assert foreign.value.code == errors.TASK_NOT_FOUND
    assert foreign.value.message == unknown.value.message


def test_get_task_of_a_local_job_is_not_found(tmp_path):
    store = _store(tmp_path)
    job = _job(store, origin="")

    with pytest.raises(A2aError) as exc:
        get_task({"id": job.id}, store=store, client="alpha")

    assert exc.value.code == errors.TASK_NOT_FOUND


# --- ListTasks --------------------------------------------------------------


def test_list_tasks_is_scoped_to_the_client(tmp_path):
    store = _store(tmp_path)
    mine = _job(store, origin="a2a:alpha", thread="a-1")
    _job(store, origin="a2a:beta", thread="b-1")
    _job(store, origin="", thread="local-1")

    result = list_tasks({}, store=store, client="alpha")

    assert [t["id"] for t in result["tasks"]] == [mine.id]


def test_list_tasks_is_newest_first(tmp_path):
    store = _store(tmp_path)
    ids = [_job(store, thread=f"ctx-{i}").id for i in range(3)]

    result = list_tasks({}, store=store, client="alpha")

    assert [t["id"] for t in result["tasks"]] == list(reversed(ids))


def test_list_tasks_is_empty_without_jobs(tmp_path):
    assert list_tasks({}, store=_store(tmp_path), client="alpha") == {
        "tasks": [],
        "nextPageToken": "",
    }


def test_list_tasks_defaults_to_fifty_per_page(tmp_path):
    store = _store(tmp_path)
    ids = [_job(store, thread=f"ctx-{i}").id for i in range(55)]

    first = list_tasks({}, store=store, client="alpha")

    assert len(first["tasks"]) == 50
    assert [t["id"] for t in first["tasks"]] == list(reversed(ids))[:50]
    assert first["nextPageToken"] == ids[5]

    second = list_tasks({"pageToken": first["nextPageToken"]}, store=store, client="alpha")

    assert [t["id"] for t in second["tasks"]] == list(reversed(ids))[50:]
    assert second["nextPageToken"] == ""


def test_list_tasks_page_size_is_capped_at_one_hundred(tmp_path):
    store = _store(tmp_path)
    for i in range(105):
        _job(store, thread=f"ctx-{i}")

    result = list_tasks({"pageSize": 500}, store=store, client="alpha")

    assert len(result["tasks"]) == 100
    assert result["nextPageToken"] != ""


@pytest.mark.parametrize("page_size", [0, -1, "5", 1.5, True, []])
def test_list_tasks_rejects_an_invalid_page_size(page_size, tmp_path):
    with pytest.raises(A2aError) as exc:
        list_tasks({"pageSize": page_size}, store=_store(tmp_path), client="alpha")

    assert exc.value.code == errors.INVALID_PARAMS


def test_list_tasks_null_page_size_uses_the_default(tmp_path):
    store = _store(tmp_path)
    _job(store)

    assert len(list_tasks({"pageSize": None}, store=store, client="alpha")["tasks"]) == 1


def test_list_tasks_paginates_without_gaps_or_duplicates(tmp_path):
    store = _store(tmp_path)
    ids = [_job(store, thread=f"ctx-{i}").id for i in range(5)]

    seen: list[str] = []
    token = ""
    while True:
        params: dict = {"pageSize": 2}
        if token:
            params["pageToken"] = token
        page = list_tasks(params, store=store, client="alpha")
        seen.extend(t["id"] for t in page["tasks"])
        token = page["nextPageToken"]
        if not token:
            break

    assert seen == list(reversed(ids))


def test_list_tasks_exact_page_boundary_has_no_next_token(tmp_path):
    store = _store(tmp_path)
    for i in range(2):
        _job(store, thread=f"ctx-{i}")

    result = list_tasks({"pageSize": 2}, store=store, client="alpha")

    assert len(result["tasks"]) == 2
    assert result["nextPageToken"] == ""


@pytest.mark.parametrize("token", ["does-not-exist", "j" * 12])
def test_list_tasks_unknown_page_token_is_invalid(token, tmp_path):
    with pytest.raises(A2aError) as exc:
        list_tasks({"pageToken": token}, store=_store(tmp_path), client="alpha")

    assert exc.value.code == errors.INVALID_PARAMS


def test_list_tasks_foreign_page_token_is_invalid(tmp_path):
    store = _store(tmp_path)
    beta = _job(store, origin="a2a:beta")

    with pytest.raises(A2aError) as exc:
        list_tasks({"pageToken": beta.id}, store=store, client="alpha")

    assert exc.value.code == errors.INVALID_PARAMS


@pytest.mark.parametrize("token", [5, "", [], True])
def test_list_tasks_rejects_an_invalid_page_token(token, tmp_path):
    with pytest.raises(A2aError) as exc:
        list_tasks({"pageToken": token}, store=_store(tmp_path), client="alpha")

    assert exc.value.code == errors.INVALID_PARAMS


# --- CancelTask -------------------------------------------------------------


def test_cancel_queued_task(tmp_path):
    store = _store(tmp_path)
    job = _job(store)

    result = cancel_task(
        {"id": job.id}, store=store, pool=_pool(store, tmp_path), client="alpha"
    )

    assert result["task"]["id"] == job.id
    assert result["task"]["status"]["state"] == "TASK_STATE_CANCELED"
    assert store.get(job.id).status is JobStatus.cancelled


def test_cancel_rejects_a_pending_approval(tmp_path):
    store = _store(tmp_path)
    job = _job(store, status=JobStatus.awaiting_approval)

    result = cancel_task(
        {"id": job.id}, store=store, pool=_pool(store, tmp_path), client="alpha"
    )

    assert result["task"]["status"]["state"] == "TASK_STATE_CANCELED"
    assert store.get(job.id).status is JobStatus.cancelled


def test_cancel_running_task_reaches_the_pool(tmp_path):
    store = _store(tmp_path)
    job = _job(store, status=JobStatus.running)
    calls: list[str] = []

    class _Pool:
        def cancel(self, job_id: str) -> bool:
            calls.append(job_id)
            return True

    result = cancel_task({"id": job.id}, store=store, pool=_Pool(), client="alpha")

    assert calls == [job.id]
    assert result["task"]["status"]["state"] == "TASK_STATE_WORKING"


@pytest.mark.parametrize("status", [JobStatus.done, JobStatus.failed, JobStatus.cancelled])
def test_cancel_terminal_task_is_not_cancelable(status, tmp_path):
    store = _store(tmp_path)
    job = _job(store, status=status)

    with pytest.raises(A2aError) as exc:
        cancel_task(
            {"id": job.id}, store=store, pool=_pool(store, tmp_path), client="alpha"
        )

    assert exc.value.code == errors.TASK_NOT_CANCELABLE


def test_cancel_lost_race_is_not_cancelable(tmp_path):
    store = _store(tmp_path)
    job = _job(store)

    class _Pool:
        def cancel(self, job_id: str) -> bool:
            return False

    with pytest.raises(A2aError) as exc:
        cancel_task({"id": job.id}, store=store, pool=_Pool(), client="alpha")

    assert exc.value.code == errors.TASK_NOT_CANCELABLE


def test_cancel_unknown_task_is_not_found(tmp_path):
    with pytest.raises(A2aError) as exc:
        cancel_task({"id": "does-not-exist"}, store=_store(tmp_path), pool=None, client="alpha")

    assert exc.value.code == errors.TASK_NOT_FOUND


def test_cancel_another_clients_task_is_not_found_and_untouched(tmp_path):
    store = _store(tmp_path)
    job = _job(store, origin="a2a:beta")
    calls: list[str] = []

    class _Pool:
        def cancel(self, job_id: str) -> bool:
            calls.append(job_id)
            return True

    with pytest.raises(A2aError) as exc:
        cancel_task({"id": job.id}, store=store, pool=_Pool(), client="alpha")

    assert exc.value.code == errors.TASK_NOT_FOUND
    assert calls == []
    assert store.get(job.id).status is JobStatus.queued


# --- dispatch ---------------------------------------------------------------


def test_dispatch_routes_the_task_methods(tmp_path):
    store = _store(tmp_path)
    job = _job(store)
    pool = _pool(store, tmp_path)
    params = {"id": job.id, "metadata": {"clientId": "alpha"}}

    got = dispatch("GetTask", params, store=store, pool=pool, cfg=_cfg())
    listed = dispatch("ListTasks", params, store=store, pool=pool, cfg=_cfg())
    cancelled = dispatch("CancelTask", params, store=store, pool=pool, cfg=_cfg())

    assert got["task"]["id"] == job.id
    assert [t["id"] for t in listed["tasks"]] == [job.id]
    assert cancelled["task"]["status"]["state"] == "TASK_STATE_CANCELED"


def test_dispatch_unknown_method_is_method_not_found(tmp_path):
    with pytest.raises(A2aError) as exc:
        dispatch(
            "Bogus",
            {"metadata": {"clientId": "NOT VALID"}},
            store=_store(tmp_path),
            pool=None,
            cfg=_cfg(),
        )

    assert exc.value.code == errors.METHOD_NOT_FOUND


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


def _call(app, method: str, params: dict, client: str = "smoke-1") -> dict:
    body = {
        "jsonrpc": "2.0",
        "id": "req-1",
        "method": method,
        "params": {**params, "metadata": {"clientId": client}},
    }
    headers = {"A2A-Version": "1.0", "Authorization": "Bearer a2a-secret"}
    return TestClient(app).post("/a2a", json=body, headers=headers).json()


def test_a2a_route_get_task(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    job = app.state.store.create("ctx-1", "researcher", "work", origin="a2a:smoke-1")

    reply = _call(app, "GetTask", {"id": job.id})

    assert reply["result"]["task"]["id"] == job.id


def test_a2a_route_get_task_is_client_scoped(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    job = app.state.store.create("ctx-1", "researcher", "work", origin="a2a:other")

    reply = _call(app, "GetTask", {"id": job.id})

    assert reply["error"]["code"] == errors.TASK_NOT_FOUND


def test_a2a_route_list_tasks(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    mine = app.state.store.create("ctx-1", "researcher", "work", origin="a2a:smoke-1")
    app.state.store.create("ctx-2", "researcher", "work", origin="a2a:other")

    reply = _call(app, "ListTasks", {})

    assert [t["id"] for t in reply["result"]["tasks"]] == [mine.id]
    assert reply["result"]["nextPageToken"] == ""


def test_a2a_route_cancel_task(tmp_path, monkeypatch):
    app = _app(tmp_path, monkeypatch)
    job = app.state.store.create("ctx-1", "researcher", "work", origin="a2a:smoke-1")

    reply = _call(app, "CancelTask", {"id": job.id})

    assert reply["result"]["task"]["status"]["state"] == "TASK_STATE_CANCELED"
    assert app.state.store.get(job.id).status is JobStatus.cancelled
