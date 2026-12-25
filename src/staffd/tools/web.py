import os

import httpx
from langchain_core.tools import tool

# node-a SearXNG. The Mac 127.0.0.1:8888 tunnel points at node-b:8888, where
# nothing listens, so 127.0.0.1:8888 fails with a connection error.
SEARXNG_URL = os.environ.get("STAFFD_SEARXNG_URL", "http://192.168.1.10:8888")
RAGD_URL = os.environ.get("STAFFD_RAGD_URL", "http://127.0.0.1:8000")
TIMEOUT = 10.0
MAX_RESULTS = 5


@tool
def web_search(query: str) -> str:
    """Search the web through the local SearXNG instance."""
    try:
        with httpx.Client(timeout=TIMEOUT) as client:
            resp = client.get(
                f"{SEARXNG_URL}/search", params={"q": query, "format": "json"}
            )
            resp.raise_for_status()
            results = resp.json().get("results", [])
    except (httpx.HTTPError, ValueError, AttributeError):
        return f"web unavailable (no response from {SEARXNG_URL})"
    lines = []
    for result in results[:MAX_RESULTS]:
        if not isinstance(result, dict):
            continue
        title = result.get("title") or "(untitled)"
        url = result.get("url") or ""
        snippet = (result.get("content") or "").strip()
        lines.append(f"{title} - {url}\n{snippet}".rstrip())
    return "\n".join(lines) if lines else f"no web results for {query!r}"


@tool
def rag_query(text: str, k: int = 8) -> str:
    """Search the local ragd knowledge base."""
    try:
        with httpx.Client(timeout=TIMEOUT) as client:
            resp = client.post(f"{RAGD_URL}/search", json={"query": text, "k": k})
            resp.raise_for_status()
            hits = resp.json()
    except (httpx.HTTPError, ValueError):
        return f"ragd unavailable (no response from {RAGD_URL})"
    if not isinstance(hits, list):
        return f"ragd unavailable (unexpected response from {RAGD_URL})"
    lines = []
    for hit in hits[:k]:
        if not isinstance(hit, dict):
            continue
        citation = hit.get("citation") or hit.get("path") or "(unknown)"
        content = " ".join((hit.get("content") or "").split())
        lines.append(f"{citation}: {content[:300]}")
    return "\n".join(lines) if lines else f"no ragd results for {text!r}"
