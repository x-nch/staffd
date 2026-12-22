"""Thin bridge to llm-stack's audio endpoints (STT/TTS on node-b).

The browser cannot call llm-stack directly (no CORS for the UI origin), so
staffd proxies: whisper for transcription, kokoro for synthesis. These are
local-only calls - the base URL comes from operator config, never from a model.
"""

import httpx

MAX_AUDIO_BYTES = 25 * 1024 * 1024
MAX_TTS_CHARS = 2000


class AudioError(Exception):
    """The audio backend failed or rejected the request."""


async def transcribe(
    base_url: str,
    *,
    filename: str,
    data: bytes,
    content_type: str,
    timeout: float,
    client: httpx.AsyncClient | None = None,
) -> dict:
    if not data:
        raise AudioError("empty audio upload")
    if len(data) > MAX_AUDIO_BYTES:
        raise AudioError(f"audio upload exceeds {MAX_AUDIO_BYTES} bytes")
    own = client is None
    client = client or httpx.AsyncClient()
    try:
        resp = await client.post(
            f"{base_url}/audio/transcribe",
            files={"file": (filename, data, content_type)},
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.json()
    except httpx.HTTPError as exc:
        raise AudioError(str(exc)) from exc
    finally:
        if own:
            await client.aclose()


async def synthesize(
    base_url: str,
    *,
    text: str,
    voice: str,
    speed: float,
    timeout: float,
    client: httpx.AsyncClient | None = None,
) -> tuple[bytes, str]:
    """Return (wav bytes, media type) for the spoken text."""
    if not text.strip():
        raise AudioError("text must be non-empty")
    if len(text) > MAX_TTS_CHARS:
        raise AudioError(f"text exceeds {MAX_TTS_CHARS} characters")
    own = client is None
    client = client or httpx.AsyncClient()
    try:
        resp = await client.post(
            f"{base_url}/audio/synthesize",
            json={"text": text, "voice": voice, "speed": speed},
            timeout=timeout,
        )
        resp.raise_for_status()
        meta = resp.json()
        url = meta.get("url")
        if not isinstance(url, str) or not url.startswith("/audio/files/"):
            raise AudioError(f"unexpected synthesize response: {meta!r}")
        audio = await client.get(f"{base_url}{url}", timeout=timeout)
        audio.raise_for_status()
        return audio.content, audio.headers.get("content-type", "audio/wav")
    except httpx.HTTPError as exc:
        raise AudioError(str(exc)) from exc
    finally:
        if own:
            await client.aclose()
