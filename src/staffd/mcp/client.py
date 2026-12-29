import json
import os
import subprocess
import threading
from collections.abc import Iterable, Mapping
from queue import Empty, Queue

PROTOCOL_VERSION = "2025-03-26"

# Variables an MCP server may inherit from staffd's environment.
#
# staffd runs with secrets exported from ~/.xnch/config/env/secrets.env
# (TELEGRAM_*, API tokens, OAuth keys, ...). MCP servers are third-party
# `uvx`/`npx` processes, so they never inherit os.environ wholesale: only the
# operational variables needed to start (find the interpreter, caches, temp
# dirs, certificates, locale) are passed through, plus whatever mcp.yaml
# declares under the server's `env` (or adds to `env_allowlist`).
DEFAULT_ENV_ALLOWLIST: tuple[str, ...] = (
    "PATH",
    "HOME",
    "TMPDIR",
    "TMP",
    "TEMP",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "USER",
    "LOGNAME",
    "SHELL",
    "TERM",
    "XDG_CACHE_HOME",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "NODE_EXTRA_CA_CERTS",
    "SYSTEMROOT",
    "COMSPEC",
    "PATHEXT",
    "USERPROFILE",
    "APPDATA",
    "LOCALAPPDATA",
)


class McpError(RuntimeError):
    """Raised when an MCP server returns an error, dies, or stops responding."""


def build_child_env(
    env: Mapping[str, str] | None = None,
    env_allowlist: Iterable[str] | None = None,
    base_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build the environment for one MCP server process.

    Only variables named in the allowlist (``DEFAULT_ENV_ALLOWLIST`` when
    ``env_allowlist`` is None) are inherited from ``base_env`` (default
    ``os.environ``). The server's own ``env`` from mcp.yaml is layered on top
    and may set anything the operator listed there.
    """
    source = os.environ if base_env is None else base_env
    allowed = set(DEFAULT_ENV_ALLOWLIST if env_allowlist is None else env_allowlist)
    child = {key: value for key, value in source.items() if key in allowed}
    if env:
        child.update(env)
    return child


class McpClient:
    """Minimal MCP client speaking newline-delimited JSON-RPC 2.0 over stdio."""

    def __init__(
        self,
        command: list[str],
        env: dict[str, str] | None = None,
        timeout: float = 10.0,
        env_allowlist: Iterable[str] | None = None,
    ) -> None:
        self.command = command
        self.env = env
        self.timeout = timeout
        self.env_allowlist = env_allowlist
        self._proc: subprocess.Popen[str] | None = None
        self._lines: Queue[str | None] = Queue()
        self._reader: threading.Thread | None = None
        self._next_id = 0
        # One lock guards the whole send-then-read exchange (and id allocation):
        # the client is shared across worker threads, and interleaved writes or
        # unlocked id increments would cross responses between callers.
        self._lock = threading.Lock()

    def start(self) -> None:
        if self._proc is not None:
            return
        self._lines = Queue()
        env = build_child_env(self.env, self.env_allowlist)
        self._proc = subprocess.Popen(
            self.command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=env,
        )
        self._reader = threading.Thread(target=self._read_lines, daemon=True)
        self._reader.start()
        try:
            self._request(
                "initialize",
                {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "staffd", "version": "0.1.0"},
                },
            )
            self._notify("notifications/initialized")
        except McpError:
            self.stop()
            raise

    def list_tools(self) -> list[dict]:
        return self._request("tools/list").get("tools", [])

    def call_tool(self, name: str, arguments: dict) -> str:
        result = self._request("tools/call", {"name": name, "arguments": arguments})
        return "".join(
            item.get("text", "")
            for item in result.get("content", [])
            if item.get("type") == "text"
        )

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        if proc.stdin is not None:
            try:
                proc.stdin.close()
            except OSError:
                pass
        proc.terminate()
        try:
            proc.wait(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.wait(timeout=self.timeout)
            except subprocess.TimeoutExpired:
                pass
        if self._reader is not None:
            self._reader.join(timeout=self.timeout)
            self._reader = None
        if proc.stdout is not None:
            proc.stdout.close()

    def _request(self, method: str, params: dict | None = None) -> dict:
        with self._lock:
            self._next_id += 1
            request_id = self._next_id
            payload: dict = {"jsonrpc": "2.0", "id": request_id, "method": method}
            if params is not None:
                payload["params"] = params
            self._send(payload)
            while True:
                message = self._read_message()
                if message.get("id") != request_id:
                    continue
                if "error" in message:
                    error = message["error"]
                    detail = (
                        error.get("message", error) if isinstance(error, dict) else error
                    )
                    raise McpError(f"{method} failed: {detail}")
                return message.get("result", {})

    def _notify(self, method: str, params: dict | None = None) -> None:
        payload: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        with self._lock:
            self._send(payload)

    def _send(self, payload: dict) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise McpError("MCP client is not started")
        try:
            proc.stdin.write(json.dumps(payload) + "\n")
            proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as exc:
            raise McpError(f"MCP server is unavailable: {exc}") from exc

    def _read_message(self) -> dict:
        while True:
            try:
                line = self._lines.get(timeout=self.timeout)
            except Empty:
                raise McpError(
                    f"timed out after {self.timeout}s waiting for MCP server"
                ) from None
            if line is None:
                raise McpError("MCP server exited")
            line = line.strip()
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                raise McpError(f"malformed line from MCP server: {line[:200]!r}") from None
            if not isinstance(data, dict):
                raise McpError(f"non-object JSON from MCP server: {line[:200]!r}")
            return data

    def _read_lines(self) -> None:
        lines = self._lines
        proc = self._proc
        try:
            if proc is not None and proc.stdout is not None:
                for line in proc.stdout:
                    lines.put(line)
        except (OSError, ValueError):
            pass
        finally:
            lines.put(None)
