"""Spend tools for agents: spend summary and recent spend entries."""

import json

from langchain_core.tools import tool

from .. import spend


@tool
def spend_summary() -> str:
    """Return today's and this month's model spend, budget and per-role totals as JSON."""
    return json.dumps(spend.summary(), sort_keys=True)


@tool
def spend_recent(limit: int = 20) -> str:
    """Return the most recent model spend entries as JSON (role, model, tokens, cost)."""
    clamped = max(1, min(int(limit), 50))
    summary = spend.summary()
    return json.dumps(summary["recent"][:clamped], sort_keys=True)
