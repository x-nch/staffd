import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { API_BASE, type Deal, type DealActivity } from "../api";
import { CrmPage } from "./CrmPage";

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

interface Call {
  url: string;
  method: string;
  body: unknown;
}

const DEALS: Deal[] = [
  {
    id: "dl-acme-001",
    title: "Acme rollout",
    company_id: "co-acme",
    contact_id: "ct-jane",
    stage: "new",
    status: "open",
    value_usd: 12500,
    notes: "Initial discovery call",
    created_at: "2026-12-28T10:00:00Z",
    updated_at: "2026-12-28T10:00:00Z",
  },
  {
    id: "dl-beta-002",
    title: "Beta migration",
    company_id: null,
    contact_id: null,
    stage: "negotiation",
    status: "open",
    value_usd: 4200.5,
    notes: "",
    created_at: "2026-12-27T09:00:00Z",
    updated_at: "2026-12-27T09:00:00Z",
  },
  {
    id: "dl-gamma-003",
    title: "Gamma renewal",
    company_id: "co-gamma",
    contact_id: null,
    stage: "won",
    status: "closed",
    value_usd: 9000,
    notes: "",
    created_at: "2026-12-26T08:00:00Z",
    updated_at: "2026-12-26T08:00:00Z",
  },
];

const ACTIVITIES: DealActivity[] = [
  {
    id: 2,
    deal_id: "dl-acme-001",
    company_id: "co-acme",
    kind: "stage_change",
    summary: "new -> qualified",
    created_at: "2026-12-28T11:00:00Z",
  },
  {
    id: 1,
    deal_id: "dl-acme-001",
    company_id: null,
    kind: "note",
    summary: "Discovery call completed",
    created_at: "2026-12-28T10:30:00Z",
  },
];

let calls: Call[] = [];
let deals: Deal[] = [];
let listError: { status: number; detail: string } | null = null;
let detailError: { status: number; detail: string } | null = null;
let createError: { status: number; detail: string } | null = null;

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function staffdFetch(url: string, init?: RequestInit): Promise<Response> {
  const method = init?.method ?? "GET";
  const body = init?.body === undefined ? null : JSON.parse(String(init.body));
  const path = url.replace(API_BASE, "");
  const qIndex = path.indexOf("?");
  const pathname = qIndex === -1 ? path : path.slice(0, qIndex);
  const search = qIndex === -1 ? "" : path.slice(qIndex + 1);
  const params = new URLSearchParams(search);
  calls.push({ url: path, method, body });

  if (method === "GET" && pathname === "/crm/deals") {
    if (listError !== null) return Promise.resolve(jsonResponse({ detail: listError.detail }, listError.status));
    const status = params.get("status");
    const stage = params.get("stage");
    const filtered = deals.filter(
      (deal) => (status === null || deal.status === status) && (stage === null || deal.stage === stage),
    );
    return Promise.resolve(jsonResponse({ deals: filtered }));
  }

  if (method === "POST" && pathname === "/crm/deals") {
    if (createError !== null) {
      return Promise.resolve(jsonResponse({ detail: createError.detail }, createError.status));
    }
    const req = body as Record<string, unknown>;
    const now = "2026-12-28T12:00:00Z";
    const created: Deal = {
      id: `dl-new-${deals.length + 1}`,
      title: String(req["title"]),
      company_id: (req["company_id"] as string | null | undefined) ?? null,
      contact_id: (req["contact_id"] as string | null | undefined) ?? null,
      stage: (req["stage"] as string | undefined) ?? "new",
      status: "open",
      value_usd: (req["value_usd"] as number | undefined) ?? 0,
      notes: (req["notes"] as string | undefined) ?? "",
      created_at: now,
      updated_at: now,
    };
    deals = [...deals, created];
    return Promise.resolve(jsonResponse({ deal: created }, 201));
  }

  if (method === "GET" && pathname.startsWith("/crm/deals/")) {
    if (detailError !== null) {
      return Promise.resolve(jsonResponse({ detail: detailError.detail }, detailError.status));
    }
    const id = decodeURIComponent(pathname.slice("/crm/deals/".length));
    const deal = deals.find((item) => item.id === id);
    if (deal === undefined) {
      return Promise.resolve(jsonResponse({ detail: "deal not found" }, 404));
    }
    return Promise.resolve(
      jsonResponse({ deal, activities: id === "dl-acme-001" ? ACTIVITIES : [] }),
    );
  }

  return Promise.resolve(jsonResponse({ detail: `unexpected ${method} ${path}` }, 404));
}

function renderPage(initialEntry = "/crm") {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route path="/crm" element={<CrmPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

function dealsTable(): HTMLElement {
  return screen.getByRole("table", { name: "Deals" });
}

beforeEach(() => {
  vi.clearAllMocks();
  calls = [];
  deals = [...DEALS];
  listError = null;
  detailError = null;
  createError = null;
  auth.token = "live-test-token";
  vi.stubGlobal("fetch", staffdFetch);
});

describe("CrmPage", () => {
  it("lists deals from GET /crm/deals", async () => {
    renderPage();

    expect(await screen.findByText("Acme rollout")).toBeInTheDocument();
    expect(calls).toContainEqual({ url: "/crm/deals", method: "GET", body: null });
    const rows = within(dealsTable()).getAllByRole("row");
    expect(rows).toHaveLength(4);
    expect(rows[1]).toHaveTextContent(/Acme rollout.*dl-acme-001.*new.*open.*\$12,500\.00.*co-acme.*ct-jane/);
    expect(rows[2]).toHaveTextContent(/Beta migration.*negotiation.*open.*\$4,200\.50.*–.*–/);
    expect(rows[3]).toHaveTextContent(/Gamma renewal.*won.*closed.*\$9,000\.00/);
    expect(screen.getByText("GET /crm/deals")).toBeInTheDocument();
  });

  it("applies status and stage filters via query params", async () => {
    const user = userEvent.setup();
    renderPage();

    expect(await screen.findByText("Acme rollout")).toBeInTheDocument();
    await user.type(screen.getByRole("textbox", { name: "Filter by status" }), "open");
    await waitFor(() => {
      expect(calls).toContainEqual({ url: "/crm/deals?status=open", method: "GET", body: null });
    });

    await user.type(screen.getByRole("textbox", { name: "Filter by stage" }), "negotiation");
    expect(
      await screen.findByText("Beta migration"),
    ).toBeInTheDocument();
    await waitFor(() => {
      expect(calls).toContainEqual({
        url: "/crm/deals?status=open&stage=negotiation",
        method: "GET",
        body: null,
      });
    });
    expect(within(dealsTable()).getAllByRole("row")).toHaveLength(2);
    expect(screen.queryByText("Acme rollout")).not.toBeInTheDocument();
    expect(screen.getByText(/GET \/crm\/deals\?status=open&stage=negotiation/)).toBeInTheDocument();
  });

  it("creates a deal from the POST /crm/deals form and handles 201", async () => {
    const user = userEvent.setup();
    renderPage();

    expect(await screen.findByText("Acme rollout")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "New deal" }));

    const form = screen.getByRole("heading", { name: "New deal" }).closest("section") as HTMLElement;
    await user.type(within(form).getByLabelText("Title"), "Delta onboarding");
    await user.clear(within(form).getByLabelText("Stage"));
    await user.type(within(form).getByLabelText("Stage"), "qualified");
    await user.clear(within(form).getByLabelText("Value (USD)"));
    await user.type(within(form).getByLabelText("Value (USD)"), "7500");
    await user.type(within(form).getByLabelText("Company id (optional)"), "co-delta");
    await user.type(within(form).getByLabelText("Contact id (optional)"), "ct-sam");
    await user.type(within(form).getByLabelText("Notes"), "Ready for proposal");
    await user.click(within(form).getByRole("button", { name: "Create deal" }));

    const created = await screen.findByRole("heading", { name: "Deal created" });
    expect(created.closest("section")).toHaveTextContent(/201 · dl-new-4/);
    expect(created.closest("section")).toHaveTextContent("Delta onboarding");
    expect(calls).toContainEqual({
      url: "/crm/deals",
      method: "POST",
      body: {
        title: "Delta onboarding",
        company_id: "co-delta",
        contact_id: "ct-sam",
        stage: "qualified",
        value_usd: 7500,
        notes: "Ready for proposal",
      },
    });
    expect(await screen.findByText("Delta onboarding", { selector: "td span" })).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Open deal" }));
    expect(await screen.findByText("Ready for proposal")).toBeInTheDocument();
    expect(calls).toContainEqual({ url: "/crm/deals/dl-new-4", method: "GET", body: null });
  });

  it("shows deal detail with activities from GET /crm/deals/{id}", async () => {
    const user = userEvent.setup();
    renderPage();

    expect(await screen.findByText("Acme rollout")).toBeInTheDocument();
    await user.click(screen.getByRole("row", { name: "Open deal Acme rollout" }));

    expect(await screen.findByRole("heading", { name: "Activities" })).toBeInTheDocument();
    expect(calls).toContainEqual({ url: "/crm/deals/dl-acme-001", method: "GET", body: null });
    expect(screen.getByRole("heading", { name: "Acme rollout" })).toBeInTheDocument();
    expect(screen.getByText("Initial discovery call")).toBeInTheDocument();
    expect(screen.getByText("stage: new")).toBeInTheDocument();
    expect(screen.getByText("status: open")).toBeInTheDocument();
    expect(screen.getByText("$12,500.00")).toBeInTheDocument();

    const table = screen.getByRole("table", { name: "Deal activities" });
    const rows = within(table).getAllByRole("row");
    expect(rows).toHaveLength(3);
    expect(rows[1]).toHaveTextContent(/stage_change.*new -> qualified/);
    expect(rows[2]).toHaveTextContent(/note.*Discovery call completed/);

    await user.click(screen.getByRole("button", { name: "Back to deals" }));
    expect(await screen.findByRole("table", { name: "Deals" })).toBeInTheDocument();
  });

  it("handles 404 from GET /crm/deals/{id}", async () => {
    const user = userEvent.setup();
    renderPage("/crm?deal=does-not-exist");

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("404 - deal not found");
    expect(calls).toContainEqual({ url: "/crm/deals/does-not-exist", method: "GET", body: null });

    const before = calls.length;
    await user.click(within(alert).getByRole("button", { name: "Retry" }));
    await waitFor(() => expect(calls.length).toBeGreaterThan(before));

    await user.click(screen.getByRole("button", { name: "Back to deals" }));
    expect(await screen.findByText("Acme rollout")).toBeInTheDocument();
  });

  it("shows an error panel with retry when GET /crm/deals fails", async () => {
    const user = userEvent.setup();
    listError = { status: 503, detail: "crm unavailable" };
    renderPage();

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("crm unavailable");

    listError = null;
    await user.click(within(alert).getByRole("button", { name: "Retry" }));
    expect(await screen.findByText("Acme rollout")).toBeInTheDocument();
  });

  it("shows the create error returned by staffd", async () => {
    const user = userEvent.setup();
    createError = { status: 422, detail: "Value out of range" };
    renderPage();

    expect(await screen.findByText("Acme rollout")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "New deal" }));
    const form = screen.getByRole("heading", { name: "New deal" }).closest("section") as HTMLElement;
    await user.type(within(form).getByLabelText("Title"), "Delta onboarding");
    await user.click(within(form).getByRole("button", { name: "Create deal" }));

    const alert = await within(form).findByRole("alert");
    expect(alert).toHaveTextContent("422 - Value out of range");
  });

  it("shows an empty state when no deals match", async () => {
    renderPage("/crm?status=archived");

    expect(await screen.findByText("No deals found")).toBeInTheDocument();
    expect(calls).toContainEqual({ url: "/crm/deals?status=archived", method: "GET", body: null });
  });

  it("asks to connect when no API token is set", () => {
    auth.token = null;
    renderPage();

    expect(screen.getByText("Not connected")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Connect" })).toBeInTheDocument();
    expect(calls).toHaveLength(0);
  });
});
