"""Audio bridge: staffd proxies whisper STT and kokoro TTS on llm-stack."""

import httpx
import pytest

from staffd import audio


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


async def test_transcribe_posts_multipart_and_returns_json():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["body"] = request.read()
        return httpx.Response(200, json={"text": "hello", "model": "whisper-large-v3"})

    client = _client(handler)
    out = await audio.transcribe(
        "http://stack", filename="a.wav", data=b"RIFFdata",
        content_type="audio/wav", timeout=5, client=client,
    )
    await client.aclose()
    assert out == {"text": "hello", "model": "whisper-large-v3"}
    assert seen["path"] == "/audio/transcribe"
    assert b"RIFFdata" in seen["body"]


async def test_transcribe_rejects_empty_and_oversized(monkeypatch):
    async def boom(request):  # pragma: no cover - must never be called
        raise AssertionError("no request expected")

    client = _client(boom)
    with pytest.raises(audio.AudioError):
        await audio.transcribe("http://stack", filename="a.wav", data=b"",
                               content_type="audio/wav", timeout=5, client=client)
    monkeypatch.setattr(audio, "MAX_AUDIO_BYTES", 4)
    with pytest.raises(audio.AudioError):
        await audio.transcribe("http://stack", filename="a.wav", data=b"12345",
                               content_type="audio/wav", timeout=5, client=client)
    await client.aclose()


async def test_synthesize_fetches_the_wav():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/audio/synthesize":
            return httpx.Response(200, json={"url": "/audio/files/t.wav", "model": "kokoro"})
        if request.url.path == "/audio/files/t.wav":
            return httpx.Response(200, content=b"RIFFwav", headers={"content-type": "audio/wav"})
        return httpx.Response(404)

    client = _client(handler)
    wav, media = await audio.synthesize(
        "http://stack", text="hi", voice="af_heart", speed=1.0, timeout=5, client=client
    )
    await client.aclose()
    assert wav == b"RIFFwav"
    assert media == "audio/wav"


async def test_synthesize_rejects_bad_responses():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"url": "http://evil/x.wav"})

    client = _client(handler)
    with pytest.raises(audio.AudioError):
        await audio.synthesize("http://stack", text="hi", voice="v", speed=1.0,
                               timeout=5, client=client)
    with pytest.raises(audio.AudioError):
        await audio.synthesize("http://stack", text=" ", voice="v", speed=1.0,
                               timeout=5, client=client)
    await client.aclose()


async def test_backend_error_raises_audio_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"detail": "tts down"})

    client = _client(handler)
    with pytest.raises(audio.AudioError):
        await audio.transcribe("http://stack", filename="a.wav", data=b"x",
                               content_type="audio/wav", timeout=5, client=client)
    await client.aclose()
