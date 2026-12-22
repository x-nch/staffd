"""A2A HTTP client: the outbound side of the A2A endpoint.

``A2aClient`` calls another A2A agent over JSON-RPC/httpx: ``send`` posts one
``SendMessage`` and returns the task snapshot, ``wait`` polls ``GetTask`` until
the task stops moving or a deadline passes. Every request carries the A2A
protocol version header and the bearer token; the JSON-RPC id increments per
call. A non-200 HTTP status, a JSON-RPC error object or a malformed response
raises ``A2aClientError``: the client never retries, and the poll is always
bounded by ``max_wait_s``.

``send`` asks the server to return immediately (``configuration``
``returnImmediately``) so the HTTP call stays short no matter how long the task
runs; waiting is ``wait``'s job. The client identity travels as
``metadata.clientId`` because the server scopes tasks by it, so ``wait`` reuses
the identity of the last ``send`` (``staffd`` when nothing was sent).

Provisional: the A2A 1.0 method names and payload shapes are re-validated
against the official specification while the adapter is built.
"""

import time
import uuid
from typing import Any

import httpx

from .rpc import A2A_VERSION

# Task states after which polling stops: nothing more will happen by itself.
STOP_STATES = frozenset(
    {
        "TASK_STATE_COMPLETED",
        "TASK_STATE_FAILED",
        "TASK_STATE_CANCELED",
        "TASK_STATE_REJECTED",
        "TASK_STATE_AUTH_REQUIRED",
        "TASK_STATE_INPUT_REQUIRED",
    }
)


class A2aClientError(RuntimeError):
    """A failed A2A call: HTTP error, JSON-RPC error or malformed response."""


class A2aClient:
    """A JSON-RPC client for one A2A endpoint.

    ``client`` lets a caller (tests, or a caller that already owns a pool)
    inject its own ``httpx.Client``; otherwise one is created with ``timeout``
    and closed by ``close``/the context manager.
    """

    def __init__(
        self,
        url: str,
        token: str,
        *,
        client: httpx.Client | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._url = url
        self._token = token
        self._http = client if client is not None else httpx.Client(
            timeout=timeout, follow_redirects=False
        )
        self._owns_http = client is None
        self._next_id = 0
        self._client_id = "staffd"

    def close(self) -> None:
        """Close the underlying HTTP client when this instance owns it."""
        if self._owns_http:
            self._http.close()

    def __enter__(self) -> "A2aClient":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def send(
        self, text: str, *, skill: str | None = None, client_id: str = "staffd"
    ) -> dict[str, Any]:
        """Send one text message and return the task snapshot.

        ``skill`` rides in the message metadata and ``client_id`` in the
        request metadata; the identity is remembered for ``wait``.
        """
        message: dict[str, Any] = {
            "messageId": str(uuid.uuid4()),
            "role": "user",
            "parts": [{"text": text}],
        }
        if skill is not None:
            message["metadata"] = {"skill": skill}
        self._client_id = client_id
        result = self._call(
            "SendMessage",
            {
                "message": message,
                "metadata": {"clientId": client_id},
                "configuration": {"returnImmediately": True},
            },
        )
        return self._task(result)

    def wait(
        self, task_id: str, *, poll_s: float = 1.0, max_wait_s: float = 120.0
    ) -> dict[str, Any]:
        """Poll ``GetTask`` until the task stops moving or ``max_wait_s`` passes.

        Returns the latest snapshot: a task still working at the deadline is
        returned as-is. Uses the client identity of the last ``send``.
        """
        deadline = time.monotonic() + max(0.0, max_wait_s)
        while True:
            result = self._call(
                "GetTask", {"id": task_id, "metadata": {"clientId": self._client_id}}
            )
            task = self._task(result)
            if self._state(task) in STOP_STATES:
                return task
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return task
            time.sleep(min(poll_s, remaining))

    def _headers(self) -> dict[str, str]:
        return {
            "A2A-Version": A2A_VERSION,
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def _call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """POST one JSON-RPC request and return its ``result`` object."""
        self._next_id += 1
        body = {"jsonrpc": "2.0", "id": self._next_id, "method": method, "params": params}
        try:
            response = self._http.post(self._url, json=body, headers=self._headers())
        except httpx.HTTPError as exc:
            raise A2aClientError(f"A2A request to {self._url} failed: {exc}") from exc
        if response.status_code != 200:
            raise A2aClientError(
                f"A2A request to {self._url} failed with HTTP {response.status_code}: "
                f"{response.text[:200]}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise A2aClientError("A2A response is not valid JSON") from exc
        if not isinstance(payload, dict):
            raise A2aClientError("A2A response is not a JSON object")
        error = payload.get("error")
        if error is not None:
            if isinstance(error, dict):
                raise A2aClientError(f"A2A error {error.get('code')}: {error.get('message')}")
            raise A2aClientError(f"A2A error: {error}")
        result = payload.get("result")
        if not isinstance(result, dict):
            raise A2aClientError("A2A response has no result object")
        return result

    @staticmethod
    def _task(result: dict[str, Any]) -> dict[str, Any]:
        task = result.get("task")
        if not isinstance(task, dict):
            raise A2aClientError("A2A response has no task object")
        return task

    @staticmethod
    def _state(task: dict[str, Any]) -> str:
        status = task.get("status")
        state = status.get("state") if isinstance(status, dict) else None
        return state if isinstance(state, str) else ""
