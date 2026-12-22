#!/usr/bin/env python3
"""Live A2A smoke client for staffd - standard library only.

Sends one ``SendMessage`` to ``/a2a``, then polls ``GetTask`` until the task
reaches a state that will not change by itself, and prints the final task JSON.

The bearer token is read from ``STAFFD_A2A_TOKEN`` only. It is never accepted
as a command-line argument, so it never appears in the process list (``ps``) or
in this script's output. An inline ``VAR=... command`` assignment is still
recorded by your shell history, so export the token or load it from a secret
store if that matters.

Usage:
    STAFFD_A2A_TOKEN=... python scripts/a2a_smoke.py "Summarize what staffd can do."
    STAFFD_A2A_TOKEN=... python scripts/a2a_smoke.py --base-url http://127.0.0.1:4700 \\
        --skill reviewer --timeout 60 "Review the last diff."

Exit codes: 0 when the task reaches a stable state, 1 on an RPC/HTTP error,
2 when polling times out.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

A2A_VERSION = "1.0"
TOKEN_ENV = "STAFFD_A2A_TOKEN"

# States the poller stops on: nothing more happens without a human or a retry.
RELEASED_STATES = frozenset(
    {
        "TASK_STATE_AUTH_REQUIRED",
        "TASK_STATE_COMPLETED",
        "TASK_STATE_FAILED",
        "TASK_STATE_CANCELED",
    }
)


class RpcError(Exception):
    """A JSON-RPC error returned by the server."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


class Smoke:
    def __init__(self, base_url: str, token: str) -> None:
        self.url = base_url.rstrip("/") + "/a2a"
        self.token = token
        self._id = 0

    def call(self, method: str, params: dict) -> dict:
        self._id += 1
        body = json.dumps(
            {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
        ).encode()
        request = urllib.request.Request(
            self.url,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "A2A-Version": A2A_VERSION,
                "Authorization": f"Bearer {self.token}",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                payload = json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace").strip()
            hint = ""
            if exc.code == 401:
                hint = f" (check {TOKEN_ENV})"
            raise SystemExit(f"HTTP {exc.code} from {self.url}{hint}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise SystemExit(f"cannot reach {self.url}: {exc.reason}") from exc

        if "error" in payload:
            error = payload["error"]
            raise RpcError(error.get("code", 0), error.get("message", "unknown error"))
        return payload["result"]


def _state(task: dict) -> str:
    return (task.get("status") or {}).get("state", "")


def _positive(value: str) -> float:
    number = float(value)
    if number <= 0:
        raise argparse.ArgumentTypeError(f"must be greater than 0, got {value}")
    return number


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Send one A2A message to staffd, poll the task and print it.",
        epilog=f"The token is read from ${TOKEN_ENV} - never from an argument.",
    )
    parser.add_argument(
        "message", nargs="?", default="Summarize what staffd can do.", help="message text"
    )
    parser.add_argument(
        "--base-url",
        default=os.environ.get("STAFFD_URL", "http://127.0.0.1:4700"),
        help="staffd root URL (default: $STAFFD_URL or http://127.0.0.1:4700)",
    )
    parser.add_argument("--skill", help="staff skill to route to (server default if omitted)")
    parser.add_argument(
        "--client-id",
        help="optional client label, [a-z0-9-]{1,32} (scopes dedupe and task visibility)",
    )
    parser.add_argument(
        "--timeout", type=_positive, default=120.0, help="poll timeout seconds"
    )
    parser.add_argument(
        "--interval", type=_positive, default=1.0, help="poll interval seconds"
    )
    args = parser.parse_args(argv)

    token = os.environ.get(TOKEN_ENV)
    if not token:
        parser.error(f"{TOKEN_ENV} is not set")

    smoke = Smoke(args.base_url, token)

    message: dict = {
        "messageId": str(uuid.uuid4()),
        "role": "user",
        "parts": [{"text": args.message}],
    }
    if args.skill:
        message["metadata"] = {"skill": args.skill}
    params: dict = {"message": message, "configuration": {"returnImmediately": True}}
    if args.client_id:
        params["metadata"] = {"clientId": args.client_id}

    task = smoke.call("SendMessage", params)["task"]
    task_id = task["id"]
    print(f"task {task_id}: {_state(task)}", file=sys.stderr)

    # GetTask is scoped by the same client label, so it must be sent again:
    # without it the task was created under a2a:<id> but polled as a2a.
    get_params: dict = {"id": task_id}
    if args.client_id:
        get_params["metadata"] = {"clientId": args.client_id}

    deadline = time.monotonic() + args.timeout
    while _state(task) not in RELEASED_STATES:
        if time.monotonic() >= deadline:
            print(json.dumps(task, indent=2))
            print(f"timed out after {args.timeout:g}s waiting for task {task_id}", file=sys.stderr)
            return 2
        time.sleep(args.interval)
        task = smoke.call("GetTask", get_params)["task"]
        print(f"task {task_id}: {_state(task)}", file=sys.stderr)

    print(json.dumps(task, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except RpcError as exc:
        raise SystemExit(f"A2A error {exc.code}: {exc.message}")
