import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { API_BASE } from "../api";
import { JobsPage } from "./JobsPage";
import type { JobSummary } from "../api";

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

let calls: { url: string; method: string }[] = [];

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function makeJob(index: number): JobSummary {
  return {
    id: `job-${index}`,
    thread_id: `thread-${index}`,
    agent: "executor",
    origin: "",
    status: index % 2 === 0 ? "done" : "running",
    draft_slug: null,
    delivered: true,
    created_at: "2026-12-25T01:35:00Z",
    prompt: `prompt ${index}`,
  };
}

function staffdFetch(url: string, init?: RequestInit): Promise<Response> {
  const method = init?.method ?? "GET";
  const path = url.replace(API_BASE, "");
  calls.push({ url: path, method });

  if (method === "GET" && path.startsWith("/jobs")) {
    const match = /[?&]offset=(\d+)/.exec(path);
    const offset = match ? Number(match[1]) : 0;
    const jobs = Array.from({ length: 25 }, (_, i) => makeJob(offset + i));
    return Promise.resolve(jsonResponse({ jobs, total: 50, limit: 25, offset }));
  }
  return Promise.resolve(jsonResponse({ detail: `unexpected ${method} ${path}` }, 404));
}

function renderJobs(): void {
  render(
    <MemoryRouter initialEntries={["/jobs"]}>
      <Routes>
        <Route path="/jobs" element={<JobsPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  calls = [];
  auth.token = "live-test-token";
  vi.stubGlobal("fetch", staffdFetch);
});

describe("JobsPage pagination", () => {
  it("renders the first page with total and pagination controls", async () => {
    renderJobs();

    expect(await screen.findByText("job-0")).toBeInTheDocument();
    expect(screen.getByText(/1 of 2/)).toBeInTheDocument();
    expect(screen.getByText(/1–25 of 50/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Next" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Prev" })).toBeDisabled();

    expect(calls).toContainEqual({ url: "/jobs?limit=25&offset=0", method: "GET" });
  });

  it("moves to the next page on Next", async () => {
    const user = userEvent.setup();
    renderJobs();

    await screen.findByText("job-0");
    await user.click(screen.getByRole("button", { name: "Next" }));

    await waitFor(() => {
      expect(screen.getByText(/2 of 2/)).toBeInTheDocument();
    });
    expect(await screen.findByText("job-25")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Prev" })).toBeEnabled();
    expect(calls).toContainEqual({ url: "/jobs?limit=25&offset=25", method: "GET" });
  });

  it("moves back to the first page on Prev", async () => {
    const user = userEvent.setup();
    renderJobs();

    await screen.findByText("job-0");
    await user.click(screen.getByRole("button", { name: "Next" }));
    await waitFor(() => {
      expect(screen.getByText(/2 of 2/)).toBeInTheDocument();
    });
    await user.click(screen.getByRole("button", { name: "Prev" }));

    await waitFor(() => {
      expect(screen.getByText(/1 of 2/)).toBeInTheDocument();
    });
    expect(await screen.findByText("job-0")).toBeInTheDocument();
    expect(calls).toContainEqual({ url: "/jobs?limit=25&offset=0", method: "GET" });
  });
});
