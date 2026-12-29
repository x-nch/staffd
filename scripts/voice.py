#!/usr/bin/env python3
"""Always-on voice loop for staffd.

listen (ffmpeg mic -> energy VAD) -> STT (llm-stack whisper) -> think (qwen via
staffd /chat) -> TTS (llm-stack kokoro) -> play (afplay), forever.

Half-duplex by design: capture is stopped while thinking/speaking, and a short
tail guard discards the speaker's tail after playback. Barge-in needs echo
cancellation (or headphones) and is deliberately not implemented; Enter
interrupts playback instead.

Controls: --wake gates on a wake phrase (a session window accepts follow-ups),
and the console can mute the loop through the control file (voice-control.json)
while the loop publishes its state to voice-state.json.

Usage:
    .venv/bin/python scripts/voice.py               # always-on loop
    .venv/bin/python scripts/voice.py --once        # one utterance then exit
    .venv/bin/python scripts/voice.py --agent supervisor   # full staff instead of qwen
"""

import argparse
import array
import io
import json
import math
import os
import queue
import re
import select
import subprocess
import sys
import tempfile
import threading
import time
import wave
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import httpx

STAFFD_URL = "http://127.0.0.1:4700"
LLM_STACK_URL = "http://127.0.0.1:8765"
SECRETS = Path.home() / ".xnch/config/env/secrets.env"

SAMPLE_RATE = 16000
CHUNK_S = 0.05
CHUNK_BYTES = int(SAMPLE_RATE * CHUNK_S) * 2

STATE_DIR = Path.home() / ".xnch/chief-of-staff/state"
VOICE_STATE = STATE_DIR / "voice-state.json"
VOICE_CONTROL = STATE_DIR / "voice-control.json"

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


def write_state(path: Path, **fields) -> None:
    """Merge fields into the state file the console reads (best effort)."""
    data: dict = {}
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        pass
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    data.update(fields, updated_at=stamp)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2))
    except OSError:
        pass


def control(path: Path) -> dict:
    """The loop's control knobs ({"muted": bool}), written by the console."""
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def wake_match(text: str, wake: str) -> tuple[bool, str]:
    """Return (matched, text without the wake phrase)."""
    if not wake:
        return True, text
    phrase = " ".join(wake.lower().split())
    idx = text.lower().find(phrase)
    if idx < 0:
        return False, text
    rest = (text[:idx] + text[idx + len(phrase):]).strip(" ,.?!")
    return True, rest or text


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
    cap: Capture, args: argparse.Namespace, vad: bool = True
) -> tuple[bytes, float] | None:
    """Block until one utterance ends; return (wav, speech_seconds) or None.

    With ``vad`` off it records a fixed window instead of gating on energy.
    """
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
        window_chunks = int(args.window / CHUNK_S)
        while True:
            chunk = cap.read_chunk()
            if not chunk:
                return None
            if not vad:
                utter += chunk
                if len(utter) // 2 >= window_chunks * int(SAMPLE_RATE * CHUNK_S):
                    break
                continue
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


SENTENCE_END = re.compile(r"[.!?](?:\s|$)")


def stream_reply(
    client: httpx.Client, token: str, thread: str, text: str, agent: str, style: str
):
    """Yield reply text pieces from staffd /chat/stream (SSE token events)."""
    with client.stream(
        "POST",
        f"{STAFFD_URL}/chat/stream",
        headers={"Authorization": f"Bearer {token}"},
        json={
            "thread_id": thread,
            "message": text,
            "agent": agent,
            "style": style,
        },
        timeout=180,
    ) as r:
        if r.status_code != 200:
            r.read()
            raise RuntimeError(f"chat/stream {r.status_code}")
        for line in r.iter_lines():
            if not line.startswith("data: "):
                continue
            event = json.loads(line[len("data: "):])
            if event.get("event") == "token":
                yield event.get("text", "")
            elif event.get("event") == "error":
                raise RuntimeError(event.get("detail") or "stream error")
            elif event.get("event") == "final":
                return


def sentences(pieces):
    """Group text pieces into sentences as they arrive."""
    buf = ""
    for piece in pieces:
        buf += piece
        while True:
            m = SENTENCE_END.search(buf)
            if not m:
                break
            sentence, buf = buf[: m.end()], buf[m.end():]
            if sentence.strip():
                yield sentence.strip()
    if buf.strip():
        yield buf.strip()


def speak_stream(
    client: httpx.Client, chunks, voice: str
) -> tuple[float | None, float]:
    """Synthesize sentences while earlier ones play.

    Returns (seconds to first audio, total seconds played).
    """
    wavs: queue.Queue = queue.Queue()
    started: list[float] = []
    played: list[float] = []

    def player() -> None:
        while True:
            wav = wavs.get()
            if wav is None:
                return
            if not started:
                started.append(time.monotonic())
            seconds, _ = play(wav)
            played.append(seconds)

    thread = threading.Thread(target=player, daemon=True)
    thread.start()
    t0 = time.monotonic()
    for sentence in chunks:
        wavs.put(synthesize(client, speakable(sentence), voice))
    wavs.put(None)
    thread.join()
    return (started[0] - t0 if started else None), sum(played)


def play(wav: bytes) -> tuple[float, bool]:
    """Play a wav; Enter on the terminal interrupts. Returns (seconds, interrupted)."""
    with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
        f.write(wav)
        path = f.name
    started = time.monotonic()
    interrupted = False
    proc = subprocess.Popen(["afplay", path])
    try:
        while proc.poll() is None:
            if sys.stdin.isatty() and select.select([sys.stdin], [], [], 0.1)[0]:
                sys.stdin.readline()
                proc.terminate()
                interrupted = True
                break
    finally:
        proc.wait()
        os.unlink(path)
    return time.monotonic() - started, interrupted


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
            "only - no markdown, lists, code, or emojis. /no_think"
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
    p.add_argument("--window", type=float, default=8.0,
                   help="fixed capture window when VAD is switched off")
    p.add_argument("--once", action="store_true", help="one utterance, then exit")
    p.add_argument("--no-stream", dest="stream", action="store_false",
                   help="wait for the whole reply instead of sentence-streamed TTS")
    p.add_argument("--wake", default="", help='wake phrase, e.g. "hey staffd" (default: always listening)')
    p.add_argument("--session-window", type=float, default=15.0,
                   help="seconds after a reply that accept follow-ups without the wake phrase")
    p.add_argument("--state-file", type=Path, default=VOICE_STATE)
    p.add_argument("--control-file", type=Path, default=VOICE_CONTROL)
    args = p.parse_args()

    token = read_token()
    cap = Capture(args.device)
    print(f"voice loop ready - thread {args.thread}, agent {args.agent} (ctrl-c to stop)", flush=True)
    session_until = 0.0
    with httpx.Client() as client:
        while True:
            ctl = control(args.control_file)
            if ctl.get("muted"):
                write_state(args.state_file, state="muted")
                time.sleep(0.5)
                continue
            live_vad = bool(ctl.get("vad", True))
            live_wake = ctl.get("wake", args.wake)
            t0 = time.monotonic()
            write_state(args.state_file, state="listening", vad=live_vad)
            captured = record_utterance(cap, args, vad=live_vad)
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
            matched, command = wake_match(text, live_wake)
            if not matched and time.monotonic() >= session_until:
                print(f"[wake] ignored {text!r}", flush=True)
                if args.once:
                    return
                continue
            text = command if matched else text
            print(f"you: {text}", flush=True)
            write_state(args.state_file, state="thinking", last_transcript=text)

            t = time.monotonic()
            interrupted = False
            first_audio = None
            if args.stream:
                pieces: list[str] = []

                def tee():
                    for piece in stream_reply(
                        client, token, args.thread, text, args.agent, args.style
                    ):
                        pieces.append(piece)
                        yield piece

                try:
                    first_audio, played = speak_stream(client, sentences(tee()), args.voice)
                except Exception as exc:  # noqa: BLE001 - report, keep listening
                    print(f"[stream] failed: {exc}", flush=True)
                    continue
                reply = "".join(pieces).strip()
                llm = (first_audio or 0.0)
                tts = 0.0
            else:
                reply = think(client, token, args.thread, text, args.agent, args.style)
                llm = time.monotonic() - t
                if not reply:
                    print("[qwen] (empty reply)", flush=True)
                    continue
                t = time.monotonic()
                audio = synthesize(client, speakable(reply), args.voice)
                tts = time.monotonic() - t
                played, interrupted = play(audio)
            if not reply:
                print("[qwen] (empty reply)", flush=True)
                continue
            print(f"{args.agent}: {reply}", flush=True)
            session_until = time.monotonic() + args.session_window
            write_state(args.state_file, state="speaking", last_reply=reply)
            total = time.monotonic() - t0
            print(
                f"[timing] endpoint {endpoint:.2f}s speech {speech_s:.1f}s stt {stt:.2f}s "
                f"first_audio {llm:.2f}s tts {tts:.2f}s play {played:.2f}s"
                f"{' (interrupted)' if interrupted else ''} total {total:.2f}s",
                flush=True,
            )
            write_state(
                args.state_file,
                state="idle",
                timings={
                    "endpoint_s": round(endpoint, 2), "stt_s": round(stt, 2),
                    "think_s": round(llm, 2), "tts_s": round(tts, 2),
                    "play_s": round(played, 2), "total_s": round(total, 2),
                },
            )
            if args.once:
                return


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
