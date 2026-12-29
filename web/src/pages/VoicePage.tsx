import { Fragment, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { LoaderCircle, Mic, RotateCw, Square } from "lucide-react";
import {
  API_HOST,
  api,
  describeError,
  type VoiceControlRequestBody,
  type VoiceTimings,
} from "../api";
import { useAuth } from "../auth/AuthContext";
import { Button } from "../components/Button";
import { PageHeader } from "../components/PageHeader";
import { SpeakButton } from "../components/SpeakButton";
import { EmptyState, ErrorPanel, Panel } from "../components/StateViews";
import { useResource } from "../lib/hooks";
import { absoluteTime, relativeTime } from "../lib/format";
import { dateStamp, elapsedClock } from "../lib/ids";
import { useSpeech } from "./chat/useSpeech";
import { useVoiceRecorder } from "./chat/useVoiceRecorder";

type Tone = "green" | "indigo" | "cyan" | "amber" | "slate";

/** Dot color per published voice state (unknown states read as slate). */
function toneFor(state: string): Tone {
  switch (state) {
    case "listening":
      return "green";
    case "thinking":
      return "indigo";
    case "speaking":
      return "cyan";
    case "muted":
      return "amber";
    case "idle":
    case "stopped":
    default:
      return "slate";
  }
}

const WAVE_HEIGHTS: number[] = Array.from({ length: 36 }, (_, i) =>
  6 + Math.round(Math.abs(Math.sin(i * 0.55)) * 26),
);

/** Decorative CSS-bar waveform; animates while the loop is active. */
function Waveform({ active }: { active: boolean }) {
  return (
    <div className={`waveform${active ? " waveform--active" : ""}`} aria-hidden="true">
      {WAVE_HEIGHTS.map((height, index) => (
        <span
          key={index}
          className="waveform__bar"
          style={{ height: `${height}px`, animationDelay: `${(index % 9) * 90}ms` }}
        />
      ))}
    </div>
  );
}

interface PipelineStep {
  key: string;
  name: string;
  where?: string;
}

const PIPELINE: readonly PipelineStep[] = [
  { key: "mic", name: "mic", where: "ffmpeg" },
  { key: "vad", name: "VAD" },
  { key: "stt", name: "STT whisper", where: "node-b" },
  { key: "qwen", name: "qwen", where: "llm-stack" },
  { key: "tts", name: "TTS kokoro", where: "node-b" },
  { key: "play", name: "afplay" },
];

/** Which pipeline stage the published state implies (only what the state pins). */
function activeStep(state: string): string | null {
  switch (state) {
    case "listening":
      return "vad";
    case "thinking":
      return "qwen";
    case "speaking":
      return "tts";
    default:
      return null;
  }
}

function TimingRows({ timings }: { timings: VoiceTimings }) {
  const rows: { label: string; value: number }[] = [
    { label: "endpoint", value: timings.endpoint_s ?? 0 },
    { label: "stt", value: timings.stt_s ?? 0 },
    { label: "think (first audio)", value: timings.think_s ?? 0 },
    { label: "tts", value: timings.tts_s ?? 0 },
    { label: "play", value: timings.play_s ?? 0 },
    { label: "total", value: timings.total_s ?? 0 },
  ];
  const max = Math.max(...rows.map((row) => row.value), 0.001);
  return (
    <div className="timing-rows">
      {rows.map((row) => (
        <div className="timing-row" key={row.label}>
          <span className="timing-row__label">{row.label}</span>
          <span className="timing-row__track">
            <span
              className="timing-row__bar"
              style={{ width: `${Math.min(100, (row.value / max) * 100)}%` }}
            />
          </span>
          <span className="timing-row__value">{row.value.toFixed(2)}s</span>
        </div>
      ))}
    </div>
  );
}

/**
 * Mic panel: record -> POST /audio/transcribe -> editable transcript ->
 * POST /chat to qwen -> reply with a speak button (POST /audio/synthesize).
 */
export function MicPanel({ loopState }: { loopState: string }) {
  const [transcript, setTranscript] = useState("");
  const [reply, setReply] = useState<string | null>(null);
  const [chatPending, setChatPending] = useState(false);
  const [chatError, setChatError] = useState<string | null>(null);
  const recorder = useVoiceRecorder((text) => {
    setTranscript((prev) => (prev.trim() === "" ? text : `${prev.trim()} ${text}`));
  });
  const speech = useSpeech();
  const threadId = `voice-web-${dateStamp()}`;
  const speaking = speech.speakingKey === "mic-reply";

  const sendToQwen = async (): Promise<void> => {
    const message = transcript.trim();
    if (message === "" || chatPending) return;
    setChatPending(true);
    setChatError(null);
    setReply(null);
    speech.stop();
    try {
      const res = await api.chat({ thread_id: threadId, message, agent: "qwen", mode: "sync" });
      if ("result" in res) setReply(res.result ?? "");
      else setChatError("unexpected response shape");
    } catch (err) {
      setChatError(describeError(err));
    } finally {
      setChatPending(false);
    }
  };

  return (
    <Panel title="Mic" meta={<span className="mono">record · transcribe · qwen</span>}>
      <div className="mic-panel">
        {loopState !== "stopped" && (
          <p className="mic-panel__warning">the always-on loop may also hold the mic</p>
        )}
        <div className="mic-panel__record-row">
          <button
            type="button"
            className={`mic-record${recorder.recording ? " mic-record--recording" : ""}`}
            onClick={recorder.toggle}
            aria-pressed={recorder.recording}
            aria-label={recorder.recording ? "Stop recording" : "Record voice message"}
            disabled={recorder.transcribing || !recorder.supported}
            title={
              recorder.supported
                ? undefined
                : "Voice input needs MediaRecorder and a secure context"
            }
          >
            {recorder.recording ? (
              <Square size={12} fill="currentColor" aria-hidden="true" />
            ) : (
              <Mic size={16} aria-hidden="true" />
            )}
          </button>
          {recorder.recording ? (
            <span className="mic-status">
              <span className="mic-dot" aria-hidden="true" />
              {elapsedClock(recorder.elapsed)}
            </span>
          ) : recorder.transcribing ? (
            <span className="mic-status mono">
              <LoaderCircle size={11} className="spin" aria-hidden="true" /> transcribing...
            </span>
          ) : (
            <span className="muted small-note">record a voice message, then edit the transcript</span>
          )}
        </div>
        {recorder.error !== null && <p className="form-error">{recorder.error}</p>}

        <label className="field">
          <span className="field__label">Transcript</span>
          <textarea
            className="input form-textarea"
            rows={3}
            value={transcript}
            onChange={(event) => setTranscript(event.target.value)}
            aria-label="Transcript"
            placeholder="transcript appears here"
          />
        </label>

        <div className="mic-panel__send">
          <Button
            variant="primary"
            onClick={() => void sendToQwen()}
            disabled={transcript.trim() === "" || chatPending}
          >
            {chatPending ? "Sending…" : "Send to qwen"}
          </Button>
          <span className="mono muted small-note">thread {threadId}</span>
        </div>

        {chatError !== null && <p className="form-error">{chatError}</p>}
        {reply !== null && (
          <div className="msg msg--assistant">
            <div className="msg__meta">
              <span className="msg__chip">qwen</span>
              <SpeakButton
                speaking={speaking}
                onClick={() => (speaking ? speech.stop() : speech.speak(reply, "mic-reply"))}
                disabled={reply.trim() === ""}
              />
            </div>
            <div className="msg__bubble">{reply === "" ? "(empty reply)" : reply}</div>
          </div>
        )}
        {speech.error !== null && <p className="speech-note">{speech.error}</p>}
      </div>
    </Panel>
  );
}

/** Voice loop console: read the published state, write the control knobs. */
export function VoicePage() {
  const { token, openModal } = useAuth();
  const connected = token !== null;

  const voice = useResource((signal) => api.voiceState(signal), [connected], {
    enabled: connected,
    pollMs: 2000,
  });

  const [controlMuted, setControlMuted] = useState<boolean | null>(null);
  const [controlVad, setControlVad] = useState<boolean | null>(null);
  const [wakeInput, setWakeInput] = useState<string | null>(null);
  const [pendingControl, setPendingControl] = useState<"muted" | "vad" | "wake" | null>(null);
  const [controlError, setControlError] = useState<string | null>(null);
  const [wakeStatus, setWakeStatus] = useState<{ kind: "saved" | "error"; text: string } | null>(
    null,
  );

  const snapshot = voice.data;
  const stateName = snapshot?.state ?? "stopped";
  const serverControl = snapshot?.control;
  const derivedMuted = stateName === "muted" ? true : stateName === "stopped" ? null : false;
  const shownMuted = controlMuted ?? serverControl?.muted ?? derivedMuted ?? false;
  const shownVad = controlVad ?? serverControl?.vad ?? true;
  const shownWake = wakeInput ?? serverControl?.wake ?? "";
  const tone = toneFor(stateName);
  const active = stateName === "listening" || stateName === "thinking" || stateName === "speaking";

  const threadId = useMemo(() => {
    const base = snapshot?.updated_at !== undefined ? new Date(snapshot.updated_at) : new Date();
    return `voice-${dateStamp(Number.isNaN(base.getTime()) ? new Date() : base)}`;
  }, [snapshot?.updated_at]);

  const applyControl = async (kind: "muted" | "vad", next: boolean): Promise<void> => {
    const previous = kind === "muted" ? shownMuted : shownVad;
    if (kind === "muted") setControlMuted(next);
    else setControlVad(next);
    setPendingControl(kind);
    setControlError(null);
    try {
      const body: VoiceControlRequestBody = kind === "muted" ? { muted: next } : { vad: next };
      const res = await api.setVoiceControl(body);
      if (res.muted !== undefined) setControlMuted(res.muted);
      if (res.vad !== undefined) setControlVad(res.vad);
    } catch (err) {
      if (kind === "muted") setControlMuted(previous);
      else setControlVad(previous);
      setControlError(describeError(err));
    } finally {
      setPendingControl(null);
    }
  };

  const saveWake = async (value: string): Promise<void> => {
    setPendingControl("wake");
    setWakeStatus(null);
    setControlError(null);
    try {
      const res = await api.setVoiceControl({ wake: value });
      setWakeInput(res.wake ?? "");
      setWakeStatus({
        kind: "saved",
        text: value === "" ? "cleared - always listening" : "saved",
      });
    } catch (err) {
      setWakeStatus({ kind: "error", text: describeError(err) });
    } finally {
      setPendingControl(null);
    }
  };

  return (
    <>
      <PageHeader
        title="Voice"
        subtitle={`always-on loop - ${API_HOST}`}
        actions={
          <Button variant="ghost" onClick={voice.reload} disabled={!connected}>
            <RotateCw
              size={12}
              className={voice.refreshing ? "spin" : undefined}
              aria-hidden="true"
            />
            Refresh
          </Button>
        }
      />
      <div className="page">
        {!connected ? (
          <EmptyState
            title="Not connected"
            hint="Connect with your staffd API token to read the voice loop state."
            action={
              <Button variant="primary" onClick={openModal}>
                Connect
              </Button>
            }
          />
        ) : voice.data === null ? (
          voice.error !== null ? (
            <ErrorPanel message={voice.error} onRetry={voice.reload} />
          ) : (
            <div className="voice-layout" aria-hidden="true">
              <div className="voice-main">
                <span className="skeleton skeleton--block skeleton--tall" />
                <span className="skeleton skeleton--block skeleton--tall" />
              </div>
              <div className="voice-side">
                <span className="skeleton skeleton--block" />
              </div>
            </div>
          )
        ) : (
          <>
            {voice.error !== null && (
              <div className="stack-sm">
                <ErrorPanel message={voice.error} onRetry={voice.reload} />
              </div>
            )}
            <div className="voice-layout">
              <div className="voice-main">
                <Panel title="Status" meta={<span className="mono">polling 2s</span>}>
                  <div className="voice-status">
                    <div className="voice-status__row">
                      <span
                        className={`status-dot status-dot--${tone}${
                          stateName === "listening" ? " status-dot--pulse" : ""
                        }`}
                        aria-hidden="true"
                      />
                      <span className="voice-status__name">{stateName}</span>
                      <span className="toolbar__spacer" />
                      <label className="toggle">
                        <input
                          type="checkbox"
                          checked={shownMuted}
                          onChange={() => void applyControl("muted", !shownMuted)}
                          disabled={pendingControl !== null}
                        />
                        Mute
                      </label>
                    </div>
                    <p className="voice-status__meta mono">
                      voice-state.json
                      {snapshot?.updated_at !== undefined && (
                        <> · updated {relativeTime(snapshot.updated_at)}</>
                      )}
                      {snapshot?.stale_s !== undefined && (
                        <> · stale {Math.round(snapshot.stale_s)}s</>
                      )}
                    </p>

                    <div className="voice-controls">
                      <label className="toggle">
                        <input
                          type="checkbox"
                          checked={shownVad}
                          onChange={() => void applyControl("vad", !shownVad)}
                          disabled={pendingControl !== null}
                        />
                        VAD
                      </label>
                      <span className="voice-controls__desc">
                        voice activity detection - off records fixed 8s windows
                      </span>
                    </div>

                    <div className="wake-editor">
                      <label className="field field--inline">
                        <span className="field__label">wake</span>
                        <input
                          className="input input--mono wake-input"
                          aria-label="Wake phrase"
                          placeholder="always listening"
                          value={shownWake}
                          onChange={(event) => setWakeInput(event.target.value)}
                          disabled={pendingControl === "wake"}
                        />
                      </label>
                      <Button
                        onClick={() => void saveWake(shownWake.trim())}
                        disabled={pendingControl !== null}
                      >
                        Save
                      </Button>
                      <Button
                        variant="ghost"
                        onClick={() => void saveWake("")}
                        disabled={pendingControl !== null}
                      >
                        Clear
                      </Button>
                      {wakeStatus !== null && (
                        <span
                          className={wakeStatus.kind === "saved" ? "form-notice" : "form-error"}
                        >
                          {wakeStatus.text}
                        </span>
                      )}
                    </div>

                    <p className="voice-status__hint mono">
                      {`POST /voice/control {"muted": ${String(shownMuted)}}`}
                    </p>
                    {controlError !== null && <p className="form-error">{controlError}</p>}
                    <Waveform active={active} />
                  </div>
                </Panel>

                <Panel
                  title="Last exchange"
                  meta={
                    snapshot?.updated_at !== undefined ? (
                      <span className="mono">{relativeTime(snapshot.updated_at)}</span>
                    ) : undefined
                  }
                >
                  {snapshot?.last_transcript !== undefined ||
                  snapshot?.last_reply !== undefined ? (
                    <>
                      <div className="exchange">
                        {snapshot?.last_transcript !== undefined && (
                          <div className="exchange__row exchange__row--user">
                            <div className="exchange__bubble exchange__bubble--user">
                              {snapshot.last_transcript}
                            </div>
                            {snapshot?.updated_at !== undefined && (
                              <span className="exchange__stamp mono">
                                {absoluteTime(snapshot.updated_at)}
                              </span>
                            )}
                          </div>
                        )}
                        {snapshot?.last_reply !== undefined && (
                          <div className="exchange__row exchange__row--assistant">
                            <div className="exchange__meta">
                              <span className="msg__chip">qwen</span>
                            </div>
                            <div className="exchange__bubble">{snapshot.last_reply}</div>
                          </div>
                        )}
                      </div>
                      <p className="exchange__footer">
                        thread <span>{threadId}</span> ·
                        <Link
                          to={`/chat?thread=${encodeURIComponent(threadId)}`}
                          className="text-link"
                        >
                          open thread
                        </Link>
                      </p>
                    </>
                  ) : (
                    <p className="muted mono exchange__empty">
                      no exchange yet - the loop has not spoken
                    </p>
                  )}
                </Panel>

                <MicPanel loopState={stateName} />

                {snapshot?.timings !== undefined && (
                  <Panel
                    title="Timings"
                    meta={<span className="mono">per turn, from voice-state.json</span>}
                  >
                    <TimingRows timings={snapshot.timings} />
                  </Panel>
                )}
              </div>

              <div className="voice-side">
                <Panel title="Pipeline" meta={<span className="mono">state-driven</span>}>
                  <div className="pipeline">
                    {PIPELINE.map((step, index) => (
                      <Fragment key={step.key}>
                        {index > 0 && (
                          <span className="pipeline__arrow" aria-hidden="true">
                            ↓
                          </span>
                        )}
                        <div
                          className={`pipeline__step${
                            activeStep(stateName) === step.key ? " pipeline__step--active" : ""
                          }`}
                        >
                          <span className="pipeline__dot" aria-hidden="true" />
                          <span className="pipeline__name">{step.name}</span>
                          {step.where !== undefined && (
                            <span className="pipeline__where">{step.where}</span>
                          )}
                        </div>
                      </Fragment>
                    ))}
                  </div>
                </Panel>

                <Panel
                  title="API"
                  meta={<span className="chip chip--neutral">operator token</span>}
                >
                  <div className="settings-rows">
                    <div className="settings-row">
                      <span className="settings-row__label">state</span>
                      <span className="settings-row__value">GET /voice/state</span>
                    </div>
                    <div className="settings-row">
                      <span className="settings-row__label">control</span>
                      <span className="settings-row__value">POST /voice/control</span>
                    </div>
                  </div>
                  <p className="muted small-note note-pad">
                    The loop owns the mic; the console reads state and writes the control knobs.
                  </p>
                </Panel>
              </div>
            </div>
          </>
        )}
      </div>
    </>
  );
}
