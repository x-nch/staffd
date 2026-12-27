"""Spend agent tools: JSON output from the spend ledger and safe reset behavior."""

import json

from staffd import spend
from staffd.config import BudgetConfig
from staffd.tools.spend import spend_recent, spend_summary


def test_spend_tools_return_json_from_ledger(tmp_path):
    spend.configure(tmp_path / "spend.db", BudgetConfig())
    spend.record_call(
        role="supervisor",
        provider="llm-stack",
        model="ornith",
        input_tokens=100,
        output_tokens=50,
    )

    summary = spend.summary()
    summary_out = json.loads(spend_summary.invoke({}))
    assert summary_out == summary
    assert summary_out["recent"][0]["role"] == "supervisor"
    assert summary_out["recent"][0]["model"] == "ornith"

    recent_out = json.loads(spend_recent.invoke({"limit": 1}))
    assert recent_out == summary["recent"][:1]
    assert len(recent_out) == 1


def test_spend_recent_clamps_limit(tmp_path):
    spend.configure(tmp_path / "spend.db", BudgetConfig())
    for i in range(3):
        spend.record_call(
            role="supervisor",
            provider="llm-stack",
            model=f"m{i}",
            input_tokens=10,
            output_tokens=5,
        )

    assert len(json.loads(spend_recent.invoke({"limit": 0}))) == 1
    assert len(json.loads(spend_recent.invoke({"limit": 999}))) == 3


def test_spend_tools_after_reset_return_valid_json(tmp_path):
    spend.configure(tmp_path / "spend.db", BudgetConfig())
    spend.record_call(
        role="supervisor",
        provider="llm-stack",
        model="ornith",
        input_tokens=10,
        output_tokens=5,
    )
    spend.reset()

    summary_out = json.loads(spend_summary.invoke({}))
    assert summary_out["today_usd"] == 0.0
    assert summary_out["month_usd"] == 0.0
    assert summary_out["by_role_today"] == {}
    assert summary_out["recent"] == []
    assert json.loads(spend_recent.invoke({"limit": 5})) == []
