"""A2A HTTP client: JSON-RPC envelope, auth headers, bounded polling and errors."""

import json
import time

import httpx
import pytest

from staffd.a2a.client import A2aClient, A2aClientError

URL = "http://a2a.test/a2a"


def _task(task_id: str = "t-1", state: str = "TASK_STATE_WORKING") -> dict:
    return {"id": task_id, "status": {"state": state}}


def _ok(request: httpx.Request, result: dict) -> httpx.Response:
    body = json.loads(request.content)
    return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})


def _client(handler, token: str = "secret-token") -> A2aClient:
    return A2aClient(URL, token, client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_client_error_is_a_runtime_error():
    assert issubclass(A2aClientError, RuntimeError)


def test_send_builds_jsonrpc_envelope_and_returns_task():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _ok(request, {"task": _task()})

    task = _client(handler).send("hello there", skill="research")

    assert task == _task()
    (request,) = seen
    assert request.method == "POST"
    assert str(request.url) == URL
    assert request.headers["A2A-Version"] == "1.0"
    assert request.headers["Authorization"] == "Bearer secret-token"
    assert request.headers["Content-Type"].startswith("application/json")

    body = json.loads(request.content)
    assert body["jsonrpc"] == "2.0"
    assert body["method"] == "SendMessage"
    assert isinstance(body["id"], int)
    message = body["params"]["message"]
    assert message["role"] == "user"
    assert message["messageId"]
    assert message["parts"] == [{"text": "hello there"}]
    assert message["metadata"] == {"skill": "research"}
    assert body["params"]["metadata"] == {"clientId": "staffd"}
    assert body["params"]["configuration"] == {"returnImmediately": True}


def test_send_omits_skill_metadata_and_carries_client_id():
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return _ok(request, {"task": _task()})

    _client(handler).send("hi", client_id="peer-1")

    message = bodies[0]["params"]["message"]
    assert "metadata" not in message
    assert bodies[0]["params"]["metadata"] == {"clientId": "peer-1"}


def test_request_ids_increment_per_call():
    ids: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        ids.append(json.loads(request.content)["id"])
        return _ok(request, {"task": _task(state="TASK_STATE_COMPLETED")})

    client = _client(handler)
    client.send("one")
    client.wait("t-1")

    assert ids == [1, 2]


def test_wait_polls_until_terminal_and_returns_latest():
    states = iter(["TASK_STATE_WORKING", "TASK_STATE_WORKING", "TASK_STATE_COMPLETED"])
    methods: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        methods.append(json.loads(request.content)["method"])
        return _ok(request, {"task": _task(state=next(states))})

    task = _client(handler).wait("t-1", poll_s=0.001, max_wait_s=5)

    assert task["status"]["state"] == "TASK_STATE_COMPLETED"
    assert methods == ["GetTask", "GetTask", "GetTask"]


def test_wait_stops_on_auth_required():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return _ok(request, {"task": _task(state="TASK_STATE_AUTH_REQUIRED")})

    task = _client(handler).wait("t-1", poll_s=0.001, max_wait_s=5)

    assert task["status"]["state"] == "TASK_STATE_AUTH_REQUIRED"
    assert len(calls) == 1


def test_wait_sends_task_id_and_the_send_client_identity():
    params: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["method"] == "SendMessage":
            return _ok(request, {"task": _task()})
        params.append(body["params"])
        return _ok(request, {"task": _task(state="TASK_STATE_COMPLETED")})

    client = _client(handler)
    client.send("hi", client_id="peer-2")
    client.wait("t-9", poll_s=0.001)

    assert params == [{"id": "t-9", "metadata": {"clientId": "peer-2"}}]


def test_wait_stops_at_max_wait():
    calls: list[int] = []
    started = time.monotonic()

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return _ok(request, {"task": _task()})

    task = _client(handler).wait("t-1", poll_s=0.01, max_wait_s=0.05)

    assert task["status"]["state"] == "TASK_STATE_WORKING"
    assert 1 <= len(calls) <= 12
    assert time.monotonic() - started < 2


def test_wait_with_no_budget_polls_once():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return _ok(request, {"task": _task()})

    _client(handler).wait("t-1", poll_s=0.01, max_wait_s=0)

    assert len(calls) == 1


def test_http_error_status_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="unavailable")

    with pytest.raises(A2aClientError, match="503"):
        _client(handler).send("hi")


def test_jsonrpc_error_raises_with_code_and_message():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        error = {"code": -32602, "message": "bad params"}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "error": error})

    with pytest.raises(A2aClientError, match=r"-32602.*bad params"):
        _client(handler).send("hi")


def test_wait_propagates_jsonrpc_error():
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        error = {"code": -32001, "message": "Task not found"}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "error": error})

    with pytest.raises(A2aClientError, match="Task not found"):
        _client(handler).wait("t-1", poll_s=0.001, max_wait_s=1)


def test_invalid_json_body_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="not json")

    with pytest.raises(A2aClientError, match="JSON"):
        _client(handler).send("hi")


def test_result_without_task_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        return _ok(request, {"unexpected": True})

    with pytest.raises(A2aClientError, match="task"):
        _client(handler).send("hi")


def test_transport_error_raises_client_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    with pytest.raises(A2aClientError, match="connection refused"):
        _client(handler).send("hi")


def test_wait_stops_on_input_required():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {"task": {
            "id": "t1", "status": {"state": "TASK_STATE_INPUT_REQUIRED"}}}})

    client = A2aClient("http://a2a.test/a2a", "tok",
                       client=httpx.Client(transport=httpx.MockTransport(handler)))
    task = client.wait("t1", poll_s=0.01, max_wait_s=5)
    assert task["status"]["state"] == "TASK_STATE_INPUT_REQUIRED"
    assert len(calls) == 1          # stopped immediately, did not poll to the deadline


def test_client_does_not_follow_redirects():
    import pytest
    from staffd.a2a.client import A2aClientError

    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://evil.test/x"})

    client = A2aClient("http://a2a.test/a2a", "tok",
                       client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(A2aClientError):
        client.send("hi")
    assert len(seen) == 1          # the redirect was never followed
