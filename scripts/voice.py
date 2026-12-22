#!/usr/bin/env python3
"""Always-on voice loop for staffd.

listen (ffmpeg mic -> energy VAD) -> STT (llm-stack whisper) -> think (qwen via
staffd /chat) -> TTS (llm-stack kokoro) -> play (afplay), forever.

Half-duplex by design: capture is stopped while thinking/speaking, and a short
tail guard discards the speaker's tail after playback. Barge-in needs echo
cancellation (or headphones) and is deliberately not implemented.

Usage:
    .venv/bin/python scripts/voice.py               # always-on loop
    .venv/bin/python scripts/voice.py --once        # one utterance then exit
    .venv/bin/python scripts/voice.py --agent supervisor   # full staff instead of qwen
"""

import argparse
import array
import io
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import wave
from collections import deque
from pathlib import Path

import httpx

STAFFD_URL = "http://127.0.0.1:4700"
LLM_STACK_URL = "http://127.0.0.1:8765"
SECRETS = Path.home() / ".xnch/config/env/secrets.env"

SAMPLE_RATE = 16000
CHUNK_S = 0.05
CHUNK_BYTES = int(SAMPLE_RATE * CHUNK_S) * 2

# Whisper invents these on silence/noise; never treat them as the operator.
HALLUCINATIONS = {
    "", ".", "...", "you", "bye.", "okay.", "thank you.", "thanks for watching.",
    "thank you for watching.", "[blank_audio]", "(silence)", "silence",
}


def read_token() -> str:
    token = os.environ.get("STAFFD_API_TOKEN", "")
    if not token and SECRETS.exists():
        for line in SECRETS.read_text().splitlines():
            if line.startswith("STAFFD_API_TOKEN="):
                token = line.split("=", 1)[1].strip()
                break
    if not token:
        sys.exit("STAFFD_API_TOKEN not set and not found in secrets.env")
    return token


def rms(chunk: bytes) -> float:
    samples = array.array("h")
    samples.frombytes(chunk[: len(chunk) - len(chunk) % 2])
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


def wav_bytes(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    return buf.getvalue()


def plausible(text: str, duration_s: float) -> bool:
    """Reject whisper hallucinations on short or non-speech audio."""
    if duration_s < 0.4:
        return False
    cleaned = text.strip().lower()
    return cleaned not in HALLUCINATIONS and len(cleaned) > 1


def speakable(text: str) -> str:
    """Strip markdown/code/URLs so the TTS reads prose, not syntax."""
    text = re.sub(r"```.*?(```|$)", " ", text, flags=re.S)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"https?://\S+", "link", text)
    text = re.sub(r"^[#>*-]+\s*", "", text, flags=re.M)
    text = re.sub(r"[*_]{1,3}([^*_]+)[*_]{1,3}", r"\1", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


class Capture:
    """One ffmpeg mic capture process streaming raw 16 kHz mono s16le PCM."""

    def __init__(self, device: str) -> None:
        self.device = device
        self.proc: subprocess.Popen | None = None

    def start(self) -> None:
        self.proc = subprocess.Popen(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error",
                "-f", "avfoundation", "-i", f":{self.device}",
                "-ar", str(SAMPLE_RATE), "-ac", "1", "-f", "s16le", "-",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )

    def read_chunk(self) -> bytes:
        assert self.proc and self.proc.stdout
        return self.proc.stdout.read(CHUNK_BYTES) or b""

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.proc = None


def record_utterance(
    cap: Capture, args: argparse.Namespace
) -> tuple[bytes, float] | None:
    """Block until one utterance ends; return (wav, speech_seconds) or None."""
    cap.start()
    try:
        # The speaker tail from the previous reply is still in the room.
        for _ in range(int(args.tail_guard / CHUNK_S)):
            if not cap.read_chunk():
                return None
        noise = 200.0
        pre_roll: deque[bytes] = deque(maxlen=int(args.pre_roll / CHUNK_S))
        utter = bytearray()
        silent = 0
        speaking = False
        stop_after = int(args.silence / CHUNK_S)
        max_chunks = int(args.max_utterance / CHUNK_S)
        while True:
            chunk = cap.read_chunk()
            if not chunk:
                return None
            level = rms(chunk)
            gate = max(args.threshold, noise * args.noise_factor)
            if not speaking:
                noise = 0.95 * noise + 0.05 * level if level < gate else noise
                pre_roll.append(chunk)
                if level > gate:
                    speaking = True
                    utter += b"".join(pre_roll)  # never clip the first word
                    pre_roll.clear()
                    continue
            else:
                utter += chunk
                silent = silent + 1 if level <= gate else 0
                if silent >= stop_after or len(utter) // 2 >= max_chunks * int(
                    SAMPLE_RATE * CHUNK_S
                ):
                    break
        duration = len(utter) / (SAMPLE_RATE * 2)
        if duration < 0.3:
            return None
        return wav_bytes(bytes(utter)), duration
    finally:
        cap.stop()


def transcribe(client: httpx.Client, wav: bytes, model: str) -> str:
    r = client.post(
        f"{LLM_STACK_URL}/audio/transcribe",
        files={"file": ("utterance.wav", wav, "audio/wav")},
        data={"model": model},
        timeout=120,
    )
    r.raise_for_status()
    return r.json().get("text", "").strip()


def think(
    client: httpx.Client, token: str, thread: str, text: str, agent: str, style: str
) -> str:
    r = client.post(
        f"{STAFFD_URL}/chat",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "thread_id": thread,
            "message": text,
            "agent": agent,
            "mode": "sync",
            "style": style,
        },
        timeout=180,
    )
    r.raise_for_status()
    return (r.json().get("result") or "").strip()


def synthesize(client: httpx.Client, text: str, voice: str) -> bytes:
    r = client.post(
        f"{LLM_STACK_URL}/audio/synthesize",
        json={"text": text, "voice": voice},
        timeout=180,
    )
    r.raise_for_status()
    audio = client.get(f"{LLM_STACK_URL}{r.json()['url']}", timeout=60)
    audio.raise_for_status()
    return audio.content


def play(wav: bytes) -> float:
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        f.write(wav)
        path = f.name
    started = time.monotonic()
    try:
        subprocess.run(["afplay", path], check=False)
    finally:
        os.unlink(path)
    return time.monotonic() - started


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--device", default="0", help="avfoundation audio device index")
    p.add_argument("--agent", default="qwen", help="staffd chat backend (qwen, supervisor, ...)")
    p.add_argument("--thread", default=f"voice-{time.strftime('%Y-%m-%d')}")
    p.add_argument("--voice", default="af_heart", help="kokoro voice (kn for Kannada)")
    p.add_argument(
        "--style",
        default=(
            "Voice mode: reply in at most two short spoken sentences, plain text "
            "only - no markdown, lists, or code. /no_think"
        ),
        help="ephemeral instruction for the model (not persisted)",
    )
    p.add_argument("--stt-model", default="whisper-large-v3")
    p.add_argument("--threshold", type=float, default=400.0, help="absolute RMS speech floor")
    p.add_argument("--noise-factor", type=float, default=3.0)
    p.add_argument("--silence", type=float, default=0.6, help="seconds of silence ending an utterance")
    p.add_argument("--pre-roll", type=float, default=0.3, help="audio kept before speech starts")
    p.add_argument("--tail-guard", type=float, default=0.3, help="audio discarded after playback")
    p.add_argument("--max-utterance", type=float, default=30.0)
    p.add_argument("--once", action="store_true", help="one utterance, then exit")
    args = p.parse_args()

    token = read_token()
    cap = Capture(args.device)
    print(f"voice loop ready - thread {args.thread}, agent {args.agent} (ctrl-c to stop)", flush=True)
    with httpx.Client() as client:
        while True:
            t0 = time.monotonic()
            captured = record_utterance(cap, args)
            endpoint = time.monotonic() - t0
            if captured is None:
                if args.once:
                    print("no utterance captured", flush=True)
                    return
                continue
            wav, speech_s = captured

            t = time.monotonic()
            text = transcribe(client, wav, args.stt_model)
            stt = time.monotonic() - t
            if not plausible(text, speech_s):
                print(f"[stt] dropped {text!r} ({speech_s:.1f}s)", flush=True)
                if args.once:
                    return
                continue
            print(f"you: {text}", flush=True)

            t = time.monotonic()
            reply = think(client, token, args.thread, text, args.agent, args.style)
            llm = time.monotonic() - t
            if not reply:
                print("[qwen] (empty reply)", flush=True)
                continue
            print(f"{args.agent}: {reply}", flush=True)

            t = time.monotonic()
            audio = synthesize(client, speakable(reply), args.voice)
            tts = time.monotonic() - t
            played = play(audio)
            total = time.monotonic() - t0
            print(
                f"[timing] endpoint {endpoint:.2f}s speech {speech_s:.1f}s stt {stt:.2f}s "
                f"think {llm:.2f}s tts {tts:.2f}s play {played:.2f}s total {total:.2f}s",
                flush=True,
            )
            if args.once:
                return


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
