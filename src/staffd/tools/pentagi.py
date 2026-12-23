"""PentAGI tools - the only code that talks to the PentAGI instance on node-b."""

import os

import httpx
from langchain_core.tools import tool

from ..config import PentagiConfig

TIMEOUT = 20.0
_config: PentagiConfig | None = None


def configure_pentagi(cfg: PentagiConfig) -> None:
    global _config
    _config = cfg


def _cfg() -> PentagiConfig:
    if _config is None:
        raise RuntimeError("pentagi not configured")
    return _config


def _client() -> httpx.Client:
    cfg = _cfg()
    token = os.environ.get(cfg.token_env, "")
    verify: bool | str = str(cfg.ca_bundle.expanduser()) if cfg.ca_bundle else True
    return httpx.Client(
        base_url=cfg.base_url,
        timeout=TIMEOUT,
        verify=verify,
        headers={"Authorization": f"Bearer {token}"} if token else {},
    )


def _failure(resp: httpx.Response) -> str | None:
    if resp.status_code in (401, 403):
        return "pentagi auth failed - recreate the API token in PentAGI Settings -> API"
    if resp.status_code >= 400:
        return f"pentagi error {resp.status_code}"
    return None


def _flows(payload: object) -> list[dict]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict) and isinstance(payload.get("flows"), list):
        return [item for item in payload["flows"] if isinstance(item, dict)]
    return []


@tool
def pentagi_list_flows(limit: int = 20) -> str:
    """List recent PentAGI flows (read-only): id, status, title."""
    try:
        with _client() as client:
            resp = client.get("/api/v1/flows")
    except httpx.HTTPError as exc:
        return f"pentagi unavailable ({exc.__class__.__name__})"
    problem = _failure(resp)
    if problem:
        return problem
    try:
        flows = _flows(resp.json())
    except ValueError:
        return "pentagi returned a non-JSON response"
    lines = [f"#{f.get('id')} {f.get('status')} {f.get('title') or ''}".rstrip() for f in flows[:limit]]
    return "\n".join(lines) if lines else "no flows"


@tool
def pentagi_get_flow(flow_id: int) -> str:
    """Read one PentAGI flow's status and title (read-only)."""
    try:
        with _client() as client:
            resp = client.get(f"/api/v1/flows/{flow_id}")
    except httpx.HTTPError as exc:
        return f"pentagi unavailable ({exc.__class__.__name__})"
    problem = _failure(resp)
    if problem:
        return problem
    try:
        flow = resp.json()
    except ValueError:
        return "pentagi returned a non-JSON response"
    if not isinstance(flow, dict):
        return f"pentagi returned an unexpected flow payload for #{flow_id}"
    return (
        f"#{flow.get('id')} status={flow.get('status')} title={flow.get('title') or ''} "
        f"created={flow.get('created_at') or ''}"
    ).rstrip()
