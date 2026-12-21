"""Minimal MCP stdio server for client tests: one JSON object per line on stdin/stdout."""

import json
import sys

PROTOCOL_VERSION = "2025-03-26"

ECHO_TOOL = {
    "name": "echo",
    "description": "Echo the given text back",
    "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}},
}


def _send(payload: dict) -> None:
    print(json.dumps(payload), flush=True)


def _reply(request_id: int, result: dict) -> None:
    _send({"jsonrpc": "2.0", "id": request_id, "result": result})


def _error(request_id: int, code: int, message: str) -> None:
    _send({"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}})


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        method = message.get("method")
        request_id = message.get("id")
        if request_id is None:
            continue
        if method == "initialize":
            params = message.get("params", {})
            _reply(
                request_id,
                {
                    "protocolVersion": params.get("protocolVersion", PROTOCOL_VERSION),
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "fake-mcp", "version": "0.1.0"},
                },
            )
        elif method == "tools/list":
            _reply(request_id, {"tools": [ECHO_TOOL]})
        elif method == "tools/call":
            params = message.get("params", {})
            if params.get("name") != "echo":
                _error(request_id, -32602, f"unknown tool: {params.get('name')}")
                continue
            text = params.get("arguments", {}).get("text", "")
            _reply(request_id, {"content": [{"type": "text", "text": text}]})
        else:
            _error(request_id, -32601, f"method not found: {method}")


if __name__ == "__main__":
    main()
