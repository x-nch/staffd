"""Read-only customer usage tool backed by the chief-of-staff state file."""

import json
import logging
import os
from pathlib import Path

from langchain_core.tools import tool

logger = logging.getLogger(__name__)

CUSTOMER_USAGE_PATH = Path.home() / ".xnch/chief-of-staff/state/customer_usage.json"


def _usage_path() -> Path:
    override = os.environ.get("STAFFD_CUSTOMER_USAGE_PATH")
    return Path(override) if override else CUSTOMER_USAGE_PATH


@tool
def customer_usage(company_id: str | None = None) -> str:
    """Read customer usage records as JSON; missing file returns an empty customers list with a note."""
    path = _usage_path()
    try:
        if not path.is_file():
            return json.dumps(
                {"customers": [], "note": "customer_usage.json not found"},
                sort_keys=True,
            )
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("cannot read customer usage file %s: %s", path, exc)
        return json.dumps(
            {"customers": [], "note": "customer_usage.json not found"},
            sort_keys=True,
        )
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return json.dumps(
            {"customers": [], "note": "customer_usage.json is not valid JSON"},
            sort_keys=True,
        )
    customers: list[dict] = []
    if isinstance(data, dict) and isinstance(data.get("customers"), list):
        customers = [c for c in data["customers"] if isinstance(c, dict)]
    if company_id is not None:
        wanted = company_id.lower()
        matched = [
            c for c in customers if str(c.get("company_id") or "").lower() == wanted
        ]
        if not matched:
            return json.dumps(
                {"customers": [], "note": f"no usage record for {company_id}"},
                sort_keys=True,
            )
        matched.sort(key=lambda c: str(c.get("company_id") or ""))
        return json.dumps({"customers": matched}, sort_keys=True)
    customers.sort(key=lambda c: str(c.get("company_id") or ""))
    return json.dumps({"customers": customers}, sort_keys=True)
