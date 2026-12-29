import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { API_BASE, type GraphResponse, type JobsResponse, type JobTraceResponse } from "../api";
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
    expect(within(panel).getByText("qwen3-14b")).toBeInTheDocument();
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

  it("renders the model routing health ladder with placeholder circuit state", async () => {
    render(<GraphPage />);

    const heading = await screen.findByRole("heading", { name: "Model routing health" });
    const panel = heading.closest("section") as HTMLElement;
    expect(panel).toBeInTheDocument();

    // Ladder renders a rung per fallback-ladder role.
    const rungs = within(panel).getAllByRole("button");
    expect(rungs.length).toBe(10);

    // Supervisor rung shows its model, closed state, zero failures, placeholder spend.
    const supervisorRung = rungs.find((r) => r.textContent?.includes("supervisor"));
    expect(supervisorRung).toBeInTheDocument();
    expect(supervisorRung).toHaveTextContent("qwen3-14b");
    expect(supervisorRung).toHaveTextContent("0 / 100");
    expect(supervisorRung).toHaveTextContent("—");

    // Clicking a rung opens the failure detail panel.
    await userEvent.click(supervisorRung!);
    expect(screen.getByRole("heading", { name: /Last failures — supervisor/ })).toBeInTheDocument();
    expect(screen.getByText("No recorded failures.")).toBeInTheDocument();
  });
});
