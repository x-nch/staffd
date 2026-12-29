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
    : ["localhost", "127.0.0.1"].includes(window.location.hostname)
      ? "http://127.0.0.1:4700"
      : "/api"; // remote devices (phone on the LAN) go through the vite proxy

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
  prompt: string;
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
  total: number;
  limit: number;
  offset: number;
}

export interface JobResponse {
  job: JobDetail;
}

/** One tool call recorded on a model turn. */
export interface TraceToolCall {
  tool: string;
  args?: Record<string, unknown>;
}

/** One ordered model turn from GET /jobs/{id}/trace. */
export interface TraceTurn {
  turn: number;
  role: string | null;
  model: string | null;
  provider: string | null;
  completion: string | null;
  tool_calls: TraceToolCall[];
  latency_ms: number | null;
  created_at: string;
}

/** One durable job event from GET /jobs/{id}/trace. */
export interface TraceEvent {
  seq: number;
  kind: string;
  payload: Record<string, unknown>;
  created_at: string;
}

/** GET /jobs/{id}/trace - the job plus its ordered turns and events. */
export interface JobTraceResponse {
  job: JobSummary;
  turns: TraceTurn[];
  events: TraceEvent[];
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

export type GraphNodeKind = "supervisor" | "staff" | "pod" | "assistant" | "approval";
export type GraphEdgeKind = "route" | "member";
export type GraphModelProvider = "llm-stack" | "cloud";

export interface GraphNode {
  id: string;
  kind: GraphNodeKind;
  label: string;
  mission: string;
  pod: string | null;
  model_role: string | null;
  pipeline: string | null;
  members: string[];
}

export interface GraphEdge {
  source: string;
  target: string;
  kind: GraphEdgeKind;
}

export interface GraphModelRole {
  model: string;
  provider: GraphModelProvider;
  local_only: boolean;
  cost_tier: number;
  fallback: string[];
}

/** GET /graph - staff topology plus the configured model-routing table. */
export interface GraphResponse {
  nodes: GraphNode[];
  edges: GraphEdge[];
  model_roles: Record<string, GraphModelRole>;
}

/** One failure recorded on a circuit-breaker endpoint (GET /graph/health). */
export interface CircuitLastFailure {
  model: string;
  latency_ms: number;
  reason: string;
  at: string;
}

/** One circuit-breaker tracked endpoint (GET /graph/health). */
export interface CircuitEndpointHealth {
  key: string;
  provider: string;
  model: string;
  state: "closed" | "half-open" | "open";
  failures: number;
  calls: number;
  cooldown_remaining_s: number;
  last_failures: CircuitLastFailure[];
}

/** GET /graph/health - per-endpoint circuit-breaker state plus per-model cost. */
export interface GraphHealthResponse {
  endpoints: CircuitEndpointHealth[];
  model_cost_usd: Record<string, number>;
}

export interface CancelResponse {
  cancelled: boolean;
}

export interface DeliveredResponse {
  delivered: true;
}

export interface ResumeResponse {
  job_id: string;
  status: string;
  result?: string | null;
}

export interface ApprovalInfoResponse {
  job_id: string;
  action: string;
  draft: string;
  draft_slug: string | null;
  content: string;
}

export interface ApprovalDraftRequest {
  content: string;
}

export interface ApprovalDraftResponse {
  content: string;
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

/** Budget caps in USD; 0 means the cap is disabled. */
export interface SpendBudget {
  daily_usd: number;
  monthly_usd: number;
  job_usd: number;
}

/** One row of the recent spend ledger (GET /spend). */
export interface SpendRecord {
  ts: string;
  scope: string;
  role: string;
  provider: string;
  model: string;
  input_tokens: number;
  output_tokens: number;
  cost_usd: number;
}

export interface SpendResponse {
  budget: SpendBudget;
  today_usd: number;
  month_usd: number;
  by_role_today: Record<string, number>;
  recent: SpendRecord[];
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
 * GET /voice/state - the loop's published state plus the current control
 * values. When the loop has been silent for more than 60s the server returns
 * {"state":"stopped","stale_s":N} merged over the last published data.
 */
export interface VoiceStateResponse {
  state: VoiceStateName;
  last_transcript?: string;
  last_reply?: string;
  timings?: VoiceTimings;
  updated_at?: string;
  stale_s?: number;
  control?: VoiceControl;
}

/** The voice loop's control knobs as stored in voice-control.json. */
export interface VoiceControl {
  muted?: boolean;
  /** Voice activity detection; false records fixed 8s windows. */
  vad?: boolean;
  /** Wake phrase; "" means always listening. */
  wake?: string;
}

/** POST /voice/control - the merged control object. */
export type VoiceControlResponse = VoiceControl;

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

/** One server-sent event from POST /chat/stream. */
export type ChatStreamEvent =
  | { event: "token"; text: string }
  | { event: "final"; result: string | null; thread_id: string }
  | { event: "error"; detail: string };

/** Union of the SSE payloads emitted by /run/stream and /chat/stream. */
export type StreamEvent = RunStreamEvent | ChatStreamEvent;

/* --- job events (SSE) --- */

/** One durable job event frame from GET /jobs/{id}/events. */
export interface JobEventFrame {
  seq: number;
  job_id: string;
  kind: string;
  payload: unknown;
  created_at: string;
}

/** Terminal frame emitted once the job reaches a terminal state. */
export interface JobEventDone {
  event: "done";
  seq: number;
}

/** A frame yielded by the jobEvents stream. */
export type JobEvent = JobEventFrame | JobEventDone;

/** Payload of a "status" job event, transcribed from JobStore.set_status. */
export interface JobStatusEventPayload {
  status: JobStatus;
  draft_slug: string | null;
  error: string | null;
}

/** True when an event payload carries the status/draft/error fields. */
export function isJobStatusEventPayload(payload: unknown): payload is JobStatusEventPayload {
  if (typeof payload !== "object" || payload === null) return false;
  return typeof (payload as Record<string, unknown>)["status"] === "string";
}

/** ChatRequest without the `ephemeral` flag - /chat/stream always persists. */
export type ChatStreamInput = Omit<ChatInput, "ephemeral">;

/* --- CRM deals --- */

/** One row of the deals table (GET /crm/deals, GET /crm/deals/{id}). */
export interface Deal {
  id: string;
  title: string;
  company_id: string | null;
  contact_id: string | null;
  stage: string;
  status: string;
  value_usd: number;
  notes: string;
  created_at: string;
  updated_at: string;
}

/** One row of the activities table returned by GET /crm/deals/{id}. */
export interface DealActivity {
  id: number;
  deal_id: string | null;
  company_id: string | null;
  kind: string;
  summary: string;
  created_at: string;
}

/** POST /crm/deals - transcribed from CreateDealRequest in api.py. */
export interface CreateDealRequest {
  title: string;
  company_id?: string | null;
  contact_id?: string | null;
  stage?: string;
  value_usd?: number;
  notes?: string;
}

export interface DealsResponse {
  deals: Deal[];
}

export interface DealCreatedResponse {
  deal: Deal;
}

export interface DealDetailResponse {
  deal: Deal;
  activities: DealActivity[];
}

export interface ListDealsParams {
  status?: string;
  stage?: string;
}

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
      case 400:
        if (bodyCode(err.body) === "budget_exceeded") {
          return `400 - budget exceeded${err.detail ? ` (${err.detail})` : ""}`;
        }
        return `400 - ${err.detail}`;
      case 402:
        if (bodyCode(err.body) === "budget_exceeded") {
          return `402 - budget exceeded${err.detail ? ` (${err.detail})` : ""}`;
        }
        return `402 - ${err.detail}`;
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
  method?: "GET" | "POST" | "PUT";
  body?: unknown;
  signal?: AbortSignal;
  /** Explicit token (used by the connect modal) instead of the stored one. */
  token?: string;
  /** Do not fire the global 401 handler (token probes, public routes). */
  suppressUnauthorized?: boolean;
}

function bodyCode(body: unknown): string | null {
  if (typeof body === "object" && body !== null && "code" in body) {
    const code = (body as { code: unknown }).code;
    if (typeof code === "string") return code;
  }
  return null;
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
/* SSE parsing for /run/stream and /chat/stream                        */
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

function toStreamEvent(raw: string): StreamEvent | null {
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
    case "token": {
      const text = record["text"];
      return typeof text === "string" ? { event: "token", text } : null;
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
        detail: typeof detail === "string" ? detail : "the stream failed",
      };
    }
    default:
      return null;
  }
}

function toJobEvent(raw: string): JobEvent | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw) as unknown;
  } catch {
    return null;
  }
  if (typeof parsed !== "object" || parsed === null) return null;
  const record = parsed as Record<string, unknown>;
  if (record["event"] === "done") {
    const seq = record["seq"];
    return typeof seq === "number" ? { event: "done", seq } : null;
  }
  const seq = record["seq"];
  const jobId = record["job_id"];
  const kind = record["kind"];
  const payload = record["payload"];
  const createdAt = record["created_at"];
  if (
    typeof seq !== "number" ||
    typeof jobId !== "string" ||
    typeof kind !== "string" ||
    typeof createdAt !== "string"
  ) {
    return null;
  }
  return { seq, job_id: jobId, kind, payload, created_at: createdAt };
}

/** POST a streaming endpoint and yield its parsed SSE events. */
async function* streamEvents(
  path: string,
  body: unknown,
  signal?: AbortSignal,
): AsyncGenerator<StreamEvent> {
  const res = await requestRaw(path, { method: "POST", body, signal });
  if (!res.ok || res.body === null) {
    const parsed = await parseBody(res);
    throw new ApiError(res.status, detailOf(parsed, `${res.status} ${res.statusText}`), parsed);
  }
  for await (const frame of sseData(res.body)) {
    const event = toStreamEvent(frame);
    if (event !== null) yield event;
  }
}

/* ------------------------------------------------------------------ */
/* Endpoints                                                           */
/* ------------------------------------------------------------------ */

export interface ListJobsParams {
  status?: JobStatus;
  undelivered?: boolean;
  agent?: string;
  origin?: string;
  limit?: number;
  offset?: number;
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

  graph: (signal?: AbortSignal): Promise<GraphResponse> => request("/graph", { signal }),

  /** GET /graph/health - per-endpoint circuit-breaker state plus per-model cost. */
  graphHealth: (signal?: AbortSignal): Promise<GraphHealthResponse> =>
    request("/graph/health", { signal }),

  /**
   * GET /agents with an explicit candidate token - the connect modal's
   * validation probe. Never fires the global 401 handler.
   */
  probeToken: (token: string): Promise<AgentsResponse> =>
    request("/agents", { token, suppressUnauthorized: true }),

  listJobs: (params: ListJobsParams = {}, signal?: AbortSignal): Promise<JobsResponse> => {
    const query = new URLSearchParams();
    if (params.status !== undefined) query.set("status", params.status);
    if (params.undelivered === true) query.set("undelivered", "true");
    if (params.agent !== undefined) query.set("agent", params.agent);
    if (params.origin !== undefined) query.set("origin", params.origin);
    if (params.limit !== undefined) query.set("limit", String(params.limit));
    if (params.offset !== undefined) query.set("offset", String(params.offset));
    const qs = query.toString();
    return request(`/jobs${qs === "" ? "" : `?${qs}`}`, { signal });
  },

  /** GET /jobs/{id} */
  getJob: (id: string, signal?: AbortSignal): Promise<JobResponse> =>
    request(`/jobs/${encodeURIComponent(id)}`, { signal }),

  /** GET /jobs/{id}/trace - the ordered model turns and events for a job. */
  jobTrace: (id: string, signal?: AbortSignal): Promise<JobTraceResponse> =>
    request(`/jobs/${encodeURIComponent(id)}/trace`, { signal }),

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

  /** GET /jobs/{id}/approval */
  getApproval: (id: string, signal?: AbortSignal): Promise<ApprovalInfoResponse> =>
    request(`/jobs/${encodeURIComponent(id)}/approval`, { signal }),

  /** PUT /jobs/{id}/approval/draft */
  updateApprovalDraft: (
    id: string,
    body: ApprovalDraftRequest,
    signal?: AbortSignal,
  ): Promise<ApprovalDraftResponse> =>
    request(`/jobs/${encodeURIComponent(id)}/approval/draft`, {
      method: "PUT",
      body,
      signal,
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

  /** GET /spend - budget caps, totals, and the recent spend ledger */
  spend: (signal?: AbortSignal): Promise<SpendResponse> => request("/spend", { signal }),

  /** GET /crm/deals?status=&stage= */
  listDeals: (params: ListDealsParams = {}, signal?: AbortSignal): Promise<DealsResponse> => {
    const query = new URLSearchParams();
    if (params.status !== undefined && params.status !== "") query.set("status", params.status);
    if (params.stage !== undefined && params.stage !== "") query.set("stage", params.stage);
    const qs = query.toString();
    return request(`/crm/deals${qs === "" ? "" : `?${qs}`}`, { signal });
  },

  /** POST /crm/deals - 201 with the created deal */
  createDeal: (body: CreateDealRequest): Promise<DealCreatedResponse> =>
    request("/crm/deals", { method: "POST", body }),

  /** GET /crm/deals/{id} - deal plus its activities, or 404 */
  getDeal: (id: string, signal?: AbortSignal): Promise<DealDetailResponse> =>
    request(`/crm/deals/${encodeURIComponent(id)}`, { signal }),

  /** GET /metrics - Prometheus exposition text */
  metrics: (signal?: AbortSignal): Promise<string> => requestText("/metrics", { signal }),

  /** POST /admin/reload */
  adminReload: (): Promise<ReloadResponse> =>
    request("/admin/reload", { method: "POST" }),

  /** GET /voice/state - the voice loop's published state */
  voiceState: (signal?: AbortSignal): Promise<VoiceStateResponse> =>
    request("/voice/state", { signal }),

  /** POST /voice/control - partial merge of the control knobs the loop polls */
  setVoiceControl: (control: VoiceControlRequestBody): Promise<VoiceControlResponse> =>
    request("/voice/control", { method: "POST", body: control }),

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
  for await (const event of streamEvents("/run/stream", body, signal)) {
    if (event.event !== "token") yield event;
  }
}

/**
 * POST /chat/stream - yields the parsed SSE events for a local chat model.
 * Aborts with the given signal; the server persists the turn as a delivered job.
 */
export async function* chatStream(
  body: ChatStreamInput,
  signal?: AbortSignal,
): AsyncGenerator<ChatStreamEvent> {
  for await (const event of streamEvents("/chat/stream", body, signal)) {
    if (event.event === "token" || event.event === "final" || event.event === "error") {
      yield event;
    }
  }
}

/**
 * GET /jobs/{id}/events - yields durable job status events, ending with a
 * `done` frame once the job reaches a terminal state. `after_seq` resumes the
 * tail from the last seen sequence number. Aborts with the given signal.
 */
export async function* jobEvents(
  jobId: string,
  options: { after_seq?: number; signal?: AbortSignal } = {},
): AsyncGenerator<JobEvent> {
  const query = new URLSearchParams();
  if (options.after_seq !== undefined) query.set("after_seq", String(options.after_seq));
  const qs = query.toString();
  const res = await requestRaw(
    `/jobs/${encodeURIComponent(jobId)}/events${qs === "" ? "" : `?${qs}`}`,
    { signal: options.signal },
  );
  if (!res.ok || res.body === null) {
    const parsed = await parseBody(res);
    throw new ApiError(res.status, detailOf(parsed, `${res.status} ${res.statusText}`), parsed);
  }
  for await (const frame of sseData(res.body)) {
    const event = toJobEvent(frame);
    if (event !== null) yield event;
  }
}
