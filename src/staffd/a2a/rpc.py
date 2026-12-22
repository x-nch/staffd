"""JSON-RPC 2.0 envelope for the A2A endpoint.

The envelope validates the request shape, gates on the A2A protocol version,
then hands the method and params to a dispatcher. Method resolution belongs to
the dispatcher: it raises ``A2aError(METHOD_NOT_FOUND, ...)`` for unknown
methods. ``A2aError`` surfaces its own code and message; any other exception is
logged locally and masked as an internal error, never leaking a stack trace.

The method set is ``SendMessage``, ``GetTask``, ``ListTasks`` and ``CancelTask``,
routed by ``dispatch``; the streaming set is ``SendStreamingMessage`` and
``SubscribeToTask``, routed by ``dispatch_stream`` into the SSE event generator
from ``.stream``. ``send_message`` validates one message, creates (or replays)
exactly one job and submits it to the worker pool; ``send_streaming_message``
creates it the same way and streams it from seq 0 instead. The task methods are
scoped by client: a client only ever sees or cancels jobs whose origin is
``a2a_origin(client)``, and anything else is reported as ``TASK_NOT_FOUND`` so a
reply never reveals that a task exists at another origin.

Provisional: the A2A 1.0 method names and error numbers used here are
re-validated against the official specification while the adapter is built.
"""

import json
import logging
import re
import time
import uuid
from collections.abc import Callable, Iterator

from ..config import AppConfig
from ..jobs import A2aJobOutcome, Job, JobStatus, JobStore
from ..trust import a2a_origin
from ..worker import WorkerPool
from .errors import (
    CONTENT_TYPE_NOT_SUPPORTED,
    INTERNAL,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    TASK_NOT_CANCELABLE,
    TASK_NOT_FOUND,
    UNSUPPORTED_OPERATION,
    VERSION_NOT_SUPPORTED,
    A2aError,
)
from .mapping import to_task
from .stream import event_stream, snapshot

logger = logging.getLogger(__name__)

A2A_VERSION = "1.0"

_CLIENT_ID = re.compile(r"[a-z0-9-]{1,32}")

_METHODS = frozenset({"SendMessage", "GetTask", "ListTasks", "CancelTask"})
_STREAM_METHODS = frozenset({"SendStreamingMessage", "SubscribeToTask"})

_DEFAULT_PAGE_SIZE = 50
_MAX_PAGE_SIZE = 100

# Nothing more will happen by itself in these states: they cannot be cancelled.
_TERMINAL = frozenset({JobStatus.done, JobStatus.failed, JobStatus.cancelled})

# Bounded wait for a SendMessage that did not ask to return immediately.
_WAIT_TIMEOUT_SECONDS = 120.0
_WAIT_POLL_SECONDS = 0.5
# States a waiting client is released on: nothing more will happen by itself.
_WAIT_STATES = frozenset(
    {
        JobStatus.awaiting_approval,
        JobStatus.done,
        JobStatus.failed,
        JobStatus.cancelled,
    }
)


def _error(request_id: object, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


class _Reject(Exception):
    """A malformed JSON-RPC request; ``reply`` is the error response to send."""

    def __init__(self, reply: dict) -> None:
        super().__init__(reply.get("error", {}).get("message"))
        self.reply = reply


def _validate(body: dict, version: str | None) -> tuple[object, str, dict]:
    """Validate one JSON-RPC request; returns ``(request_id, method, params)``.

    Raises ``_Reject`` carrying the error reply for a malformed request. The
    protocol version is checked first, before any envelope field.
    """
    request_id = body.get("id") if isinstance(body, dict) else None

    if version != A2A_VERSION:
        raise _Reject(
            _error(
                request_id,
                VERSION_NOT_SUPPORTED,
                f"Unsupported A2A version {version!r}; expected {A2A_VERSION!r}",
            )
        )
    if not isinstance(body, dict):
        raise _Reject(_error(None, INVALID_REQUEST, "request must be a JSON object"))
    if body.get("jsonrpc") != "2.0":
        raise _Reject(_error(request_id, INVALID_REQUEST, "jsonrpc must be '2.0'"))
    method = body.get("method")
    if not isinstance(method, str):
        raise _Reject(_error(request_id, INVALID_REQUEST, "method must be a string"))
    params = body.get("params", {})
    if not isinstance(params, dict):
        raise _Reject(_error(request_id, INVALID_REQUEST, "params must be an object"))
    if "id" not in body:
        raise _Reject(_error(None, INVALID_REQUEST, "id is required"))
    return request_id, method, params


def handle_rpc(
    body: dict, dispatch: Callable[[str, dict], dict], *, version: str | None
) -> dict:
    """Validate one JSON-RPC request and run it through ``dispatch``."""
    try:
        request_id, method, params = _validate(body, version)
    except _Reject as reject:
        return reject.reply

    try:
        result = dispatch(method, params)
    except A2aError as exc:
        return _error(request_id, exc.code, exc.message)
    except Exception:
        logger.exception("A2A dispatch failed for method %s", method)
        return _error(request_id, INTERNAL, "Internal error")

    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _sse(payload: dict) -> str:
    """One SSE event carrying a JSON-RPC payload."""
    return f"data: {json.dumps(payload)}\n\n"


def _identified(chunk: str, request_id: object) -> str:
    """Stamp the request's JSON-RPC id onto one event_stream chunk.

    ``event_stream`` has no request context and renders every response with a
    null id; the request id is only known here. Keepalive comments carry no
    payload and pass through untouched.
    """
    if not chunk.startswith("data: "):
        return chunk
    payload = json.loads(chunk[len("data: "):])
    payload["id"] = request_id
    return _sse(payload)


def handle_rpc_stream(
    body: dict,
    dispatch: Callable[[str, dict], Iterator[str]],
    *,
    version: str | None,
) -> Iterator[str]:
    """Validate one JSON-RPC request and stream its SSE events.

    Mirrors ``handle_rpc``: a malformed request, an unknown method and a
    dispatch error each become one JSON-RPC error event. Every event from the
    dispatched stream is re-identified with the request's id, and an error
    raised while draining the stream is reported as one final error event.
    Closing the returned iterator (a client disconnect) closes the stream
    generator without touching the job.
    """
    try:
        request_id, method, params = _validate(body, version)
    except _Reject as reject:
        yield _sse(reject.reply)
        return

    try:
        chunks = dispatch(method, params)
    except A2aError as exc:
        yield _sse(_error(request_id, exc.code, exc.message))
        return
    except Exception:
        logger.exception("A2A stream dispatch failed for method %s", method)
        yield _sse(_error(request_id, INTERNAL, "Internal error"))
        return

    try:
        for chunk in chunks:
            yield _identified(chunk, request_id)
    except A2aError as exc:
        yield _sse(_error(request_id, exc.code, exc.message))
    except Exception:
        logger.exception("A2A stream failed for method %s", method)
        yield _sse(_error(request_id, INTERNAL, "Internal error"))


def client_identity(params: dict) -> str:
    """The client tag for an A2A request: ``a2a`` unless metadata names one.

    There is a single A2A bearer token, so the token itself cannot distinguish
    clients. A caller sharing the token may opt into its own identity with
    ``params.metadata.clientId`` (``[a-z0-9-]{1,32}``); it scopes send dedupe
    and the job origin (``a2a:<client>``). It is a label, not authentication.
    """
    metadata = params.get("metadata")
    if not isinstance(metadata, dict) or "clientId" not in metadata:
        return "a2a"
    client_id = metadata["clientId"]
    if not isinstance(client_id, str) or not _CLIENT_ID.fullmatch(client_id):
        raise A2aError(INVALID_PARAMS, "metadata.clientId must match [a-z0-9-]{1,32}")
    return client_id


def _message_text(message: dict, cfg: AppConfig) -> str:
    parts = message.get("parts")
    if not isinstance(parts, list) or not parts:
        raise A2aError(INVALID_PARAMS, "message.parts must be a non-empty list")
    texts: list[str] = []
    for part in parts:
        if not isinstance(part, dict):
            raise A2aError(INVALID_PARAMS, "each message part must be an object")
        if "text" not in part:
            raise A2aError(CONTENT_TYPE_NOT_SUPPORTED, "only text message parts are supported")
        if not isinstance(part["text"], str):
            raise A2aError(INVALID_PARAMS, "message part text must be a string")
        texts.append(part["text"])
    text = "\n".join(texts)
    if not text.strip():
        raise A2aError(INVALID_PARAMS, "message text is empty")
    limit = cfg.a2a.card.max_text_chars
    if len(text) > limit:
        raise A2aError(INVALID_PARAMS, f"message text exceeds {limit} characters")
    return text


def _parse_message(params: dict, cfg: AppConfig) -> tuple[str, str, dict]:
    """Validate the message envelope; returns ``(messageId, text, message)``."""
    message = params.get("message")
    if not isinstance(message, dict):
        raise A2aError(INVALID_PARAMS, "message must be an object")
    message_id = message.get("messageId")
    if not isinstance(message_id, str) or not message_id:
        raise A2aError(INVALID_PARAMS, "message.messageId must be a non-empty string")
    if message.get("role") != "user":
        raise A2aError(INVALID_PARAMS, "message.role must be 'user'")
    return message_id, _message_text(message, cfg), message


def _skill(message: dict, cfg: AppConfig) -> str:
    metadata = message.get("metadata")
    skill = metadata.get("skill") if isinstance(metadata, dict) else None
    if skill is None:
        skill = cfg.a2a.card.default_skill
    if not isinstance(skill, str) or skill not in cfg.a2a.card.exposed_skills:
        raise A2aError(INVALID_PARAMS, f"skill {skill!r} is not exposed")
    return skill


def _context_id(params: dict, message: dict, store: JobStore) -> str:
    """The thread for this message: a fresh one, or an existing thread's id.

    ``contextId`` is read from the message first (its A2A 1.0 home) and then
    from the params, so both spellings work; an existing id must name a thread
    that already has at least one job.
    """
    context_id = message.get("contextId")
    if context_id is None:
        context_id = params.get("contextId")
    if context_id is None:
        return f"a2a-{uuid.uuid4()}"
    if not isinstance(context_id, str) or store.latest_for_thread(context_id) is None:
        raise A2aError(INVALID_PARAMS, f"unknown contextId {context_id!r}")
    return context_id


def _task(job: Job) -> dict:
    return {"task": to_task(job)}


def _wait_for_release(store: JobStore, job: Job) -> Job:
    """Poll until the job reaches a state a waiting client is released on.

    Bounded: after ``_WAIT_TIMEOUT_SECONDS`` the latest snapshot is returned
    even if the job is still working, so a slow job never holds the request
    open indefinitely.
    """
    deadline = time.monotonic() + _WAIT_TIMEOUT_SECONDS
    current = store.get(job.id) or job
    while current.status not in _WAIT_STATES and time.monotonic() < deadline:
        time.sleep(_WAIT_POLL_SECONDS)
        current = store.get(job.id) or current
    return current


def _create_message_job(
    params: dict, *, store: JobStore, pool: WorkerPool, cfg: AppConfig, client: str
) -> Job:
    """Validate one message and create (or replay) its job, submitting new work.

    Dedupe is checked before the context-busy rule, so a client retrying a
    message while the first job still runs gets the original job back instead
    of a busy error. Shared by ``SendMessage`` and ``SendStreamingMessage``.
    """
    message_id, text, message = _parse_message(params, cfg)

    stored_id = store.a2a_message_job(client, message_id)
    if stored_id is not None:
        stored = store.get(stored_id)
        if stored is not None:
            return stored

    skill = _skill(message, cfg)
    context_id = _context_id(params, message, store)

    outcome, job = store.create_a2a_job(
        client=client,
        message_id=message_id,
        thread_id=context_id,
        agent=skill,
        prompt=text,
        origin=a2a_origin(client),
    )
    if outcome is A2aJobOutcome.busy:
        raise A2aError(INVALID_PARAMS, f"context {context_id} is busy")
    if outcome is A2aJobOutcome.duplicate:
        return job
    try:
        pool.submit(job)
    except Exception as exc:
        # The job row is committed: free the context instead of leaving it
        # busy forever for a job no worker will ever run.
        try:
            store.set_status(job.id, JobStatus.failed, error=f"submit failed: {exc}")
        except ValueError:
            logger.info("job %s changed state after a submit failure", job.id)
        raise
    return job


def send_message(
    params: dict, *, store: JobStore, pool: WorkerPool, cfg: AppConfig, client: str
) -> dict:
    """Accept one ``SendMessage``: create (or replay) a job, then wait or return.

    ``configuration.returnImmediately`` (default false) decides whether to wait
    for a released state, bounded by ``_WAIT_TIMEOUT_SECONDS``.
    """
    job = _create_message_job(params, store=store, pool=pool, cfg=cfg, client=client)
    configuration = params.get("configuration")
    if isinstance(configuration, dict) and configuration.get("returnImmediately") is True:
        return _task(store.get(job.id) or job)
    return _task(_wait_for_release(store, job))


def send_streaming_message(
    params: dict, *, store: JobStore, pool: WorkerPool, cfg: AppConfig, client: str
) -> Iterator[str]:
    """Accept one ``SendStreamingMessage`` and stream its task from seq 0.

    Creation rules are exactly ``SendMessage``'s; the reply is the SSE event
    stream (the task snapshot first, then every recorded event).
    """
    job = _create_message_job(params, store=store, pool=pool, cfg=cfg, client=client)
    return event_stream(store, job.id, client, 0)


def _owned_job(params: dict, store: JobStore, client: str) -> Job:
    """The task named by ``params.id`` when this client's origin owns it.

    A missing id, an unknown task, another client's task and a locally created
    job all raise the same ``TASK_NOT_FOUND``: the reply never distinguishes
    them, so it cannot be used to probe for tasks outside the client's origin.
    """
    task_id = params.get("id")
    if not isinstance(task_id, str) or not task_id:
        raise A2aError(TASK_NOT_FOUND, "Task not found")
    job = store.get(task_id)
    if job is None or job.origin != a2a_origin(client):
        raise A2aError(TASK_NOT_FOUND, "Task not found")
    return job


def get_task(params: dict, *, store: JobStore, client: str) -> dict:
    """``GetTask``: one task snapshot, scoped to the client's origin."""
    return _task(_owned_job(params, store, client))


def subscribe_to_task(params: dict, *, store: JobStore, client: str) -> Iterator[str]:
    """``SubscribeToTask``: tail one owned, non-terminal task.

    The client gets the current snapshot and then only events after it, so a
    resubscribe neither repeats history the snapshot already reflects nor
    skips anything (an event committed after the snapshot is still delivered).
    The snapshot is read once and handed to ``event_stream`` as its pre-read.
    A terminal task has nothing left to stream: the client should read it with
    ``GetTask`` instead.
    """
    job = _owned_job(params, store, client)
    if job.status in _TERMINAL:
        raise A2aError(
            UNSUPPORTED_OPERATION,
            f"Task {job.id} is already in a terminal state; use GetTask",
        )
    task, seq = snapshot(store, job.id, client)
    return event_stream(store, job.id, client, seq, pre_read=(task, seq))


def list_tasks(params: dict, *, store: JobStore, client: str) -> dict:
    """``ListTasks``: the client's tasks, newest first, one page at a time.

    ``pageSize`` defaults to 50 and is clamped to 100; ``pageToken`` is the id
    of the last task of the previous page (``nextPageToken`` is empty when
    there is no next page).
    """
    page_size = params.get("pageSize")
    if page_size is None:
        page_size = _DEFAULT_PAGE_SIZE
    if not isinstance(page_size, int) or isinstance(page_size, bool) or page_size < 1:
        raise A2aError(INVALID_PARAMS, "pageSize must be a positive integer")
    page_size = min(page_size, _MAX_PAGE_SIZE)
    page_token = params.get("pageToken")
    if page_token is not None and (not isinstance(page_token, str) or not page_token):
        raise A2aError(INVALID_PARAMS, "pageToken must be a non-empty string")
    try:
        jobs, next_token = store.list_page(
            origin=a2a_origin(client), page_size=page_size, after=page_token
        )
    except ValueError as exc:
        raise A2aError(INVALID_PARAMS, str(exc)) from exc
    return {"tasks": [to_task(job) for job in jobs], "nextPageToken": next_token or ""}


def cancel_task(params: dict, *, store: JobStore, pool: WorkerPool, client: str) -> dict:
    """``CancelTask``: cancel one of the client's own non-terminal tasks.

    Cancellation goes through the worker pool, so a parked approval is rejected
    and a running task stops at its next cancellation checkpoint. The task
    snapshot after the attempt is returned - a running job may still show
    ``TASK_STATE_WORKING`` until its worker notices.
    """
    job = _owned_job(params, store, client)
    if job.status in _TERMINAL:
        raise A2aError(
            TASK_NOT_CANCELABLE,
            f"Task {job.id} cannot be cancelled in state {job.status.value}",
        )
    if not pool.cancel(job.id):
        raise A2aError(TASK_NOT_CANCELABLE, f"Task {job.id} is no longer cancelable")
    return _task(store.get(job.id) or job)


def dispatch(
    method: str, params: dict, *, store: JobStore, pool: WorkerPool, cfg: AppConfig
) -> dict:
    """Route one A2A method; an unknown method is ``METHOD_NOT_FOUND``.

    The method is checked before the client identity, so a bad
    ``metadata.clientId`` never turns an unknown method into a params error.
    """
    if method not in _METHODS:
        raise A2aError(METHOD_NOT_FOUND, f"Method not found: {method}")
    client = client_identity(params)
    if method == "SendMessage":
        return send_message(params, store=store, pool=pool, cfg=cfg, client=client)
    if method == "GetTask":
        return get_task(params, store=store, client=client)
    if method == "ListTasks":
        return list_tasks(params, store=store, client=client)
    return cancel_task(params, store=store, pool=pool, client=client)


def dispatch_stream(
    method: str, params: dict, *, store: JobStore, pool: WorkerPool, cfg: AppConfig
) -> Iterator[str]:
    """Route one A2A streaming method to its SSE event iterator.

    Anything outside the streaming set is ``METHOD_NOT_FOUND`` - the
    non-streaming methods are served by ``dispatch`` on the plain route. The
    method is checked before the client identity, like ``dispatch``.
    """
    if method not in _STREAM_METHODS:
        raise A2aError(METHOD_NOT_FOUND, f"Method not found: {method}")
    client = client_identity(params)
    if method == "SendStreamingMessage":
        return send_streaming_message(params, store=store, pool=pool, cfg=cfg, client=client)
    return subscribe_to_task(params, store=store, client=client)
