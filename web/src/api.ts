/**
 * Typed client for the staffd FastAPI server.
 *
 * Request bodies are generated from the live OpenAPI document
 * (`npm run gen:api` -> src/api/schema.d.ts). staffd's routes return plain
 * dicts, so its OpenAPI document does not describe responses; the response
 * contracts below are transcribed from the route handlers in
 * staffd/src/staffd/api.py and the Job model in staffd/src/staffd/jobs.py.
 */
import type { components } from "./api/schema";

/* ------------------------------------------------------------------ */
/* Base URL                                                            */
/* ------------------------------------------------------------------ */

const RAW_BASE: string =
  typeof import.meta.env.VITE_API_BASE === "string" && import.meta.env.VITE_API_BASE !== ""
    ? import.meta.env.VITE_API_BASE
    : "http://127.0.0.1:4700";

/** staffd API base URL, without a trailing slash. */
export const API_BASE: string = RAW_BASE.replace(/\/+$/, "");

/** host:port of the API, for display in the console header. */
export const API_HOST: string = (() => {
  try {
    return new URL(API_BASE).host;
  } catch {
    return API_BASE;
  }
})();

/* ------------------------------------------------------------------ */
/* Request bodies - generated from the OpenAPI schema                  */
/* ------------------------------------------------------------------ */

type Schemas = components["schemas"];

export type RunRequestBody = Schemas["RunRequest"];
export type ChatRequestBody = Schemas["ChatRequest"];
export type JobResumeRequestBody = Schemas["JobResumeRequest"];
export type ResumeRequestBody = Schemas["ResumeRequest"];

export type RunMode = "background" | "sync";

/**
 * RunRequest with `mode` narrowed to the two modes staffd implements and
 * boolean-flagged fields optional, so omitting them keeps the server default.
 */
export type RunInput = Omit<RunRequestBody, "mode" | "stream_tokens"> & {
  mode?: RunMode;
  stream_tokens?: boolean;
};
/**
 * ChatRequest with `mode` narrowed to the two modes staffd implements and
 * `ephemeral` optional (schema default false). When ephemeral is true the turn
 * runs on a checkpoint-free graph (nothing persisted) and `mode` must be
 * "sync".
 */
export type ChatInput = Omit<ChatRequestBody, "mode" | "ephemeral"> & {
  mode?: RunMode;
  ephemeral?: boolean;
};

/* ------------------------------------------------------------------ */
/* Response contracts - transcribed from the backend source            */
/* ------------------------------------------------------------------ */

export const JOB_STATUSES = [
  "queued",
  "running",
  "awaiting_approval",
  "done",
  "failed",
  "cancelled",
] as const;

export type JobStatus = (typeof JOB_STATUSES)[number];

/** One row of GET /jobs. */
export interface JobSummary {
  id: string;
  thread_id: string;
  agent: string;
  origin: string;
  status: JobStatus;
  draft_slug: string | null;
  delivered: boolean;
  created_at: string;
}

/** GET /jobs/{id} - the full Job model plus the result text. */
export interface JobDetail extends JobSummary {
  prompt: string;
  result: string | null;
  result_path: string | null;
  error: string | null;
  updated_at: string;
}

export interface JobsResponse {
  jobs: JobSummary[];
}

export interface JobResponse {
  job: JobDetail;
}

export interface HealthResponse {
  status: string;
  staff: string[];
}

export interface AgentsResponse {
  staff: string[];
  opencode: string[];
  /** Local chat models (e.g. qwen, ornith) served through the graph. */
  chat_models: string[];
}

export interface CancelResponse {
  cancelled: boolean;
}

export interface DeliveredResponse {
  delivered: true;
}

/** POST /jobs/{id}/resume - the field set varies with the resulting state. */
export interface ResumeResponse {
  job_id: string;
  status: string;
  result?: string | null;
}

export interface RunBackgroundResponse {
  job_id: string;
  thread_id: string;
  status: string;
}

export interface RunSyncResponse {
  thread_id: string;
  result: string | null;
  /** Present when the run parked on a human-in-the-loop interrupt. */
  interrupt?: unknown;
  /** True when POST /chat ran the turn on the checkpoint-free graph (ephemeral). */
  ephemeral?: boolean;
}

export type RunResponse = RunBackgroundResponse | RunSyncResponse;

export type ChatResponse =
  | RunResponse
  | { thread_id: string; backend: string; reply: string };

export type MessageRole = "user" | "assistant" | "tool" | "system" | "other";

export interface ThreadMessage {
  role: MessageRole;
  content: string;
}

export interface ThreadMessagesResponse {
  thread_id: string;
  messages: ThreadMessage[];
}

export interface ScheduleEntry {
  name: string;
  cron: string;
  enabled: boolean;
  last_run: string | null;
}

export interface ScheduleResponse {
  entries: ScheduleEntry[];
}

export interface McpResponse {
  servers: string[];
  tools: string[];
}

export interface ReloadResponse {
  toolsets: string[];
  tools: string[];
  roles: Record<string, number>;
}

/* --- voice loop --- */

export type VoiceStateName =
  | "stopped"
  | "listening"
  | "thinking"
  | "speaking"
  | "muted"
  | "idle";

/** Per-turn timings in seconds, as published by the voice loop. */
export interface VoiceTimings {
  endpoint_s?: number;
  stt_s?: number;
  think_s?: number;
  tts_s?: number;
  play_s?: number;
  total_s?: number;
}

/**
 * GET /voice/state - the loop's published state. When the loop has been
 * silent for more than 60s the server returns {"state":"stopped","stale_s":N}
 * merged over the last published data.
 */
export interface VoiceStateResponse {
  state: VoiceStateName;
  last_transcript?: string;
  last_reply?: string;
  timings?: VoiceTimings;
  updated_at?: string;
  stale_s?: number;
}

/** POST /voice/control */
export interface VoiceControlResponse {
  muted: boolean;
}

export type VoiceControlRequestBody = Schemas["VoiceControlRequest"];

/* --- audio (whisper STT / kokoro TTS via llm-stack) --- */

/** POST /audio/transcribe */
export interface TranscriptionResponse {
  text: string;
  model: string;
}

export type SynthesizeRequestBody = Schemas["SynthesizeRequest"];
/** SynthesizeRequest with the server-defaulted `speed` optional. */
export type SynthesizeInput = Omit<SynthesizeRequestBody, "speed"> & { speed?: number };

export interface AgentCardSkill {
  id: string;
  name: string;
  description: string;
  tags?: string[];
}

/** The public A2A card served at /.well-known/agent-card.json. */
export interface AgentCard {
  name: string;
  description: string;
  version: string;
  supportedInterfaces: {
    url: string;
    protocolBinding: string;
    protocolVersion: string;
  }[];
  capabilities: { streaming: boolean; pushNotifications: boolean };
  defaultInputModes: string[];
  defaultOutputModes: string[];
  skills: AgentCardSkill[];
  securitySchemes: Record<string, { httpAuthSecurityScheme: { scheme: string } }>;
  securityRequirements: Record<string, never[]>[];
}

/** One server-sent event from POST /run/stream. */
export type RunStreamEvent =
  | { event: "agent_started"; agent: string }
  | { event: "agent_finished"; agent: string }
  | { event: "tool_called"; tool: string }
  | { event: "final"; result: string | null; thread_id: string }
  | { event: "error"; detail: string };

/* ------------------------------------------------------------------ */
/* Errors                                                              */
/* ------------------------------------------------------------------ */

/** A non-2xx response from staffd, with the JSON `detail` when present. */
export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;
  readonly body: unknown;

  constructor(status: number, detail: string, body: unknown) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    this.body = body;
  }
}

export function isApiError(err: unknown): err is ApiError {
  return err instanceof ApiError;
}

export function isAbortError(err: unknown): boolean {
  return err instanceof Error && err.name === "AbortError";
}

/** Human-readable message for anything a request can throw. */
export function describeError(err: unknown): string {
  if (err instanceof ApiError) {
    switch (err.status) {
      case 401:
        return "401 - the API token was rejected";
      case 403:
        return "403 - forbidden";
      case 404:
        return `404 - ${err.detail}`;
      case 409:
        return `409 - ${err.detail}`;
      case 422:
        return `422 - ${err.detail}`;
      case 429:
        return "429 - rate limited, retry shortly";
      case 503:
        return `503 - service unavailable${err.detail ? ` (${err.detail})` : ""}`;
      default:
        return `${err.status} - ${err.detail}`;
    }
  }
  if (isAbortError(err)) return "Request cancelled";
  if (err instanceof TypeError) {
    return `Cannot reach staffd at ${API_BASE} - is it running?`;
  }
  return err instanceof Error ? err.message : String(err);
}

/* ------------------------------------------------------------------ */
/* Fetch plumbing                                                      */
/* ------------------------------------------------------------------ */

let getStoredToken: () => string | null = () => null;
let onUnauthorized: () => void = () => {};

/**
 * Wire the client to the auth layer. `getToken` is read on every request so a
 * new token takes effect without reconfiguring; `onUnauthorized` fires on any
 * 401 from a request made with the stored token.
 */
export function configureApi(options: {
  getToken: () => string | null;
  onUnauthorized?: () => void;
}): void {
  getStoredToken = options.getToken;
  onUnauthorized = options.onUnauthorized ?? (() => {});
}

interface RequestOptions {
  method?: "GET" | "POST";
  body?: unknown;
  signal?: AbortSignal;
  /** Explicit token (used by the connect modal) instead of the stored one. */
  token?: string;
  /** Do not fire the global 401 handler (token probes, public routes). */
  suppressUnauthorized?: boolean;
}

function detailOf(body: unknown, fallback: string): string {
  if (typeof body === "object" && body !== null && "detail" in body) {
    const detail = (body as { detail: unknown }).detail;
    if (typeof detail === "string") return detail;
    if (detail !== undefined) return JSON.stringify(detail);
  }
  return fallback;
}

function isFormData(value: unknown): value is FormData {
  return typeof FormData !== "undefined" && value instanceof FormData;
}

async function requestRaw(path: string, options: RequestOptions = {}): Promise<Response> {
  const headers: Record<string, string> = { Accept: "application/json" };
  const token = options.token ?? getStoredToken();
  if (token !== null) headers["Authorization"] = `Bearer ${token}`;
  // FormData sets its own multipart Content-Type (with boundary).
  if (options.body !== undefined && !isFormData(options.body)) {
    headers["Content-Type"] = "application/json";
  }
  const res = await fetch(`${API_BASE}${path}`, {
    method: options.method ?? "GET",
    headers,
    body:
      options.body === undefined
        ? undefined
        : isFormData(options.body)
          ? options.body
          : JSON.stringify(options.body),
    signal: options.signal,
  });
  if (res.status === 401 && !options.suppressUnauthorized) onUnauthorized();
  return res;
}

async function parseBody(res: Response): Promise<unknown> {
  const text = await res.text();
  if (text === "") return null;
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return text;
  }
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const res = await requestRaw(path, options);
  const body = await parseBody(res);
  if (!res.ok) {
    throw new ApiError(res.status, detailOf(body, `${res.status} ${res.statusText}`), body);
  }
  return body as T;
}

/** For text/plain endpoints (Prometheus metrics). */
async function requestText(path: string, options: RequestOptions = {}): Promise<string> {
  const res = await requestRaw(path, options);
  const text = await res.text();
  if (!res.ok) {
    let body: unknown = text;
    try {
      body = text === "" ? null : (JSON.parse(text) as unknown);
    } catch {
      // not JSON - keep the raw text
    }
    throw new ApiError(res.status, detailOf(body, `${res.status} ${res.statusText}`), body);
  }
  return text;
}

/** For binary endpoints (synthesized audio). */
async function requestBlob(path: string, options: RequestOptions = {}): Promise<Blob> {
  const res = await requestRaw(path, options);
  if (!res.ok) {
    const parsed = await parseBody(res);
    throw new ApiError(res.status, detailOf(parsed, `${res.status} ${res.statusText}`), parsed);
  }
  return res.blob();
}

/* ------------------------------------------------------------------ */
/* SSE parsing for /run/stream                                         */
/* ------------------------------------------------------------------ */

/** Yield the `data:` payload of each server-sent event frame. */
async function* sseData(stream: ReadableStream<Uint8Array>): AsyncGenerator<string> {
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      for (;;) {
        const match = /\r?\n\r?\n/.exec(buffer);
        if (match === null) break;
        const frame = buffer.slice(0, match.index);
        buffer = buffer.slice(match.index + match[0].length);
        const data = frame
          .split(/\r?\n/)
          .filter((line) => line.startsWith("data:"))
          .map((line) => line.slice(5).trimStart())
          .join("\n")
          .trim();
        if (data !== "") yield data;
      }
    }
  } finally {
    reader.releaseLock();
  }
}

function toRunStreamEvent(raw: string): RunStreamEvent | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw) as unknown;
  } catch {
    return null;
  }
  if (typeof parsed !== "object" || parsed === null) return null;
  const record = parsed as Record<string, unknown>;
  const event = typeof record["event"] === "string" ? record["event"] : "";
  switch (event) {
    case "agent_started":
    case "agent_finished": {
      const agent = record["agent"];
      if (typeof agent !== "string") return null;
      return event === "agent_started"
        ? { event: "agent_started", agent }
        : { event: "agent_finished", agent };
    }
    case "tool_called": {
      const tool = record["tool"];
      return typeof tool === "string" ? { event: "tool_called", tool } : null;
    }
    case "final": {
      const result = record["result"];
      const threadId = record["thread_id"];
      return {
        event: "final",
        result: typeof result === "string" ? result : null,
        thread_id: typeof threadId === "string" ? threadId : "",
      };
    }
    case "error": {
      const detail = record["detail"];
      return {
        event: "error",
        detail: typeof detail === "string" ? detail : "the run stream failed",
      };
    }
    default:
      return null;
  }
}

/* ------------------------------------------------------------------ */
/* Endpoints                                                           */
/* ------------------------------------------------------------------ */

export interface ListJobsParams {
  status?: JobStatus;
  undelivered?: boolean;
}

export const api = {
  /** GET /health (no auth) */
  health: (signal?: AbortSignal): Promise<HealthResponse> =>
    request("/health", { signal, suppressUnauthorized: true }),

  /** GET /.well-known/agent-card.json (no auth) */
  agentCard: (signal?: AbortSignal): Promise<AgentCard> =>
    request("/.well-known/agent-card.json", { signal, suppressUnauthorized: true }),

  /** GET /agents */
  agents: (signal?: AbortSignal): Promise<AgentsResponse> =>
    request("/agents", { signal }),

  /**
   * GET /agents with an explicit candidate token - the connect modal's
   * validation probe. Never fires the global 401 handler.
   */
  probeToken: (token: string): Promise<AgentsResponse> =>
    request("/agents", { token, suppressUnauthorized: true }),

  /** GET /jobs?status=&undelivered= */
  listJobs: (params: ListJobsParams = {}, signal?: AbortSignal): Promise<JobsResponse> => {
    const query = new URLSearchParams();
    if (params.status !== undefined) query.set("status", params.status);
    if (params.undelivered === true) query.set("undelivered", "true");
    const qs = query.toString();
    return request(`/jobs${qs === "" ? "" : `?${qs}`}`, { signal });
  },

  /** GET /jobs/{id} */
  getJob: (id: string, signal?: AbortSignal): Promise<JobResponse> =>
    request(`/jobs/${encodeURIComponent(id)}`, { signal }),

  /** POST /jobs/{id}/cancel */
  cancelJob: (id: string): Promise<CancelResponse> =>
    request(`/jobs/${encodeURIComponent(id)}/cancel`, { method: "POST" }),

  /** POST /jobs/{id}/delivered */
  markDelivered: (id: string): Promise<DeliveredResponse> =>
    request(`/jobs/${encodeURIComponent(id)}/delivered`, { method: "POST" }),

  /** POST /jobs/{id}/resume */
  resumeJob: (id: string, decision: string): Promise<ResumeResponse> =>
    request(`/jobs/${encodeURIComponent(id)}/resume`, {
      method: "POST",
      body: { decision } satisfies JobResumeRequestBody,
    }),

  /** POST /run - 202 background job or 200 sync result */
  run: (body: RunInput, signal?: AbortSignal): Promise<RunResponse> =>
    request("/run", { method: "POST", body, signal }),

  /** POST /chat */
  chat: (body: ChatInput, signal?: AbortSignal): Promise<ChatResponse> =>
    request("/chat", { method: "POST", body, signal }),

  /** GET /threads/{thread_id}/messages */
  threadMessages: (threadId: string, signal?: AbortSignal): Promise<ThreadMessagesResponse> =>
    request(`/threads/${encodeURIComponent(threadId)}/messages`, { signal }),

  /** GET /schedule */
  schedule: (signal?: AbortSignal): Promise<ScheduleResponse> =>
    request("/schedule", { signal }),

  /** GET /mcp */
  mcp: (signal?: AbortSignal): Promise<McpResponse> => request("/mcp", { signal }),

  /** GET /metrics - Prometheus exposition text */
  metrics: (signal?: AbortSignal): Promise<string> => requestText("/metrics", { signal }),

  /** POST /admin/reload */
  adminReload: (): Promise<ReloadResponse> =>
    request("/admin/reload", { method: "POST" }),

  /** GET /voice/state - the voice loop's published state */
  voiceState: (signal?: AbortSignal): Promise<VoiceStateResponse> =>
    request("/voice/state", { signal }),

  /** POST /voice/control - writes the mute toggle the voice loop polls */
  setVoiceMuted: (muted: boolean): Promise<VoiceControlResponse> =>
    request("/voice/control", {
      method: "POST",
      body: { muted } satisfies VoiceControlRequestBody,
    }),

  /** POST /audio/transcribe - multipart upload of an audio blob (whisper STT) */
  transcribeAudio: (blob: Blob): Promise<TranscriptionResponse> => {
    const form = new FormData();
    form.append("file", blob, audioFilename(blob));
    return request("/audio/transcribe", { method: "POST", body: form });
  },

  /** POST /audio/synthesize - returns the WAV audio as a blob (kokoro TTS) */
  synthesizeSpeech: (text: string): Promise<Blob> =>
    requestBlob("/audio/synthesize", {
      method: "POST",
      body: { text } satisfies SynthesizeInput,
    }),
};

/** A filename hint for the multipart upload, derived from the recorder's mime type. */
function audioFilename(blob: Blob): string {
  if (blob.type.includes("ogg")) return "voice.ogg";
  if (blob.type.includes("mp4")) return "voice.mp4";
  if (blob.type.includes("wav")) return "voice.wav";
  return "voice.webm";
}

/**
 * POST /run/stream - yields the parsed SSE events. Aborts with the given
 * signal; callers should keep any tokens already rendered.
 */
export async function* runStream(
  body: RunInput,
  signal?: AbortSignal,
): AsyncGenerator<RunStreamEvent> {
  const res = await requestRaw("/run/stream", { method: "POST", body, signal });
  if (!res.ok || res.body === null) {
    const parsed = await parseBody(res);
    throw new ApiError(res.status, detailOf(parsed, `${res.status} ${res.statusText}`), parsed);
  }
  for await (const frame of sseData(res.body)) {
    const event = toRunStreamEvent(frame);
    if (event !== null) yield event;
  }
}
