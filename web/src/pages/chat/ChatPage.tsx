import { useCallback, useEffect, useMemo, useState, type KeyboardEvent } from "react";
import { Plus, RotateCw } from "lucide-react";
import { api, describeError, isApiError, type JobDetail } from "../../api";
import { useAuth } from "../../auth/AuthContext";
import { Button } from "../../components/Button";
import { PageHeader } from "../../components/PageHeader";
import { Segmented, type SegmentedOption } from "../../components/Segmented";
import { EmptyState } from "../../components/StateViews";
import { useResource } from "../../lib/hooks";
import { newThreadId } from "../../lib/ids";
import { BackendPicker, backendOptions } from "./BackendPicker";
import { ChatThread } from "./ChatThread";
import type { LocalEntry } from "./chatTypes";

type ChatMode = "sync" | "background";

const MODE_OPTIONS: readonly SegmentedOption<ChatMode>[] = [
  { value: "sync", label: "sync" },
  { value: "background", label: "background (job)" },
];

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

  const [threadInput, setThreadInput] = useState(() => newThreadId());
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

  useEffect(() => {
    setEntries([]);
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
      } else if (resolved.kind === "model") {
        const res = await api.chat({
          thread_id: threadId,
          message,
          agent: resolved.name,
          mode: "sync",
          ephemeral: temporary,
        });
        if ("result" in res) appendReply(resolved.name, res.result ?? "", !temporary);
        if (!temporary) reloadMessages();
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
                <span className="composer__hint">Enter to send · Shift+Enter for a newline</span>
                <span className="toolbar__spacer" />
                {pending && <span className="composer__pending">waiting…</span>}
                <Button variant="primary" type="submit" disabled={pending || draft.trim() === ""}>
                  Send
                </Button>
              </div>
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
