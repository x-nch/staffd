import subprocess

import pytest

from staffd.tools.opencode_dispatch import (
    OpencodeDenied,
    configure_opencode,
    opencode_dispatch_tool,
)


def _runner(calls, out="opencode says hi", rc=0):
    def run(argv, timeout):
        calls.append((argv, timeout))
        return subprocess.CompletedProcess(argv, rc, stdout=out, stderr="")
    return run


def test_allowlisted_agent_runs():
    configure_opencode(["night-shift"])
    calls = []
    tool = opencode_dispatch_tool(runner=_runner(calls))
    out = tool.invoke({"agent": "night-shift", "prompt": "do the thing"})
    assert out == "opencode says hi"
    argv = calls[0][0]
    assert argv[-2:] == ["do the thing", ] or "do the thing" in argv
    assert "night-shift" in argv


def test_unlisted_agent_denied():
    configure_opencode(["night-shift"])
    calls = []
    tool = opencode_dispatch_tool(runner=_runner(calls))
    with pytest.raises(OpencodeDenied):
        tool.invoke({"agent": "chief-of-staff", "prompt": "x"})
    assert calls == []


def test_nonzero_exit_is_reported_not_raised():
    configure_opencode(["night-shift"])
    tool = opencode_dispatch_tool(runner=_runner([], out="boom", rc=1))
    out = tool.invoke({"agent": "night-shift", "prompt": "x"})
    assert "exit 1" in out and "boom" in out


def test_output_is_capped():
    configure_opencode(["night-shift"])
    tool = opencode_dispatch_tool(runner=_runner([], out="x" * 20000), max_output=100)
    out = tool.invoke({"agent": "night-shift", "prompt": "x"})
    assert len(out) <= 120 and "[truncated]" in out
