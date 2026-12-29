/** Entries that live only in the open chat session, appended after thread history. */

export interface LocalUserMessage {
  kind: "user";
  id: string;
  content: string;
}

export interface LocalReply {
  kind: "reply";
  id: string;
  /** Backend that produced the reply, e.g. "qwen" or "opencode:chief-of-staff". */
  backend: string;
  content: string;
  /** True when the reply is also written to the thread checkpoint (deduped from history). */
  persisted: boolean;
  /** Muted mono note shown next to the backend chip. */
  note?: string;
}

/** A reply whose tokens are still arriving from /chat/stream. */
export interface LocalStreamingReply {
  kind: "streaming";
  id: string;
  /** Backend whose tokens are streaming in, e.g. "qwen". */
  backend: string;
  /** Tokens received so far. */
  content: string;
}

export interface LocalJob {
  kind: "job";
  id: string;
  jobId: string;
  threadId: string;
}

export type LocalEntry = LocalReply | LocalStreamingReply | LocalJob | LocalUserMessage;
