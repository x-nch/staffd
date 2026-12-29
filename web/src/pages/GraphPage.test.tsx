import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { API_BASE, type GraphHealthResponse, type GraphResponse, type JobsResponse, type JobTraceResponse } from "../api";
import { GraphPage } from "./GraphPage";

const auth = vi.hoisted(() => ({
  token: "live-test-token" as string | null,
  openModal: vi.fn(),
}));

vi.mock("../auth/AuthContext", () => ({
  useAuth: () => ({
    ...auth,
    connected: auth.token !== null,
    modalOpen: false,
    authError: null,
    closeModal: vi.fn(),
    saveToken: vi.fn(),
    disconnect: vi.fn(),
  }),
}));

const GRAPH: GraphResponse = {
  nodes: [
    {
      id: "supervisor",
      kind: "supervisor",
      label: "supervisor",
      mission: "Plan and route work to staff.",
      pod: null,
      model_role: "supervisor",
      pipeline: null,
      members: [],
    },
    {
      id: "architect",
      kind: "staff",
      label: "architect",
      mission: "Design the engineering approach.",
      pod: "eng_pod",
      model_role: "architect",
      pipeline: null,
      members: [],
    },
    {
      id: "eng_pod",
      kind: "pod",
      label: "eng_pod",
      mission: "Build, test, review and deploy-prep.",
      pod: null,
      model_role: "pod_supervisor",
      pipeline: "eng",
      members: ["architect"],
    },
    {
      id: "growth_pod",
      kind: "pod",
      label: "growth_pod",
      mission: "Growth, brand and demand.",
      pod: null,
      model_role: "pod_supervisor",
      pipeline: "growth",
      members: ["market_intel", "seo_docs", "media", "brand_guard", "social", "growth_paid"],
    },
    ...(["market_intel", "seo_docs", "media", "brand_guard", "social", "growth_paid"] as const).map(
      (id): GraphResponse["nodes"][number] => ({
        id,
        kind: "staff",
        label: id,
        mission: `${id} mission`,
        pod: "growth_pod",
        model_role: id,
        pipeline: null,
        members: [],
      }),
    ),
    {
      id: "intent_miner",
      kind: "staff",
      label: "intent_miner",
      mission: "Classify the user's intent.",
      pod: null,
      model_role: "intent_miner",
      pipeline: null,
      members: [],
    },
    {
      id: "support",
      kind: "staff",
      label: "support",
      mission: "Handle customer support triage.",
      pod: null,
      model_role: "support",
      pipeline: null,
      members: [],
    },
    {
      id: "assistant",
      kind: "assistant",
      label: "assistant",
      mission: "Direct chat-model path.",
      pod: null,
      model_role: null,
      pipeline: null,
      members: [],
    },
    {
      id: "approval",
      kind: "approval",
      label: "approval",
      mission: "Human approval gate.",
      pod: null,
      model_role: null,
      pipeline: null,
      members: [],
    },
  ],
  edges: [
    { source: "supervisor", target: "eng_pod", kind: "route" },
    { source: "eng_pod", target: "architect", kind: "member" },
    { source: "supervisor", target: "assistant", kind: "route" },
    { source: "supervisor", target: "approval", kind: "route" },
  ],
  model_roles: {
    supervisor: {
      model: "qwen3-14b",
      provider: "llm-stack",
      local_only: false,
      cost_tier: 0,
      fallback: ["supervisor-local"],
    },
    architect: {
      model: "ornith",
      provider: "llm-stack",
      local_only: true,
      cost_tier: 0,
      fallback: ["supervisor-local"],
    },
    pod_supervisor: {
      model: "qwen3-14b",
      provider: "llm-stack",
      local_only: false,
      cost_tier: 0,
      fallback: ["supervisor-local"],
    },
    intent_miner: {
      model: "ornith",
      provider: "llm-stack",
      local_only: true,
      cost_tier: 0,
      fallback: [],
    },
    support: {
      model: "ornith",
      provider: "llm-stack",
      local_only: true,
      cost_tier: 0,
      fallback: [],
    },
    "supervisor-local": {
      model: "nemotron",
      provider: "llm-stack",
      local_only: true,
      cost_tier: 0,
      fallback: [],
    },
  },
};

const JOBS: JobsResponse = {
  jobs: [
    {
      id: "job-1",
      thread_id: "thread-1",
      agent: "revenue_pod",
      origin: "",
      status: "done",
      draft_slug: null,
      delivered: false,
      created_at: "2026-12-28T10:00:00Z",
      prompt: "smoke test",
    },
    {
      id: "job-2",
      thread_id: "thread-2",
      agent: "cs_pod",
      origin: "",
      status: "done",
      draft_slug: null,
      delivered: false,
      created_at: "2026-12-28T11:00:00Z",
      prompt: "another job",
    },
  ],
  total: 2,
  limit: 20,
  offset: 0,
};

const HEALTH: GraphHealthResponse = {
  endpoints: [
    {
      key: "llm-stack:http://127.0.0.1:8765:nemotron-3.5-super-vl",
      provider: "llm-stack",
      model: "nemotron-3.5-super-vl",
      state: "open",
      failures: 3,
      calls: 42,
      cooldown_remaining_s: 41,
      last_failures: [
        { model: "nemotron-3.5-super-vl", latency_ms: 5000, reason: "timeout", at: "2026-12-28T10:00:03Z" },
        { model: "nemotron-3.5-super-vl", latency_ms: 4800, reason: "timeout", at: "2026-12-28T10:00:02Z" },
        { model: "nemotron-3.5-super-vl", latency_ms: 4600, reason: "timeout", at: "2026-12-28T10:00:01Z" },
        { model: "nemotron-3.5-super-vl", latency_ms: 4400, reason: "timeout", at: "2026-12-28T10:00:00Z" },
      ],
    },
    {
      key: "llm-stack:http://127.0.0.1:8765:ornith",
      provider: "llm-stack",
      model: "ornith",
      state: "closed",
      failures: 1,
      calls: 100,
      cooldown_remaining_s: 0,
      last_failures: [],
    },
  ],
  model_cost_usd: {
    "nemotron-3.5-super-vl": 0.0012,
    ornith: 0.0004,
  },
};
const TRACE: JobTraceResponse = {
  job: JOBS.jobs[0]!,
  turns: [
    {
      turn: 1,
      role: "intent_miner",
      model: "ornith",
      provider: "llm-stack",
      completion: "pong",
      tool_calls: [],
      latency_ms: 772,
      created_at: "2026-12-28T10:00:01Z",
    },
    {
      turn: 2,
      role: "supervisor",
      model: "qwen3-14b",
      provider: "llm-stack",
      completion: "support",
      tool_calls: [],
      latency_ms: 1200,
      created_at: "2026-12-28T10:00:02Z",
    },
    {
      turn: 3,
      role: "support",
      model: "ornith",
      provider: "llm-stack",
      completion: "SUPPORT: triage complete",
      tool_calls: [{ tool: "gmail__search_emails", args: { query: "in:inbox" } }],
      latency_ms: 3460,
      created_at: "2026-12-28T10:00:03Z",
    },
    {
      turn: 4,
      role: "supervisor",
      model: "qwen3-14b",
      provider: "llm-stack",
      completion: "FINISH",
      tool_calls: [],
      latency_ms: 4996,
      created_at: "2026-12-28T10:00:04Z",
    },
  ],
  events: [],
};

function jsonResponse(body: unknown, status = 200): Promise<Response> {
  return Promise.resolve(
    new Response(JSON.stringify(body), {
      status,
      headers: { "Content-Type": "application/json" },
    }),
  );
}

function staffdFetch(url: string): Promise<Response> {
  const path = url.replace(API_BASE, "");
  if (path === "/graph") return jsonResponse(GRAPH);
  if (path === "/graph/health") return jsonResponse(HEALTH);
  if (path === "/jobs?limit=20") return jsonResponse(JOBS);
  const traceMatch = path.match(/^\/jobs\/([^/]+)\/trace$/);
  if (traceMatch) {
    const id = traceMatch[1];
    if (id === TRACE.job.id) return jsonResponse(TRACE);
    return jsonResponse({ detail: `no trace for ${id}` }, 404);
  }
  return jsonResponse({ detail: `unexpected ${path}` }, 404);
}

beforeEach(() => {
  vi.clearAllMocks();
  auth.token = "live-test-token";
  vi.stubGlobal("fetch", staffdFetch);
});

describe("GraphPage", () => {
  it("renders fetched topology labels and resolved model routing", async () => {
    render(<GraphPage />);

    const topology = await screen.findByRole("img", { name: "staffd agent topology" });
    expect(within(topology).getByText("supervisor")).toBeInTheDocument();
    expect(within(topology).getByText("architect")).toBeInTheDocument();

    const heading = screen.getByRole("heading", { name: "Model routing" });
    const panel = heading.closest("section") as HTMLElement;
    expect(within(panel).getAllByText("qwen3-14b").length).toBeGreaterThan(0);
  });

  it("renders the job dispatch trace: timeline and traced-node badges", async () => {
    render(<GraphPage />);

    await userEvent.click(screen.getByRole("button", { name: "Trace" }));

    // No job selected yet: a muted hint and a placeholder select.
    expect(screen.getByLabelText("Select a job to trace")).toBeInTheDocument();
    expect(screen.getByText(/Pick a recent job/)).toBeInTheDocument();

    const select = screen.getByLabelText("Select a job to trace");
    await userEvent.selectOptions(select, "job-1");

    // Timeline renders the ordered turns.
    const timeline = screen.getByRole("heading", { name: "Turn timeline" }).closest("section") as HTMLElement;
    expect(within(timeline).getByText("intent_miner", { selector: ".graph-timeline__role" })).toBeInTheDocument();
    expect(within(timeline).getByText("support", { selector: ".graph-timeline__role" })).toBeInTheDocument();
    expect(within(timeline).getAllByText("ornith").length).toBeGreaterThan(0);
    expect(within(timeline).getByText("gmail__search_emails")).toBeInTheDocument();
    expect(within(timeline).getByText("3460ms")).toBeInTheDocument();
    expect(within(timeline).getByText("FINISH")).toBeInTheDocument();

    // Traced node badge: supervisor ran twice (turns 2 and 4).
    const topology = await screen.findByRole("img", { name: "staffd agent topology" });
    expect(within(topology).getByText("2")).toBeInTheDocument();
  });

  it("expands a turn row to show the full completion and pretty-printed tool-call args JSON", async () => {
    render(<GraphPage />);

    await userEvent.click(screen.getByRole("button", { name: "Trace" }));
    const select = screen.getByLabelText("Select a job to trace");
    await userEvent.selectOptions(select, "job-1");

    const timeline = screen.getByRole("heading", { name: "Turn timeline" }).closest("section") as HTMLElement;

    expect(within(timeline).getByText("gmail__search_emails")).toBeInTheDocument();
    expect(within(timeline).queryByText(/in:inbox/)).toBeNull();
    const toggle = within(timeline).getByRole("button", { name: /Expand turn 3/ });
    expect(toggle).toHaveAttribute("aria-expanded", "false");

    await userEvent.click(toggle);

    expect(toggle).toHaveAttribute("aria-expanded", "true");
    expect(
      within(timeline).getByTestId("trace-completion-detail"),
    ).toHaveTextContent("SUPPORT: triage complete");
    const toolCalls = within(timeline).getByTestId("trace-tool-calls-detail");
    expect(toolCalls).toHaveTextContent(/in:inbox/);
    expect(toolCalls).toHaveTextContent(/"query"/);

    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    expect(within(timeline).queryByText(/in:inbox/)).toBeNull();
  });

  it("renders the model routing health ladder with real circuit-breaker state", async () => {
    render(<GraphPage />);

    const heading = await screen.findByRole("heading", { name: "Model routing health" });
    const panel = heading.closest("section") as HTMLElement;
    expect(panel).toBeInTheDocument();

    // Ladder renders a rung per fallback-ladder role.
    const rungs = within(panel).getAllByRole("button");
    expect(rungs.length).toBe(10);

    // The placeholder note is gone.
    expect(panel.textContent).not.toContain("Placeholder data");

    // Supervisor matches no endpoint: graceful empty, not fake "100 calls".
    const supervisorRung = within(panel).getByTitle("supervisor").closest("button") as HTMLElement;
    expect(supervisorRung).toHaveTextContent("qwen3-14b");
    expect(supervisorRung).toHaveTextContent("0 / 0");
    expect(supervisorRung).toHaveTextContent("—");

    // nemotron matches nemotron-3.5-super-vl by prefix: open breaker, real counts.
    const nemotronRung = within(panel).getByTitle("nemotron").closest("button") as HTMLElement;
    expect(nemotronRung).toHaveTextContent("3 / 42");
    expect(nemotronRung).toHaveTextContent("$0.0012");
    expect(nemotronRung.querySelector(".graph-health__dot--open")).not.toBeNull();

    // ornith matches exactly: closed, 1 / 100.
    const ornithRung = within(panel).getByTitle("ornith").closest("button") as HTMLElement;
    expect(ornithRung).toHaveTextContent("1 / 100");
    expect(ornithRung).toHaveTextContent("$0.0004");
    expect(ornithRung.querySelector(".graph-health__dot--closed")).not.toBeNull();

    // Clicking a rung shows real last-failure reasons (newest first, top 3).
    await userEvent.click(nemotronRung);
    expect(screen.getByRole("heading", { name: /Last failures — nemotron/ })).toBeInTheDocument();
    expect(screen.getByText("5000ms")).toBeInTheDocument();
    expect(screen.getByText("4800ms")).toBeInTheDocument();
    expect(screen.getByText("4600ms")).toBeInTheDocument();
    expect(screen.queryByText("4400ms")).toBeNull();
    expect(screen.getAllByText("timeout")).toHaveLength(3);
  });

  it("renders the growth_pod pipeline DAG with fan-out and retry badge", async () => {
    render(<GraphPage />);

    const heading = await screen.findByRole("heading", { name: "Pipelines" });
    const panel = heading.closest("section") as HTMLElement;
    const growth = within(panel).getByRole("heading", { name: "growth_pod pipeline" }).closest("section") as HTMLElement;

    expect(within(growth).getByText("market_intel", { selector: ".graph-pipeline-node__label" })).toBeInTheDocument();
    expect(within(growth).getByText("brand_guard", { selector: ".graph-pipeline-node__label" })).toBeInTheDocument();
    expect(within(growth).getByText("growth_paid", { selector: ".graph-pipeline-node__label" })).toBeInTheDocument();
    expect(within(growth).getByText("↻")).toBeInTheDocument();
    expect(growth.querySelectorAll(".graph-pipeline-edge--retry")).toHaveLength(1);
    expect(growth.querySelectorAll(".graph-pipeline-edge")).toHaveLength(7);
  });
});
