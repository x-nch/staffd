import { useEffect, useRef, useState, type FormEvent } from "react";
import { Link } from "react-router-dom";
import { ArrowUpRight, Dices, Square } from "lucide-react";
import {
  api,
  describeError,
  isAbortError,
  runStream,
  type RunBackgroundResponse,
  type RunInput,
  type RunStreamEvent,
  type RunSyncResponse,
} from "../api";
import { useAuth } from "../auth/AuthContext";
import { Button } from "../components/Button";
import { PageHeader } from "../components/PageHeader";
import { EmptyState, ErrorPanel, Panel } from "../components/StateViews";
import { useResource } from "../lib/hooks";
import { clockTime, newThreadId } from "../lib/ids";

type RunModeChoice = "background" | "sync" | "stream";

const MODES: readonly { value: RunModeChoice; title: string; hint: string }[] = [
  { value: "background", title: "background", hint: "Queue a job in the ledger and return its id." },
  { value: "sync", title: "sync", hint: "Run now and wait for the final result." },
  { value: "stream", title: "stream", hint: "Run now and watch SSE events live." },
];

interface LogEntry {
  at: number;
  event: RunStreamEvent;
}

function describeEvent(event: RunStreamEvent): { kind: string; detail: string } {
  switch (event.event) {
    case "agent_started":
      return { kind: "agent_started", detail: event.agent };
    case "agent_finished":
      return { kind: "agent_finished", detail: event.agent };
    case "tool_called":
      return { kind: "tool_called", detail: event.tool };
    case "final":
      return { kind: "final", detail: `thread ${event.thread_id}` };
    case "error":
      return { kind: "error", detail: event.detail };
  }
}

function EventLog({ entries }: { entries: LogEntry[] }) {
  const endRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "nearest" });
  }, [entries]);
  if (entries.length === 0) {
    return <p className="muted">Waiting for events…</p>;
  }
  return (
    <div className="event-log" role="log" aria-live="polite">
      {entries.map((entry, index) => {
        const { kind, detail } = describeEvent(entry.event);
        return (
          <div className="event-log__line" key={index}>
            <span className="event-log__time">{clockTime(entry.at)}</span>
            <span className={`event-log__kind event-log__kind--${kind}`}>{kind}</span>
            <span className="event-log__detail">{detail}</span>
          </div>
        );
      })}
      <div ref={endRef} />
    </div>
  );
}

/** Job submission form: background job, sync run, or live SSE stream. */
export function RunPage() {
  const { token, openModal } = useAuth();
  const connected = token !== null;
  const agents = useResource((signal) => api.agents(signal), [connected], { enabled: connected });

  const [agent, setAgent] = useState("supervisor");
  const [threadId, setThreadId] = useState(() => newThreadId("run"));
  const [message, setMessage] = useState("");
  const [mode, setMode] = useState<RunModeChoice>("background");
  const [origin, setOrigin] = useState("");
  const [errors, setErrors] = useState<{ threadId?: string; message?: string }>({});

  const [pending, setPending] = useState(false);
  const [requestError, setRequestError] = useState<string | null>(null);
  const [jobCard, setJobCard] = useState<RunBackgroundResponse | null>(null);
  const [syncResult, setSyncResult] = useState<RunSyncResponse | null>(null);
  const [log, setLog] = useState<LogEntry[]>([]);
  const [streaming, setStreaming] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => () => abortRef.current?.abort(), []);

  const finalEntry = [...log].reverse().find((entry) => entry.event.event === "final");
  const finalEvent = finalEntry !== undefined && finalEntry.event.event === "final" ? finalEntry.event : null;

  const startStream = async (body: RunInput): Promise<void> => {
    const controller = new AbortController();
    abortRef.current = controller;
    setStreaming(true);
    try {
      for await (const event of runStream(body, controller.signal)) {
        setLog((prev) => [...prev, { at: Date.now(), event }]);
        if (event.event === "final" || event.event === "error") break;
      }
    } catch (err) {
      if (!isAbortError(err)) {
        setLog((prev) => [
          ...prev,
          { at: Date.now(), event: { event: "error", detail: describeError(err) } },
        ]);
      }
    } finally {
      setStreaming(false);
      abortRef.current = null;
    }
  };

  const submit = (event: FormEvent): void => {
    event.preventDefault();
    const nextErrors: { threadId?: string; message?: string } = {};
    if (threadId.trim() === "") nextErrors.threadId = "Thread id is required.";
    if (message.trim() === "") nextErrors.message = "Message is required.";
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length > 0) return;

    const body: RunInput = {
      thread_id: threadId.trim(),
      message: message.trim(),
      agent,
      origin: origin.trim(),
    };
    setRequestError(null);
    setJobCard(null);
    setSyncResult(null);
    setLog([]);

    if (mode === "stream") {
      void startStream(body);
      return;
    }

    setPending(true);
    void (async () => {
      try {
        const res = await api.run({ ...body, mode });
        if (mode === "background") {
          if ("job_id" in res) setJobCard(res);
        } else if ("result" in res) {
          setSyncResult(res);
        }
      } catch (err) {
        setRequestError(describeError(err));
      } finally {
        setPending(false);
      }
    })();
  };

  return (
    <>
      <PageHeader title="New run" />
      {!connected ? (
        <div className="page">
          <EmptyState
            title="Not connected"
            hint="Connect with your staffd API token to submit runs."
            action={
              <Button variant="primary" onClick={openModal}>
                Connect
              </Button>
            }
          />
        </div>
      ) : (
        <div className="page">
          <div className="run-layout">
            <form onSubmit={submit} noValidate>
              <Panel title="Submit run">
                <div className="form-grid">
                  <div className="field">
                    <span className="field__label">Agent</span>
                    <div className="choice-row" role="group" aria-label="Agent">
                      {(agents.data?.staff ?? []).map((name) => (
                        <button
                          key={name}
                          type="button"
                          className={`choice${agent === name ? " choice--active" : ""}`}
                          aria-pressed={agent === name}
                          onClick={() => setAgent(name)}
                        >
                          {name}
                        </button>
                      ))}
                      {agents.data === null && <span className="skeleton skeleton--chip" />}
                    </div>
                  </div>

                  <div className="field">
                    <label className="field__label" htmlFor="run-thread-id">
                      Thread id
                    </label>
                    <div className="input-row">
                      <input
                        id="run-thread-id"
                        className="input input--mono"
                        value={threadId}
                        onChange={(event) => setThreadId(event.target.value)}
                        aria-invalid={errors.threadId !== undefined}
                        aria-describedby={
                          errors.threadId !== undefined ? "run-thread-id-error" : undefined
                        }
                      />
                      <Button
                        variant="ghost"
                        onClick={() => setThreadId(newThreadId("run"))}
                        title="Generate thread id"
                        aria-label="Generate thread id"
                      >
                        <Dices size={13} aria-hidden="true" />
                      </Button>
                    </div>
                    {errors.threadId !== undefined && (
                      <p className="field__error" id="run-thread-id-error">
                        {errors.threadId}
                      </p>
                    )}
                  </div>

                  <div className="field">
                    <label className="field__label" htmlFor="run-message">
                      Message
                    </label>
                    <textarea
                      id="run-message"
                      className="input form-textarea"
                      rows={5}
                      value={message}
                      onChange={(event) => setMessage(event.target.value)}
                      aria-invalid={errors.message !== undefined}
                      aria-describedby={errors.message !== undefined ? "run-message-error" : undefined}
                      placeholder="What should the agent do?"
                    />
                    {errors.message !== undefined && (
                      <p className="field__error" id="run-message-error">
                        {errors.message}
                      </p>
                    )}
                  </div>

                  <div className="field">
                    <span className="field__label">Mode</span>
                    <div className="mode-cards" role="radiogroup" aria-label="Run mode">
                      {MODES.map((option) => (
                        <label
                          key={option.value}
                          className={`mode-card${mode === option.value ? " mode-card--active" : ""}`}
                        >
                          <input
                            type="radio"
                            name="run-mode"
                            value={option.value}
                            checked={mode === option.value}
                            onChange={() => setMode(option.value)}
                          />
                          <span className="mode-card__title mono">{option.title}</span>
                          <span className="mode-card__hint">{option.hint}</span>
                        </label>
                      ))}
                    </div>
                  </div>

                  <div className="field">
                    <label className="field__label" htmlFor="run-origin">
                      Origin (optional)
                    </label>
                    <input
                      id="run-origin"
                      className="input input--mono"
                      value={origin}
                      onChange={(event) => setOrigin(event.target.value)}
                      placeholder="e.g. telegram-1234"
                    />
                  </div>

                  <div className="form-actions">
                    <Button variant="primary" type="submit" disabled={pending || streaming}>
                      {pending ? "Submitting…" : "Run"}
                    </Button>
                  </div>
                </div>
              </Panel>
            </form>

            <div className="stack">
              {requestError !== null && <ErrorPanel message={requestError} />}

              {jobCard !== null && (
                <Panel title="Job created">
                  <div className="result-head">
                    <span className="mono">{jobCard.job_id}</span>
                    <span className="chip chip--queued">{jobCard.status}</span>
                    <span className="toolbar__spacer" />
                    <Link to={`/jobs/${jobCard.job_id}`} className="text-link">
                      Open job <ArrowUpRight size={12} aria-hidden="true" />
                    </Link>
                  </div>
                  <p className="muted small-note">thread {jobCard.thread_id}</p>
                </Panel>
              )}

              {syncResult !== null && (
                <Panel title="Result" meta={<span className="mono">{syncResult.thread_id}</span>}>
                  {syncResult.result !== null ? (
                    <pre className="prose">{syncResult.result}</pre>
                  ) : (
                    <p className="muted">The run returned no result text.</p>
                  )}
                  {syncResult.interrupt !== undefined && (
                    <p className="muted small-note">
                      interrupt: <span className="mono">{JSON.stringify(syncResult.interrupt)}</span>
                    </p>
                  )}
                </Panel>
              )}

              {(log.length > 0 || streaming) && (
                <Panel
                  title="Event log"
                  meta={
                    streaming ? (
                      <Button variant="danger" onClick={() => abortRef.current?.abort()}>
                        <Square size={11} aria-hidden="true" />
                        Stop
                      </Button>
                    ) : (
                      <span className="muted">POST /run/stream</span>
                    )
                  }
                >
                  <EventLog entries={log} />
                </Panel>
              )}

              {finalEvent !== null && (
                <Panel title="Final result" meta={<span className="mono">{finalEvent.thread_id}</span>}>
                  {finalEvent.result !== null ? (
                    <pre className="prose">{finalEvent.result}</pre>
                  ) : (
                    <p className="muted">The stream ended without result text.</p>
                  )}
                </Panel>
              )}

              {requestError === null && jobCard === null && syncResult === null && log.length === 0 && (
                <EmptyState
                  title="No run yet"
                  hint="Fill the form and submit - the outcome appears here."
                />
              )}
            </div>
          </div>
        </div>
      )}
    </>
  );
}
