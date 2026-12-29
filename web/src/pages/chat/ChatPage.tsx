import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent } from "react";
import { useSearchParams } from "react-router-dom";
import { LoaderCircle, Mic, Plus, RotateCw, Square } from "lucide-react";
import {
  api,
  chatStream,
  describeError,
  isAbortError,
  isApiError,
  type JobDetail,
} from "../../api";
import { useAuth } from "../../auth/AuthContext";
import { Button } from "../../components/Button";
import { PageHeader } from "../../components/PageHeader";
import { Segmented, type SegmentedOption } from "../../components/Segmented";
import { EmptyState } from "../../components/StateViews";
import { Switch } from "../../components/Switch";
import { useResource } from "../../lib/hooks";
import { elapsedClock, newThreadId } from "../../lib/ids";
import { BackendPicker, backendOptions } from "./BackendPicker";
import { ChatThread } from "./ChatThread";
import { speakableMessages } from "./conversation";
import { useSpeech } from "./useSpeech";
import { useVoiceRecorder } from "./useVoiceRecorder";
import type { LocalEntry } from "./chatTypes";

type ChatMode = "sync" | "background";

const MODE_OPTIONS: readonly SegmentedOption<ChatMode>[] = [
  { value: "sync", label: "sync" },
  { value: "background", label: "background (job)" },
];

const SPEAK_REPLIES_KEY = "staffd.speakReplies";

/**
 * Agent chat surface. Staff roles can run sync or as a background job; local
 * models are sync-only; opencode agents are sync-only and not persisted to the
 * thread checkpoint. "Temporary" runs ephemeral turns (checkpoint-free) and
 * keeps the conversation in component state only.
 */
export function ChatPage() {
  const { token, openModal } = useAuth();
  const connected = token !== null;

  const agents = useResource((signal) => api.agents(signal), [connected], { enabled: connected });
  const options = useMemo(
    () => (agents.data === null ? [] : backendOptions(agents.data)),
    [agents.data],
  );
  const [backendKey, setBackendKey] = useState("staff:supervisor");
  const resolved = options.find((option) => option.key === backendKey) ?? options[0];

  const [searchParams] = useSearchParams();
  const [threadInput, setThreadInput] = useState(() => {
    const requested = searchParams.get("thread")?.trim() ?? "";
    return requested !== "" ? requested : newThreadId();
  });
  const [threadId, setThreadId] = useState(threadInput);
  const [temporary, setTemporary] = useState(false);
  const messages = useResource(
    (signal) => api.threadMessages(threadId, signal),
    [threadId, connected],
    { enabled: connected && threadId !== "" && !temporary },
  );

  const [entries, setEntries] = useState<LocalEntry[]>([]);
  const [mode, setMode] = useState<ChatMode>("sync");
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState(false);
  const [sendError, setSendError] = useState<string | null>(null);
  const streamAbort = useRef<AbortController | null>(null);

  const [speakReplies, setSpeakReplies] = useState<boolean>(
    () => localStorage.getItem(SPEAK_REPLIES_KEY) === "true",
  );
  const toggleSpeakReplies = (on: boolean): void => {
    setSpeakReplies(on);
    localStorage.setItem(SPEAK_REPLIES_KEY, String(on));
  };

  const { speakingKey, speak, stop: stopSpeaking, error: speechError } = useSpeech();

  const recorder = useVoiceRecorder((text) => {
    setDraft((prev) => (prev.trim() === "" ? text : `${prev.replace(/\s+$/, "")} ${text}`));
  });

  useEffect(() => {
    setEntries([]);
    return () => streamAbort.current?.abort();
  }, [threadId]);

  const appendReply = useCallback(
    (backend: string, content: string, persisted: boolean, note?: string) => {
      setEntries((prev) => [
        ...prev,
        { kind: "reply", id: crypto.randomUUID(), backend, content, persisted, note },
      ]);
    },
    [],
  );

  const reloadMessages = messages.reload;
  const handleJobFinished = useCallback(
    (job: JobDetail) => {
      if (job.result !== null && job.result !== "") appendReply(job.agent, job.result, true);
      reloadMessages();
    },
    [appendReply, reloadMessages],
  );

  const speakable = useMemo(
    () => speakableMessages(temporary ? [] : (messages.data?.messages ?? []), entries),
    [temporary, messages.data, entries],
  );
  const seenSpeakKeys = useRef<Set<string>>(new Set());
  const spokenContents = useRef<string[]>([]);
  useEffect(() => {
    const fresh = speakable.filter((item) => !seenSpeakKeys.current.has(item.key));
    for (const item of speakable) seenSpeakKeys.current.add(item.key);
    if (!speakReplies || fresh.length === 0) return;
    const last = fresh[fresh.length - 1];
    if (last === undefined || spokenContents.current.includes(last.content)) return;
    spokenContents.current = [...spokenContents.current.slice(-9), last.content];
    speak(last.content, last.key);
  }, [speakable, speakReplies, speak]);

  const commitThread = (): void => {
    const next = threadInput.trim();
    if (next === "" || next === threadId) {
      setThreadInput(threadId);
      return;
    }
    setThreadId(next);
  };

  const startNewThread = (): void => {
    const id = newThreadId();
    setThreadInput(id);
    setThreadId(id);
  };

  /**
   * Toggling Temporary always starts a fresh thread: the ephemeral id is never
   * persisted, and turning it off must not inherit the temporary thread.
   */
  const toggleTemporary = (on: boolean): void => {
    setTemporary(on);
    setEntries([]);
    setSendError(null);
    const id = newThreadId();
    setThreadInput(id);
    setThreadId(id);
  };

  const send = async (): Promise<void> => {
    const message = draft.trim();
    if (message === "" || pending || threadId === "") return;
    streamAbort.current?.abort();
    const controller = new AbortController();
    streamAbort.current = controller;
    setPending(true);
    setSendError(null);
    try {
      if (resolved === undefined) {
        throw new Error("No backend available - is staffd reachable?");
      }
      if (temporary) {
        setEntries((prev) => [
          ...prev,
          { kind: "user", id: crypto.randomUUID(), content: message },
        ]);
      }
      if (resolved.kind === "opencode") {
        const res = await api.chat({
          thread_id: threadId,
          message,
          agent: `opencode:${resolved.name}`,
          mode: "sync",
        });
        if ("reply" in res) {
          appendReply(
            res.backend,
            res.reply,
            false,
            "opencode replies are not persisted to thread history",
          );
        } else {
          appendReply(`opencode:${resolved.name}`, "(unexpected response shape)", false);
        }
      } else if (resolved.kind === "model" && !temporary) {
        const streamId = crypto.randomUUID();
        let tokens = "";
        let finalText: string | null = null;
        setEntries((prev) => [
          ...prev,
          { kind: "streaming", id: streamId, backend: resolved.name, content: "" },
        ]);
        reloadMessages();
        try {
          for await (const event of chatStream(
            { thread_id: threadId, message, agent: resolved.name, mode: "sync" },
            controller.signal,
          )) {
            if (event.event === "token") {
              tokens += event.text;
              setEntries((prev) =>
                prev.map((entry) =>
                  entry.kind === "streaming" && entry.id === streamId
                    ? { ...entry, content: tokens }
                    : entry,
                ),
              );
            } else if (event.event === "final") {
              finalText = event.result ?? tokens;
              break;
            } else {
              throw new Error(event.detail);
            }
          }
          if (controller.signal.aborted) return;
          if (finalText !== null) {
            const content = finalText;
            setEntries((prev) =>
              prev.map((entry) =>
                entry.kind === "streaming" && entry.id === streamId
                  ? {
                      kind: "reply",
                      id: entry.id,
                      backend: entry.backend,
                      content,
                      persisted: true,
                    }
                  : entry,
              ),
            );
            reloadMessages();
          }
        } finally {
          if (finalText === null) {
            setEntries((prev) => prev.filter((entry) => entry.id !== streamId));
          }
        }
      } else if (resolved.kind === "model") {
        const res = await api.chat({
          thread_id: threadId,
          message,
          agent: resolved.name,
          mode: "sync",
          ephemeral: temporary,
        });
        if ("result" in res) appendReply(resolved.name, res.result ?? "", !temporary);
      } else if (!temporary && mode === "background") {
        const res = await api.chat({
          thread_id: threadId,
          message,
          agent: resolved.name,
          mode: "background",
        });
        if ("job_id" in res) {
          setEntries((prev) => [
            ...prev,
            { kind: "job", id: crypto.randomUUID(), jobId: res.job_id, threadId: res.thread_id },
          ]);
        }
        reloadMessages();
      } else {
        const res = await api.chat({
          thread_id: threadId,
          message,
          agent: resolved.name,
          mode: "sync",
          ephemeral: temporary,
        });
        if ("result" in res) appendReply(resolved.name, res.result ?? "", !temporary);
        if (!temporary) reloadMessages();
      }
      setDraft("");
    } catch (err) {
      if (isAbortError(err) || controller.signal.aborted) return;
      setSendError(isApiError(err) && err.status === 400 ? err.detail : describeError(err));
    } finally {
      setPending(false);
    }
  };

  const onComposerKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>): void => {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void send();
    }
  };

  return (
    <>
      <PageHeader title="Chat" />
      {!connected ? (
        <div className="page">
          <EmptyState
            title="Not connected"
            hint="Connect with your staffd API token to chat with staff agents, local models and opencode agents."
            action={
              <Button variant="primary" onClick={openModal}>
                Connect
              </Button>
            }
          />
        </div>
      ) : (
        <div className="chat">
          <div className="chat__controls">
            <BackendPicker
              options={options}
              value={resolved?.key ?? ""}
              onChange={setBackendKey}
              disabled={options.length === 0}
            />
            {resolved?.kind === "staff" && !temporary && (
              <Segmented options={MODE_OPTIONS} value={mode} onChange={setMode} ariaLabel="Chat mode" />
            )}
            {temporary && <span className="chat__mode-note">Temporary chats are sync-only</span>}
            {!temporary && resolved !== undefined && resolved.kind !== "staff" && (
              <span className="chat__mode-note">sync only</span>
            )}
            <label className="toggle" title="Run without saving to the thread checkpoint">
              <input
                type="checkbox"
                checked={temporary}
                onChange={(event) => toggleTemporary(event.target.checked)}
                disabled={pending}
              />
              Temporary
            </label>
            <Switch checked={speakReplies} onChange={toggleSpeakReplies} label="Speak replies" />
            <span className="toolbar__spacer" />
            <label className="field field--inline">
              <span className="field__label">thread</span>
              <input
                className="input input--mono thread-input"
                aria-label="Thread id"
                value={threadInput}
                onChange={(event) => setThreadInput(event.target.value)}
                onBlur={commitThread}
                onKeyDown={(event) => {
                  if (event.key === "Enter") {
                    event.preventDefault();
                    commitThread();
                  }
                }}
              />
            </label>
            <Button variant="ghost" onClick={startNewThread} title="New thread" aria-label="New thread">
              <Plus size={13} aria-hidden="true" />
            </Button>
            {!temporary && (
              <Button
                variant="ghost"
                onClick={messages.reload}
                title="Refresh thread"
                aria-label="Refresh thread"
              >
                <RotateCw
                  size={12}
                  className={messages.refreshing ? "spin" : undefined}
                  aria-hidden="true"
                />
              </Button>
            )}
          </div>

          <div className="chat__thread">
            <ChatThread
              threadId={threadId}
              messages={messages}
              entries={entries}
              temporary={temporary}
              onJobFinished={handleJobFinished}
              speech={{ speakingKey, speak, stop: stopSpeaking }}
            />
          </div>

          <div className="chat__composer">
            {temporary && (
              <p className="chat__notice">Temporary - this conversation is not saved.</p>
            )}
            <form
              className="composer"
              onSubmit={(event) => {
                event.preventDefault();
                void send();
              }}
            >
              <textarea
                className="input composer__input"
                placeholder="Message staffd…"
                aria-label="Message"
                rows={3}
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={onComposerKeyDown}
                disabled={pending}
              />
              <div className="composer__row">
                <button
                  type="button"
                  className={`mic-btn${recorder.recording ? " mic-btn--recording" : ""}`}
                  onClick={recorder.toggle}
                  aria-pressed={recorder.recording}
                  aria-label={recorder.recording ? "Stop recording" : "Record voice message"}
                  disabled={pending || recorder.transcribing || !recorder.supported}
                  title={
                    recorder.supported
                      ? undefined
                      : "Voice input needs MediaRecorder and a secure context"
                  }
                >
                  {recorder.recording ? (
                    <Square size={10} fill="currentColor" aria-hidden="true" />
                  ) : (
                    <Mic size={13} aria-hidden="true" />
                  )}
                </button>
                {recorder.recording && (
                  <span className="mic-status">
                    <span className="mic-dot" aria-hidden="true" />
                    {elapsedClock(recorder.elapsed)}
                  </span>
                )}
                {recorder.transcribing && (
                  <span className="mic-status mono">
                    <LoaderCircle size={11} className="spin" aria-hidden="true" /> transcribing...
                  </span>
                )}
                <span className="composer__hint">Enter to send · Shift+Enter for a newline</span>
                <span className="toolbar__spacer" />
                {pending && <span className="composer__pending">waiting…</span>}
                <Button variant="primary" type="submit" disabled={pending || draft.trim() === ""}>
                  Send
                </Button>
              </div>
              {recorder.error !== null && <p className="form-error">{recorder.error}</p>}
              {speechError !== null && <p className="speech-note">{speechError}</p>}
              {sendError !== null && (
                <p className="form-error" role="alert">
                  {sendError}
                </p>
              )}
            </form>
          </div>
        </div>
      )}
    </>
  );
}
