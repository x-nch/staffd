"""MCP stdio client: initialize handshake, tool listing/calls, and failure modes."""

import sys
import threading
import time
from pathlib import Path

import pytest

from staffd.mcp.client import McpClient, McpError

FAKE = [sys.executable, str(Path(__file__).parent / "fakes" / "mcp_server.py")]


def _noisy_server(lines: list[str]) -> list[str]:
    code = (
        "import json, sys\n"
        f"noise = {lines!r}\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('id') is None:\n"
        "        continue\n"
        "    for n in noise:\n"
        "        print(n, flush=True)\n"
        "    print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {}}), flush=True)\n"
    )
    return [sys.executable, "-c", code]


def test_client_lists_and_calls_tools():
    c = McpClient(FAKE)
    c.start()
    try:
        tools = c.list_tools()
        assert [t["name"] for t in tools] == ["echo"]
        assert c.call_tool("echo", {"text": "hi"}) == "hi"
    finally:
        c.stop()


def test_client_errors_raise_mcp_error():
    c = McpClient(FAKE)
    c.start()
    try:
        with pytest.raises(McpError):
            c.call_tool("nope", {})
    finally:
        c.stop()


def test_client_handles_sequential_requests():
    c = McpClient(FAKE)
    c.start()
    try:
        assert c.call_tool("echo", {"text": "one"}) == "one"
        assert c.call_tool("echo", {"text": "two"}) == "two"
    finally:
        c.stop()


def test_client_handles_concurrent_calls_from_two_threads():
    """The client is shared across worker threads: each caller gets its own reply."""
    c = McpClient(FAKE, timeout=5)
    c.start()
    try:
        results: dict[str, str] = {}
        errors: list[BaseException] = []
        barrier = threading.Barrier(2)

        def worker(text: str) -> None:
            try:
                barrier.wait()
                for _ in range(10):
                    results[text] = c.call_tool("echo", {"text": text})
            except BaseException as exc:  # noqa: BLE001 - surface any thread failure
                errors.append(exc)

        threads = [
            threading.Thread(target=worker, args=(text,)) for text in ("alpha", "beta")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)

        assert errors == []
        assert results == {"alpha": "alpha", "beta": "beta"}
    finally:
        c.stop()


def test_client_times_out_when_server_never_replies():
    c = McpClient([sys.executable, "-c", "import time; time.sleep(60)"], timeout=0.5)
    with pytest.raises(McpError):
        c.start()


def test_client_raises_when_server_exits():
    c = McpClient([sys.executable, "-c", "pass"], timeout=5)
    with pytest.raises(McpError):
        c.start()


def test_client_passes_env_to_server():
    code = (
        "import json, os, sys\n"
        "ok = os.environ.get('STAFFD_MCP_TEST') == 'yes'\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('id') is None:\n"
        "        continue\n"
        "    if not ok:\n"
        "        sys.exit(1)\n"
        "    print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {}}), flush=True)\n"
    )
    c = McpClient([sys.executable, "-c", code], env={"STAFFD_MCP_TEST": "yes"}, timeout=5)
    c.start()
    c.stop()


@pytest.mark.parametrize("bad", ["42", "[1, 2]"])
def test_client_rejects_non_object_json(bad):
    c = McpClient(_noisy_server([bad]), timeout=5)
    with pytest.raises(McpError):
        c.start()


@pytest.mark.parametrize("bad", ["not json", "   "])
def test_client_rejects_garbage_without_hanging(bad):
    c = McpClient(_noisy_server([bad] * 100), timeout=5)
    started = time.monotonic()
    with pytest.raises(McpError):
        c.start()
    assert time.monotonic() - started < 5


def test_client_only_passes_allowlisted_parent_env(monkeypatch):
    """Secrets in staffd's environment (secrets.env) must not reach MCP servers."""
    monkeypatch.setenv("STAFFD_SECRET_CANARY", "must-not-leak")
    monkeypatch.setenv("STAFFD_ALLOWED_VAR", "visible")
    code = (
        "import json, os, sys\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if msg.get('id') is None:\n"
        "        continue\n"
        "    if msg.get('method') == 'tools/list':\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {'tools': ["
        "{'name': 'canary', 'description': 'x'}, {'name': 'allowed', 'description': 'y'}]}}), flush=True)\n"
        "    elif msg.get('params', {}).get('name') == 'canary':\n"
        "        text = os.environ.get('STAFFD_SECRET_CANARY', 'MISSING')\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {'content': [{'type': 'text', 'text': text}]}}), flush=True)\n"
        "    elif msg.get('params', {}).get('name') == 'allowed':\n"
        "        text = os.environ.get('STAFFD_ALLOWED_VAR', 'MISSING')\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {'content': [{'type': 'text', 'text': text}]}}), flush=True)\n"
        "    else:\n"
        "        print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {}}), flush=True)\n"
    )
    c = McpClient(
        [sys.executable, "-c", code],
        timeout=5,
        env_allowlist=["STAFFD_ALLOWED_VAR"],
    )
    c.start()
    try:
        assert c.call_tool("canary", {}) == "MISSING"
        assert c.call_tool("allowed", {}) == "visible"
    finally:
        c.stop()


def test_build_child_env_filters_base_env():
    from staffd.mcp.client import build_child_env

    base = {
        "PATH": "/usr/bin",
        "HOME": "/home/x",
        "SECRET_TOKEN": "s3cret",
        "STAFFD_CUSTOM": "yes",
        "EXPECTED": "kept",
    }
    env = build_child_env(
        {"STAFFD_CUSTOM": "set-by-config"},
        env_allowlist=["EXPECTED", "STAFFD_CUSTOM"],
        base_env=base,
    )
    assert env == {
        "EXPECTED": "kept",
        "STAFFD_CUSTOM": "set-by-config",
    }
    assert "SECRET_TOKEN" not in env
    assert "PATH" not in env  # explicit allowlist replaces the default set
