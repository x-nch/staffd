import type { ThreadMessage } from "../../api";
import type { LocalEntry } from "./chatTypes";

/**
 * Session-local entries that are not already represented in thread history:
 * a persisted reply is hidden once the same content shows up in history.
 */
export function visibleEntries(history: ThreadMessage[], entries: LocalEntry[]): LocalEntry[] {
  const assistantContents = new Set(
    history.filter((message) => message.role === "assistant").map((message) => message.content),
  );
  return entries.filter(
    (entry) => entry.kind !== "reply" || !entry.persisted || !assistantContents.has(entry.content),
  );
}

export interface SpeakableMessage {
  /** Stable key across renders: `history-<index>` or `reply-<entry id>`. */
  key: string;
  content: string;
}

/** Assistant messages in display order, keyed for speak-state tracking. */
export function speakableMessages(
  history: ThreadMessage[],
  entries: LocalEntry[],
): SpeakableMessage[] {
  const items: SpeakableMessage[] = [];
  history.forEach((message, index) => {
    if (message.role === "assistant" && message.content.trim() !== "") {
      items.push({ key: `history-${index}`, content: message.content });
    }
  });
  for (const entry of visibleEntries(history, entries)) {
    if (entry.kind === "reply" && entry.content.trim() !== "") {
      items.push({ key: `reply-${entry.id}`, content: entry.content });
    }
  }
  return items;
}
