import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { API_BASE } from "../api";
import { JobDetailPage } from "./JobDetailPage";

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

const JOB_ID = "ap-live-4700";
const SLUG = "mcp-fake-echo-20261225-013000-a1b2c3";
const DRAFT = `/workspace/drafts/${SLUG}.md`;

interface FakeJob {
  id: string;
  thread_id: string;
  agent: string;
  origin: string;
  status: string;
  draft_slug: string | null;
  delivered: boolean;
  created_at: string;
  updated_at: string;
  prompt: string;
  result: string | null;
  result_path: string | null;
  error: null;
}

interface Call {
  url: string;
  method: string;
  body: unknown;
}

let calls: Call[] = [];
let job: FakeJob;
let eventsFrames: string[] = [];
let eventsFail = false;
let lastDraftContent = "original draft content\n";

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function sseStream(frames: string[]): Response {
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const frame of frames) {
        controller.enqueue(encoder.encode(`data: ${frame}\n\n`));
      }
      controller.close();
    },
  });
  return new Response(stream, {
    status: 200,
    headers: { "Content-Type": "text/event-stream" },
  });
}

/** Minimal in-memory mirror of the live staffd /jobs endpoints used by the card. */
function staffdFetch(url: string, init?: RequestInit): Promise<Response> {
  const method = init?.method ?? "GET";
  const body = init?.body === undefined ? null : JSON.parse(String(init.body));
  const path = url.replace(API_BASE, "");
  calls.push({ url: path, method, body });

  if (method === "GET" && path === `/jobs/${JOB_ID}`) {
    return Promise.resolve(jsonResponse({ job }));
  }
  if (method === "GET" && path === `/jobs/${JOB_ID}/events`) {
    if (eventsFail) {
      return Promise.resolve(jsonResponse({ detail: "stream unavailable" }, 503));
    }
    return Promise.resolve(sseStream(eventsFrames));
  }
  if (method === "GET" && path === `/jobs/${JOB_ID}/approval`) {
    return Promise.resolve(
      jsonResponse({
        job_id: JOB_ID,
        action: "continue",
        draft: DRAFT,
        draft_slug: SLUG,
        content: lastDraftContent,
      }),
    );
  }
  if (method === "PUT" && path === `/jobs/${JOB_ID}/approval/draft`) {
    lastDraftContent = (body as { content: string }).content;
    return Promise.resolve(jsonResponse({ content: lastDraftContent }));
  }
  if (method === "POST" && path === `/jobs/${JOB_ID}/resume`) {
    if (job.status !== "awaiting_approval") {
      return Promise.resolve(
        jsonResponse(
          { detail: `job ${JOB_ID} is not awaiting approval`, status: job.status },
          409,
        ),
      );
    }
    const decision = (body as { decision: string }).decision;
    job = {
      ...job,
      status: "done",
      result:
        decision === "no"
          ? "rejected: MCP tool fake__echo"
          : "approved: MCP tool fake__echo\n\napproval-card-live",
    };
    return Promise.resolve(
      jsonResponse({ job_id: JOB_ID, status: "done", result: job.result }),
    );
  }
  return Promise.resolve(jsonResponse({ detail: `unexpected ${method} ${path}` }, 404));
}

function parkedJob(): FakeJob {
  return {
    id: JOB_ID,
    thread_id: "ap-live-yes",
    agent: "executor",
    origin: "",
    status: "awaiting_approval",
    draft_slug: SLUG,
    delivered: false,
    created_at: "2026-12-25T01:35:00Z",
    updated_at: "2026-12-25T01:35:00Z",
    prompt: "approval-card-live: call fake__echo",
    result: null,
    result_path: null,
    error: null,
  };
}

function renderDetail(): void {
  render(
    <MemoryRouter initialEntries={[`/jobs/${JOB_ID}`]}>
      <Routes>
        <Route path="/jobs/:id" element={<JobDetailPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  calls = [];
  eventsFrames = [];
  eventsFail = false;
  lastDraftContent = "original draft content\n";
  job = parkedJob();
  auth.token = "live-test-token";
  vi.stubGlobal("fetch", staffdFetch);
});

describe("JobDetailPage approval review card", () => {
  it("renders the card with action, read-only draft path, and editable content", async () => {
    renderDetail();

    await screen.findByText("continue");
    expect(screen.getByText(DRAFT)).toBeInTheDocument();

    const textarea = screen.getByLabelText("Draft content");
    expect(textarea).toHaveValue("original draft content\n");

    expect(screen.getByRole("button", { name: "Save draft" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Approve" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Reject" })).toBeEnabled();
    expect(screen.getByText(DRAFT).tagName).toBe("SPAN");
  });
  it("saves the draft via PUT", async () => {
    const user = userEvent.setup();
    renderDetail();
    await screen.findByLabelText("Draft content");

    const textarea = screen.getByLabelText("Draft content");
    await user.clear(textarea);
    await user.type(textarea, "edited draft content");
    await user.click(screen.getByRole("button", { name: "Save draft" }));

    await waitFor(() => {
      expect(calls).toContainEqual({
        url: `/jobs/${JOB_ID}/approval/draft`,
        method: "PUT",
        body: { content: "edited draft content" },
      });
    });
    expect(await screen.findByText(/Draft saved./)).toBeInTheDocument();
  });

  it("approves with 'yes'", async () => {
    const user = userEvent.setup();
    renderDetail();
    await screen.findByLabelText("Draft content");

    await user.click(screen.getByRole("button", { name: "Approve" }));

    await waitFor(() => {
      expect(calls).toContainEqual({
        url: `/jobs/${JOB_ID}/resume`,
        method: "POST",
        body: { decision: "yes" },
      });
    });
    expect(await screen.findByText(/approved: MCP tool fake__echo/)).toBeInTheDocument();
  });

  it("rejects with 'no'", async () => {
    const user = userEvent.setup();
    renderDetail();
    await screen.findByLabelText("Draft content");

    await user.click(screen.getByRole("button", { name: "Reject" }));

    await waitFor(() => {
      expect(calls).toContainEqual({
        url: `/jobs/${JOB_ID}/resume`,
        method: "POST",
        body: { decision: "no" },
      });
    });
    expect(await screen.findByText("rejected: MCP tool fake__echo")).toBeInTheDocument();
  });

  it("surfaces the 409 detail on the fallback resume path", async () => {
    const user = userEvent.setup();
    renderDetail();
    await screen.findByLabelText("Draft content");

    job = parkedJob();
    vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const body = init?.body === undefined ? null : JSON.parse(String(init.body));
      const path = url.replace(API_BASE, "");
      calls.push({ url: path, method, body });
      if (method === "POST" && path === `/jobs/${JOB_ID}/resume`) {
        job = { ...job, status: "done" };
        return Promise.resolve(
          jsonResponse({ detail: `job ${JOB_ID} is not awaiting approval`, status: "done" }, 409),
        );
      }
      if (method === "GET" && path === `/jobs/${JOB_ID}`) {
        return Promise.resolve(jsonResponse({ job }));
      }
      if (method === "GET" && path === `/jobs/${JOB_ID}/approval`) {
        return Promise.resolve(
          jsonResponse({
            job_id: JOB_ID,
            action: "continue",
            draft: DRAFT,
            draft_slug: SLUG,
            content: lastDraftContent,
          }),
        );
      }
      if (method === "PUT" && path === `/jobs/${JOB_ID}/approval/draft`) {
        return Promise.resolve(jsonResponse({ content: body?.content }));
      }
      return Promise.resolve(jsonResponse({ detail: `unexpected ${method} ${path}` }, 404));
    });
    await user.click(screen.getByRole("button", { name: "Approve" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      `job ${JOB_ID} is not awaiting approval`,
    );
  });
});

describe("JobDetailPage SSE", () => {
    it("updates status and draft live from SSE events without reloading", async () => {
      eventsFrames = [
        JSON.stringify({
          seq: 1,
          job_id: JOB_ID,
          kind: "status",
          payload: { status: "running", draft_slug: "live-draft-slug", error: null },
          created_at: "2026-12-25T01:36:00Z",
        }),
      ];
      renderDetail();

      await screen.findByText("running");
      expect(screen.getByText("live-draft-slug")).toBeInTheDocument();
      expect(screen.queryByText(SLUG)).not.toBeInTheDocument();

      expect(
        calls.filter((c) => c.url === `/jobs/${JOB_ID}` && c.method === "GET"),
      ).toHaveLength(1);
    });

    it("reloads once on the terminal done frame", async () => {
      eventsFrames = [JSON.stringify({ event: "done", seq: 7 })];
      renderDetail();

      await waitFor(() => {
        expect(
          calls.filter((c) => c.url === `/jobs/${JOB_ID}` && c.method === "GET"),
        ).toHaveLength(2);
      });
      expect(calls.filter((c) => c.url === `/jobs/${JOB_ID}/events`)).toHaveLength(1);
    });

    it("falls back to polling when the SSE stream fails", async () => {
      eventsFail = true;
      renderDetail();

      await waitFor(() => {
        expect(
          calls.filter((c) => c.url === `/jobs/${JOB_ID}` && c.method === "GET"),
        ).toHaveLength(2);
      });
      expect(calls.filter((c) => c.url === `/jobs/${JOB_ID}/events`)).toHaveLength(1);
    });
  });
