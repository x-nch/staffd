"""CRM tools: companies, contacts, deals, activities, signals."""

import json
from pathlib import Path

from langchain_core.tools import tool

from ..crm import CrmStore

_store: CrmStore | None = None


def configure_crm(db_path: Path) -> None:
    global _store
    _store = CrmStore(Path(db_path))


def _get_store() -> CrmStore:
    if _store is None:
        raise RuntimeError("crm not configured")
    return _store


@tool
def crm_create_company(name: str, domain: str = "", notes: str = "") -> str:
    """Create a company; returns the company row as JSON."""
    return json.dumps(
        _get_store().create_company(name=name, domain=domain, notes=notes), sort_keys=True
    )


@tool
def crm_list_companies() -> str:
    """List all companies as JSON."""
    return json.dumps(_get_store().list_companies(), sort_keys=True)


@tool
def crm_create_contact(
    name: str, email: str = "", company_id: str | None = None, title: str = ""
) -> str:
    """Create a contact; returns the contact row as JSON."""
    return json.dumps(
        _get_store().create_contact(
            name=name, email=email, company_id=company_id, title=title
        ),
        sort_keys=True,
    )


@tool
def crm_create_deal(
    title: str,
    company_id: str | None = None,
    contact_id: str | None = None,
    stage: str = "new",
    value_usd: float = 0.0,
    notes: str = "",
) -> str:
    """Create a deal; returns the deal row as JSON."""
    return json.dumps(
        _get_store().create_deal(
            title=title,
            company_id=company_id,
            contact_id=contact_id,
            stage=stage,
            value_usd=value_usd,
            notes=notes,
        ),
        sort_keys=True,
    )


@tool
def crm_get_deal(deal_id: str) -> str:
    """Get one deal by id; returns the deal row as JSON, or {"error": "deal not found"}."""
    deal = _get_store().get_deal(deal_id)
    if deal is None:
        return json.dumps({"error": "deal not found"}, sort_keys=True)
    return json.dumps(deal, sort_keys=True)


@tool
def crm_list_deals(status: str | None = None, stage: str | None = None) -> str:
    """List deals, optionally filtered by status/stage, as JSON."""
    return json.dumps(_get_store().list_deals(status=status, stage=stage), sort_keys=True)


@tool
def crm_update_deal(
    deal_id: str,
    stage: str | None = None,
    status: str | None = None,
    value_usd: float | None = None,
    notes: str | None = None,
) -> str:
    """Update a deal; returns the updated deal as JSON, or {"error": "deal not found"}."""
    deal = _get_store().update_deal(
        deal_id, stage=stage, status=status, value_usd=value_usd, notes=notes
    )
    if deal is None:
        return json.dumps({"error": "deal not found"}, sort_keys=True)
    return json.dumps(deal, sort_keys=True)


@tool
def crm_log_activity(kind: str, summary: str, deal_id: str | None = None) -> str:
    """Log an activity; returns the activity row as JSON."""
    return json.dumps(
        _get_store().log_activity(kind=kind, summary=summary, deal_id=deal_id),
        sort_keys=True,
    )


@tool
def crm_list_activities(deal_id: str | None = None) -> str:
    """List activities for a deal (newest first) as JSON."""
    return json.dumps(_get_store().list_activities(deal_id=deal_id), sort_keys=True)


@tool
def crm_add_signal(
    kind: str,
    detail: str,
    source: str = "",
    company_id: str | None = None,
    deal_id: str | None = None,
) -> str:
    """Add a signal; returns the signal row as JSON."""
    return json.dumps(
        _get_store().add_signal(
            kind=kind, detail=detail, source=source,
            company_id=company_id, deal_id=deal_id,
        ),
        sort_keys=True,
    )
