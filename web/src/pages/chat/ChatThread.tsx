import { Square, Volume2 } from "lucide-react";
import type { JobDetail, MessageRole, ThreadMessagesResponse } from "../../api";
import { ErrorPanel } from "../../components/StateViews";
import type { ResourceState } from "../../lib/hooks";
import { visibleEntries } from "./conversation";
import { JobCard } from "./JobCard";
import type { LocalEntry, LocalReply } from "./chatTypes";

export interface SpeechControls {
  speakingKey: string | null;
  speak: (text: string, key: string) => void;
  stop: () => void;
}

function SpeakButton({
  speaking,
  onClick,
  disabled,
}: {
  speaking: boolean;
  onClick: () => void;
  disabled: boolean;
}) {
  return (
    <button
      type="button"
      className={`speak-btn${speaking ? " speak-btn--active" : ""}`}
      onClick={onClick}
      disabled={disabled}
      aria-label={speaking ? "Stop speaking" : "Speak message"}
      title={speaking ? "Stop speaking" : "Speak message"}
    >
      {speaking ? (
        <Square size={9} fill="currentColor" aria-hidden="true" />
      ) : (
        <Volume2 size={11} aria-hidden="true" />
      )}
    </button>
  );
}

function MessageBubble({
  role,
  content,
  speech,
  speechKey,
}: {
  role: MessageRole;
  content: string;
  speech: SpeechControls;
  speechKey: string;
}) {
  if (role === "tool") {
    return (
      <details className="tool-block">
        <summary className="tool-block__summary">tool output</summary>
        <pre className="tool-block__body">{content}</pre>
      </details>
    );
  }
  if (role === "system" || role === "other") {
    return (
      <div className="msg msg--system">
        <span className="msg__chip">{role}</span>
        <div className="msg__bubble">{content}</div>
      </div>
    );
  }
  const isUser = role === "user";
  const speaking = !isUser && speech.speakingKey === speechKey;
  return (
    <div className={`msg ${isUser ? "msg--user" : "msg--assistant"}`}>
      {!isUser && (
        <div className="msg__meta">
          <span className="msg__chip">assistant</span>
          <SpeakButton
            speaking={speaking}
            onClick={() => (speaking ? speech.stop() : speech.speak(content, speechKey))}
            disabled={content.trim() === ""}
          />
        </div>
      )}
      <div className="msg__bubble">{content}</div>
    </div>
  );
}

function ReplyBubble({ entry, speech }: { entry: LocalReply; speech: SpeechControls }) {
  const key = `reply-${entry.id}`;
  const speaking = speech.speakingKey === key;
  return (
    <div className="msg msg--assistant">
      <div className="msg__meta">
        <span className="msg__chip">{entry.backend}</span>
        {entry.note !== undefined && <span className="msg__note">{entry.note}</span>}
        <SpeakButton
          speaking={speaking}
          onClick={() => (speaking ? speech.stop() : speech.speak(entry.content, key))}
          disabled={entry.content.trim() === ""}
        />
      </div>
      <div className="msg__bubble">{entry.content === "" ? "(empty reply)" : entry.content}</div>
    </div>
  );
}

function ThreadSkeleton() {
  return (
    <div className="thread-skeleton" aria-hidden="true">
      <span className="skeleton skeleton--bubble skeleton--bubble-left" />
      <span className="skeleton skeleton--bubble skeleton--bubble-right" />
      <span className="skeleton skeleton--bubble skeleton--bubble-left" />
    </div>
  );
}

interface ChatThreadProps {
  threadId: string;
  messages: ResourceState<ThreadMessagesResponse>;
  entries: LocalEntry[];
  /** Temporary chats never read or show persisted history. */
  temporary: boolean;
  onJobFinished: (job: JobDetail) => void;
  speech: SpeechControls;
}

/**
 * Conversation view: server thread history first, then session-local entries.
 * Persisted local replies are hidden once the same content appears in history.
 */
export function ChatThread({
  threadId,
  messages,
  entries,
  temporary,
  onJobFinished,
  speech,
}: ChatThreadProps) {
  const history = temporary ? [] : (messages.data?.messages ?? []);
  const shown = visibleEntries(history, entries);

  if (!temporary && messages.data === null && messages.loading) return <ThreadSkeleton />;
  if (!temporary && messages.data === null && messages.error !== null) {
    return <ErrorPanel message={messages.error} onRetry={messages.reload} />;
  }

  return (
    <>
      {history.map((message, index) => (
        <MessageBubble
          key={`history-${index}-${message.role}`}
          role={message.role}
          content={message.content}
          speech={speech}
          speechKey={`history-${index}`}
        />
      ))}
      {shown.map((entry) => {
        if (entry.kind === "reply") return <ReplyBubble key={entry.id} entry={entry} speech={speech} />;
        if (entry.kind === "job") return <JobCard key={entry.id} jobId={entry.jobId} onFinished={onJobFinished} />;
        return (
          <div key={entry.id} className="msg msg--user">
            <div className="msg__bubble">{entry.content}</div>
          </div>
        );
      })}
      {history.length === 0 && shown.length === 0 && (
        <p className="chat__empty">
          {temporary ? (
            "Temporary conversation - messages appear here but are not saved."
          ) : (
            <>
              No messages on <span className="mono">{threadId}</span> yet - send one below.
            </>
          )}
        </p>
      )}
    </>
  );
}
