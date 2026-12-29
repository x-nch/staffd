import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { API_BASE, type SpendResponse } from "../api";
import { SystemPage } from "./SystemPage";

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

const HEALTH = { status: "ok", staff: ["chief-of-staff", "researcher"] };
const SCHEDULE = {
  entries: [{ name: "morning", cron: "0 9 * * *", enabled: true, last_run: null }],
};
const MCP = { servers: ["am", "doc"], tools: ["am__search", "doc__read"] };
const METRICS = "# HELP staffd_up\nstaffd_up 1\n";

const SPEND: SpendResponse = {
  budget: { daily_usd: 5, monthly_usd: 100, job_usd: 2 },
  today_usd: 0.135,
  month_usd: 2.5678,
  by_role_today: { "chief-of-staff": 0.045, researcher: 0.09 },
  recent: [
    {
      ts: "2026-12-28T10:00:00Z",
      scope: "job-42",
      role: "researcher",
      provider: "openrouter",
      model: "anthropic/claude-sonnet-4",
      input_tokens: 1200,
      output_tokens: 300,
      cost_usd: 0.09,
    },
    {
      ts: "2026-12-28T09:30:00Z",
      scope: "job-41",
      role: "chief-of-staff",
      provider: "openrouter",
      model: "google/gemini-2.5-flash",
      input_tokens: 400,
      output_tokens: 120,
      cost_usd: 0.045,
    },
  ],
};

const SPEND_UPDATED: SpendResponse = {
  ...SPEND,
  today_usd: 0.225,
  recent: [
    {
      ts: "2026-12-28T10:00:00Z",
      scope: "job-43",
      role: "researcher",
      provider: "openrouter",
      model: "anthropic/claude-sonnet-4",
      input_tokens: 1200,
      output_tokens: 300,
      cost_usd: 0.18,
    },
  ],
};

const SPEND_EMPTY: SpendResponse = {
  budget: { daily_usd: 0, monthly_usd: 0, job_usd: 0 },
  today_usd: 0.0,
  month_usd: 0.0,
  by_role_today: {},
  recent: [],
};

let calls: string[] = [];
let spendResponse: unknown = SPEND;
let spendStatus = 200;
let spendCalls = 0;

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function staffdFetch(url: string): Promise<Response> {
  const path = url.replace(API_BASE, "");
  calls.push(path);
  if (path === "/health") return Promise.resolve(jsonResponse(HEALTH));
  if (path === "/schedule") return Promise.resolve(jsonResponse(SCHEDULE));
  if (path === "/mcp") return Promise.resolve(jsonResponse(MCP));
  if (path === "/metrics") {
    return Promise.resolve(new Response(METRICS, { status: 200 }));
  }
  if (path === "/spend") {
    spendCalls += 1;
    return Promise.resolve(jsonResponse(spendResponse, spendStatus));
  }
  return Promise.resolve(jsonResponse({ detail: `unexpected ${path}` }, 404));
}

function spendPanel(): HTMLElement {
  return screen.getByRole("heading", { name: "Spend" }).closest("section") as HTMLElement;
}

beforeEach(() => {
  vi.clearAllMocks();
  calls = [];
  spendResponse = SPEND;
  spendStatus = 200;
  spendCalls = 0;
  auth.token = "live-test-token";
  vi.stubGlobal("fetch", staffdFetch);
});

describe("SystemPage spend panel", () => {
  it("renders budget caps, totals, role breakdown and recent spend records", async () => {
    render(<SystemPage />);

    expect(await screen.findByText("job-42")).toBeInTheDocument();
    const panel = spendPanel();
    expect(within(panel).getByText(/Today \$0\.1350 \/ cap \$5\.0000/)).toBeInTheDocument();
    expect(within(panel).getByText(/Month \$2\.5678 \/ cap \$100\.0000/)).toBeInTheDocument();
    expect(within(panel).getByText(/Job cap \$2\.0000/)).toBeInTheDocument();
    expect(within(panel).getByText("chief-of-staff $0.0450")).toBeInTheDocument();
    expect(within(panel).getByText("researcher $0.0900")).toBeInTheDocument();

    const table = within(panel).getByRole("table", { name: "Recent spend" });
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(3);
    expect(rows[1]).toHaveTextContent(
      /job-42.*researcher.*anthropic\/claude-sonnet-4.*1200 \/ 300.*\$0\.0900/,
    );
    expect(rows[2]).toHaveTextContent(
      /job-41.*chief-of-staff.*google\/gemini-2\.5-flash.*400 \/ 120.*\$0\.0450/,
    );
    expect(within(panel).queryByText("No spend records yet.")).not.toBeInTheDocument();
  });

  it("reloads /spend with the Refresh button", async () => {
    const user = userEvent.setup();
    render(<SystemPage />);

    expect(await screen.findByText("job-42")).toBeInTheDocument();
    expect(spendCalls).toBe(1);

    spendResponse = SPEND_UPDATED;
    await user.click(screen.getByRole("button", { name: "Refresh" }));

    expect(await screen.findByText("job-43")).toBeInTheDocument();
    expect(within(spendPanel()).getByText(/Today \$0\.2250/)).toBeInTheDocument();
    expect(calls.filter((path) => path === "/spend")).toHaveLength(2);
    expect(calls.filter((path) => path === "/metrics")).toHaveLength(2);
  });

  it("shows an error panel with retry when /spend fails", async () => {
    const user = userEvent.setup();
    spendResponse = { detail: "spend ledger unavailable" };
    spendStatus = 503;
    render(<SystemPage />);

    const alert = await screen.findByRole("alert");
    const panel = spendPanel();
    expect(alert).toHaveTextContent("spend ledger unavailable");
    expect(within(panel).queryByRole("table", { name: "Recent spend" })).not.toBeInTheDocument();

    spendResponse = SPEND;
    spendStatus = 200;
    await user.click(within(alert).getByRole("button", { name: "Retry" }));
    expect(await within(panel).findByText("job-42")).toBeInTheDocument();
  });

  it("shows the empty state when spend is unconfigured", async () => {
    spendResponse = SPEND_EMPTY;
    render(<SystemPage />);

    expect(await screen.findByText("No spend records yet.")).toBeInTheDocument();
    const panel = spendPanel();
    expect(within(panel).getByText(/Today \$0\.0000 \/ cap off/)).toBeInTheDocument();
    expect(within(panel).getByText(/Month \$0\.0000 \/ cap off/)).toBeInTheDocument();
    expect(within(panel).getByText(/Job cap off/)).toBeInTheDocument();
    expect(within(panel).queryByRole("table", { name: "Recent spend" })).not.toBeInTheDocument();
    expect(within(panel).queryByText(/chief-of-staff \$/)).not.toBeInTheDocument();
  });
});
