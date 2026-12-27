import subprocess

import pytest

from staffd.config import BudgetConfig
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


def test_allowed_agents_restricts_global_allowlist():
    configure_opencode(["chief-of-staff", "builder"])
    calls = []
    tool = opencode_dispatch_tool(runner=_runner(calls), allowed_agents=["builder"])
    assert tool.invoke({"agent": "builder", "prompt": "do it"}) == "opencode says hi"
    assert len(calls) == 1
    with pytest.raises(OpencodeDenied) as info:
        tool.invoke({"agent": "chief-of-staff", "prompt": "x"})
    assert "not allow-listed" in str(info.value)
    assert "available: builder" in str(info.value)
    assert len(calls) == 1


def test_allowed_agents_cannot_widen_global_allowlist():
    configure_opencode(["chief-of-staff"])
    calls = []
    tool = opencode_dispatch_tool(runner=_runner(calls), allowed_agents=["builder"])
    with pytest.raises(OpencodeDenied) as info:
        tool.invoke({"agent": "builder", "prompt": "x"})
    assert "not allow-listed" in str(info.value)
    assert "available: none" in str(info.value)
    assert calls == []


def test_without_restriction_global_allowlist_is_unchanged():
    configure_opencode(["chief-of-staff", "builder"])
    calls = []
    tool = opencode_dispatch_tool(runner=_runner(calls))
    assert tool.invoke({"agent": "chief-of-staff", "prompt": "x"}) == "opencode says hi"
    assert len(calls) == 1


# ---- new spend recording tests ----

def test_opencode_dispatch_records_spend(tmp_path):
    """Spend is recorded with the given role, model, and char-based token estimate."""
    from staffd import spend as spend_mod

    spend_mod.configure(tmp_path / "spend.db", BudgetConfig())
    calls = []
    tool = opencode_dispatch_tool(
        runner=_runner(calls),
        spend_role="frontend",
        model="opencode/model-x",
    )
    out = tool.invoke({"agent": "builder", "prompt": "do it"})
    assert out == "opencode says hi"
    summary = spend_mod.summary()
    recent = summary["recent"]
    assert len(recent) >= 1
    rec = recent[0]
    assert rec["role"] == "frontend"
    assert rec["provider"] == "opencode"
    assert rec["model"] == "opencode/model-x"
    # input_tokens = (len("builder") + len("do it") + 3) // 4
    expected_in_tok = (len("builder") + len("do it") + 3) // 4
    assert rec["input_tokens"] == expected_in_tok, f"got {rec['input_tokens']}"
    # output_tokens = (len("opencode says hi") + 3) // 4
    expected_out_tok = (len("opencode says hi") + 3) // 4
    assert rec["output_tokens"] == expected_out_tok, f"got {rec['output_tokens']}"
    assert rec["cost_usd"] == 0.0


def test_opencode_dispatch_records_default_role(tmp_path):
    """Without spend_role, role defaults to 'opencode:builder'."""
    from staffd import spend as spend_mod

    spend_mod.configure(tmp_path / "spend.db", BudgetConfig())
    calls = []
    tool = opencode_dispatch_tool(
        runner=_runner(calls),
        model="opencode/model-y",
    )
    out = tool.invoke({"agent": "builder", "prompt": "do it"})
    assert out == "opencode says hi"
    summary = spend_mod.summary()
    recent = summary["recent"]
    assert len(recent) >= 1
    rec = recent[0]
    assert rec["role"] == "opencode:builder"


def test_opencode_dispatch_records_cost_with_prices(tmp_path):
    """Price-in and price-out per-million affect cost_usd."""
    from staffd import spend as spend_mod
    from staffd.spend import BudgetConfig

    spend_mod.configure(tmp_path / "spend.db", BudgetConfig())
    calls = []
    tool = opencode_dispatch_tool(
        runner=_runner(calls),
        model="opencode/model-z",
        price_in_per_m=100.0,
        price_out_per_m=200.0,
    )
    out = tool.invoke({"agent": "builder", "prompt": "do it"})
    assert out == "opencode says hi"
    summary = spend_mod.summary()
    recent = summary["recent"]
    assert len(recent) >= 1
    rec = recent[0]
    # input_chars = len("builder") + len("do it") = 7 + 5 = 12
    # output "opencode says hi" = 16 chars
    in_tok = (12 + 3) // 4   # = 3
    out_tok = (16 + 3) // 4  # = 5
    expected_cost = in_tok / 1_000_000 * 100.0 + out_tok / 1_000_000 * 200.0
    assert rec["cost_usd"] > 0
    assert abs(rec["cost_usd"] - expected_cost) < 1e-6


def test_opencode_dispatch_respects_budget(tmp_path):
    """Budget cap is enforced: calling beyond daily cap raises BudgetExceeded."""
    from staffd import spend as spend_mod
    from staffd.spend import BudgetConfig, BudgetExceeded

    spend_mod.configure(tmp_path / "spend.db", BudgetConfig(daily_usd=0.0000001))
    # Pre-populate today's spend to exceed the tiny daily cap
    spend_mod.record_call(
        role="opencode:builder",
        provider="opencode",
        model="opencode/model-x",
        input_chars=12,
        output_chars=16,
        price_in_per_m=1.0,
        price_out_per_m=1.0,
    )
    calls = []

    def run_that_raises(argv, timeout):
        calls.append((argv, timeout))
        raise subprocess.TimeoutExpired(argv, timeout)

    tool = opencode_dispatch_tool(
        runner=run_that_raises,
        model="opencode/model-x",
        price_in_per_m=1.0,
        price_out_per_m=1.0,
    )
    with pytest.raises(BudgetExceeded):
        tool.invoke({"agent": "builder", "prompt": "do it"})
    # The runner should NOT have been called since budget was exceeded first
    assert len(calls) == 0


def test_opencode_dispatch_does_not_record_on_timeout(tmp_path):
    """Timeout does not record a spend row."""
    from staffd import spend as spend_mod
    import subprocess as _submod

    spend_mod.configure(tmp_path / "spend.db", BudgetConfig())
    calls = []

    def run_that_times_out(argv, timeout):
        raise _submod.TimeoutExpired(argv, timeout)

    tool = opencode_dispatch_tool(
        runner=run_that_times_out,
        model="opencode/model-x",
    )
    result = tool.invoke({"agent": "builder", "prompt": "do it"})
    assert result.startswith("timeout after")
    # Spend should not have recorded because TimeoutExpired was raised before record_call
    summary = spend_mod.summary()
    assert summary["recent"] == []
