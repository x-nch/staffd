"""A2A adapter: JSON-RPC envelope, A2A error codes and job-to-task mapping."""

from .errors import (
    CONTENT_TYPE_NOT_SUPPORTED,
    INTERNAL,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    PARSE_ERROR,
    PUSH_NOT_SUPPORTED,
    TASK_NOT_CANCELABLE,
    TASK_NOT_FOUND,
    UNSUPPORTED_OPERATION,
    VERSION_NOT_SUPPORTED,
    A2aError,
)
from .mapping import STATE, to_task
from .rpc import (
    A2A_VERSION,
    cancel_task,
    client_identity,
    dispatch,
    get_task,
    handle_rpc,
    list_tasks,
    send_message,
)

__all__ = [
    "A2A_VERSION",
    "CONTENT_TYPE_NOT_SUPPORTED",
    "INTERNAL",
    "INVALID_PARAMS",
    "INVALID_REQUEST",
    "METHOD_NOT_FOUND",
    "PARSE_ERROR",
    "PUSH_NOT_SUPPORTED",
    "STATE",
    "TASK_NOT_CANCELABLE",
    "TASK_NOT_FOUND",
    "UNSUPPORTED_OPERATION",
    "VERSION_NOT_SUPPORTED",
    "A2aError",
    "cancel_task",
    "client_identity",
    "dispatch",
    "get_task",
    "handle_rpc",
    "list_tasks",
    "send_message",
    "to_task",
]
