"""Dispatch a prompt to an allow-listed opencode agent on this Mac.

The binary and the argument shape are fixed; the model only supplies an
agent name (checked against the operator allow-list) and the prompt. No
shell is involved.
"""

import subprocess
from collections.abc import Callable, Iterable

from langchain_core.tools import BaseTool, tool

from .. import spend

OPENCODE_BIN = "/Users/xnch/.opencode/bin/opencode"
DEFAULT_TIMEOUT_S = 300.0
MAX_OUTPUT = 8000

Runner = Callable[[list[str], float], subprocess.CompletedProcess]


class OpencodeDenied(Exception):
    pass


_agents: frozenset[str] = frozenset()


def configure_opencode(agents: Iterable[str]) -> None:
    global _agents
    _agents = frozenset(agents)


def _default_runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)


def opencode_dispatch_tool(
    runner: Runner | None = None,
    timeout: float = DEFAULT_TIMEOUT_S,
    max_output: int = MAX_OUTPUT,
    allowed_agents: Iterable[str] | None = None,
    spend_role: str | None = None,
    model: str = "opencode/builder",
    price_in_per_m: float = 0.0,
    price_out_per_m: float = 0.0,
) -> BaseTool:
    run = runner or _default_runner
    restriction: frozenset[str] | None = (
        frozenset(allowed_agents) if allowed_agents is not None else None
    )

    @tool
    def opencode_dispatch(agent: str, prompt: str) -> str:
        """Run one allow-listed opencode agent on this Mac and return its output."""
        effective = _agents if restriction is None else _agents & restriction
        if agent not in effective:
            available = ", ".join(sorted(effective)) or "none"
            raise OpencodeDenied(
                f"opencode agent {agent!r} is not allow-listed (available: {available})"
            )
        if not prompt.strip():
            raise OpencodeDenied("prompt must be non-empty")
        budget_role = spend_role or f"opencode:{agent}"
        spend.check_budget(budget_role)
        argv = [OPENCODE_BIN, "run", "--agent", agent, prompt]
        try:
            proc = run(argv, timeout)
        except subprocess.TimeoutExpired:
            return f"timeout after {timeout}s running opencode agent {agent}"
        text = (proc.stdout + proc.stderr).strip()
        output_chars = len(text)
        spend.record_call(
            role=spend_role or f"opencode:{agent}",
            provider="opencode",
            model=model,
            input_chars=len(agent) + len(prompt),
            output_chars=output_chars,
            price_in_per_m=price_in_per_m,
            price_out_per_m=price_out_per_m,
        )
        if proc.returncode != 0:
            text = f"exit {proc.returncode}\n{text}"
        if len(text) > max_output:
            marker = "[truncated]"
            text = text[: max(0, max_output - len(marker))] + marker
        return text

    return opencode_dispatch


opencode_dispatch = opencode_dispatch_tool()
