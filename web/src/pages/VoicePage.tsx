import { Fragment, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { RotateCw } from "lucide-react";
import { API_HOST, api, describeError, type VoiceTimings } from "../api";
import { useAuth } from "../auth/AuthContext";
import { Button } from "../components/Button";
import { PageHeader } from "../components/PageHeader";
import { EmptyState, ErrorPanel, Panel } from "../components/StateViews";
import { useResource } from "../lib/hooks";
import { absoluteTime, relativeTime } from "../lib/format";
import { dateStamp } from "../lib/ids";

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

/** Voice loop console: read the published state, write the mute toggle. */
export function VoicePage() {
  const { token, openModal } = useAuth();
  const connected = token !== null;

  const voice = useResource((signal) => api.voiceState(signal), [connected], {
    enabled: connected,
    pollMs: 2000,
  });

  const [controlMuted, setControlMuted] = useState<boolean | null>(null);
  const [mutePending, setMutePending] = useState(false);
  const [controlError, setControlError] = useState<string | null>(null);

  const snapshot = voice.data;
  const stateName = snapshot?.state ?? "stopped";
  const derivedMuted = stateName === "muted" ? true : stateName === "stopped" ? null : false;
  const shownMuted = controlMuted ?? derivedMuted ?? false;
  const tone = toneFor(stateName);
  const active = stateName === "listening" || stateName === "thinking" || stateName === "speaking";

  const threadId = useMemo(() => {
    const base = snapshot?.updated_at !== undefined ? new Date(snapshot.updated_at) : new Date();
    return `voice-${dateStamp(Number.isNaN(base.getTime()) ? new Date() : base)}`;
  }, [snapshot?.updated_at]);

  const toggleMute = async (): Promise<void> => {
    const previous = shownMuted;
    const next = !previous;
    setControlMuted(next); // optimistic
    setMutePending(true);
    setControlError(null);
    try {
      const res = await api.setVoiceMuted(next);
      setControlMuted(res.muted);
    } catch (err) {
      setControlMuted(previous); // revert
      setControlError(describeError(err));
    } finally {
      setMutePending(false);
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
                          onChange={() => void toggleMute()}
                          disabled={mutePending}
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
                    The loop owns the mic; the console reads state and writes the mute toggle.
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
