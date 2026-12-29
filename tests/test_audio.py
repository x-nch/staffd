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


def test_to_wav_decodes_browser_formats(monkeypatch):
    import subprocess
    from pathlib import Path

    def fake_run(argv, **kwargs):
        Path(argv[-1]).write_bytes(b"RIFFfakewav")
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    monkeypatch.setattr(audio.shutil, "which", lambda name: "/opt/homebrew/bin/ffmpeg")
    monkeypatch.setattr(audio.subprocess, "run", fake_run)

    data, filename, content_type = audio.to_wav(b"webm-bytes", "rec.webm", "audio/webm")
    assert data == b"RIFFfakewav"
    assert filename == "utterance.wav"
    assert content_type == "audio/wav"


def test_to_wav_passthrough_and_decode_failure(monkeypatch):
    import subprocess

    assert audio.to_wav(b"x", "a.wav", "audio/wav") == (b"x", "a.wav", "audio/wav")
    monkeypatch.setattr(audio.shutil, "which", lambda name: "/opt/homebrew/bin/ffmpeg")
    monkeypatch.setattr(
        audio.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, 1, b"", b"bad input"),
    )
    with pytest.raises(audio.AudioError, match="could not decode"):
        audio.to_wav(b"nope", "rec.webm", "audio/webm")
