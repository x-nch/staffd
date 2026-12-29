import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { API_BASE, configureApi, type ThreadMessage } from "../../api";
import { ChatPage } from "./ChatPage";

const auth = vi.hoisted(() => ({
  token: "live-test-token" as string | null,
  openModal: vi.fn(),
}));

vi.mock("../../auth/AuthContext", () => ({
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

const AGENTS = {
  staff: ["supervisor"],
  chat_models: ["qwen", "ornith"],
  opencode: [],
};

interface Call {
  path: string;
  init?: RequestInit;
}

interface ControlledSse {
  body: ReadableStream<Uint8Array>;
  push: (frame: string) => void;
  close: () => void;
}

function controlledSse(): ControlledSse {
  const encoder = new TextEncoder();
  let controller: ReadableStreamDefaultController<Uint8Array> | null = null;
  const body = new ReadableStream<Uint8Array>({
    start(c) {
      controller = c;
    },
  });
  return {
    body,
    push: (frame) => controller?.enqueue(encoder.encode(frame)),
    close: () => controller?.close(),
  };
}

function sse(event: string, payload: Record<string, unknown>): string {
  return `data: ${JSON.stringify({ event, ...payload })}\n\n`;
}

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

let calls: Call[] = [];
let history: ThreadMessage[] = [];
let stream: ControlledSse | null = null;
let streamFrames: string[] = [];

function staffdFetch(url: string, init?: RequestInit): Promise<Response> {
  const path = url.replace(API_BASE, "");
  calls.push({ path, init });
  if (path === "/agents") return Promise.resolve(jsonResponse(AGENTS));
  if (path.startsWith("/threads/")) {
    return Promise.resolve(jsonResponse({ thread_id: "t-1", messages: history }));
  }
  if (path === "/chat/stream") {
    const sseStream = controlledSse();
    stream = sseStream;
    for (const frame of streamFrames) sseStream.push(frame);
    return Promise.resolve(
      new Response(sseStream.body, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      }),
    );
  }
  if (path === "/chat") {
    return Promise.resolve(jsonResponse({ thread_id: "t-1", result: "ephemeral reply" }));
  }
  return Promise.resolve(jsonResponse({ detail: `unexpected ${path}` }, 404));
}

function renderChat() {
  return render(
    <MemoryRouter>
      <ChatPage />
    </MemoryRouter>,
  );
}

async function startModelStream(user: ReturnType<typeof userEvent.setup>): Promise<void> {
  renderChat();
  expect(await screen.findByRole("option", { name: "qwen" })).toBeInTheDocument();
  await user.selectOptions(screen.getByRole("combobox", { name: "Chat backend" }), "model:qwen");
  await user.type(screen.getByRole("textbox", { name: "Message" }), "hello");
  await user.click(screen.getByRole("button", { name: "Send" }));
  await screen.findByText("streaming…");
}

beforeEach(() => {
  vi.clearAllMocks();
  calls = [];
  history = [];
  stream = null;
  streamFrames = [];
  auth.token = "live-test-token";
  configureApi({ getToken: () => auth.token });
  vi.stubGlobal("fetch", staffdFetch);
});

describe("ChatPage token streaming", () => {
  it("streams tokens into an in-progress bubble and finalizes once", async () => {
    const user = userEvent.setup();
    await startModelStream(user);

    stream?.push(sse("token", { text: "Hel" }));
    expect(await screen.findByText("Hel")).toBeInTheDocument();
    stream?.push(sse("token", { text: "lo" }));
    expect(await screen.findByText("Hello")).toBeInTheDocument();
    expect(screen.getByText("streaming…")).toBeInTheDocument();

    history = [
      { role: "user", content: "hello" },
      { role: "assistant", content: "Hello" },
    ];
    stream?.push(sse("final", { result: "Hello", thread_id: "t-1" }));
    stream?.close();

    await waitFor(() => expect(screen.queryByText("streaming…")).not.toBeInTheDocument());
    await waitFor(() => expect(screen.getAllByText("hello")).toHaveLength(1));
    expect(screen.getAllByText("Hello")).toHaveLength(1);

    const streamCall = calls.find((call) => call.path === "/chat/stream");
    expect(streamCall?.init?.method).toBe("POST");
    expect(streamCall?.init?.headers).toMatchObject({ Authorization: "Bearer live-test-token" });
    expect(JSON.parse(String(streamCall?.init?.body))).toEqual({
      thread_id: expect.any(String),
      message: "hello",
      agent: "qwen",
      mode: "sync",
    });
    expect(calls.some((call) => call.path === "/chat")).toBe(false);
  });

  it("surfaces error frames and removes the in-progress bubble", async () => {
    const user = userEvent.setup();
    await startModelStream(user);

    stream?.push(sse("token", { text: "partial" }));
    expect(await screen.findByText("partial")).toBeInTheDocument();
    stream?.push(sse("error", { detail: "model failed" }));
    stream?.close();

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("model failed");
    expect(screen.queryByText("streaming…")).not.toBeInTheDocument();
    expect(screen.queryByText("partial")).not.toBeInTheDocument();
  });

  it("keeps temporary model turns on /chat with ephemeral", async () => {
    const user = userEvent.setup();
    renderChat();
    expect(await screen.findByRole("option", { name: "qwen" })).toBeInTheDocument();
    await user.selectOptions(screen.getByRole("combobox", { name: "Chat backend" }), "model:qwen");
    await user.click(screen.getByRole("checkbox", { name: "Temporary" }));
    await user.type(screen.getByRole("textbox", { name: "Message" }), "hello");
    await user.click(screen.getByRole("button", { name: "Send" }));

    expect(await screen.findByText("ephemeral reply")).toBeInTheDocument();
    expect(calls.some((call) => call.path === "/chat/stream")).toBe(false);
    const chatCall = calls.find((call) => call.path === "/chat");
    expect(JSON.parse(String(chatCall?.init?.body))).toMatchObject({
      agent: "qwen",
      ephemeral: true,
      mode: "sync",
    });
  });

  it("aborts the in-flight stream on unmount and on a new thread", async () => {
    const user = userEvent.setup();
    const view = renderChat();
    expect(await screen.findByRole("option", { name: "qwen" })).toBeInTheDocument();
    await user.selectOptions(screen.getByRole("combobox", { name: "Chat backend" }), "model:qwen");
    await user.type(screen.getByRole("textbox", { name: "Message" }), "hello");
    await user.click(screen.getByRole("button", { name: "Send" }));
    await screen.findByText("streaming…");

    const firstCall = calls.find((call) => call.path === "/chat/stream");
    const firstSignal = firstCall?.init?.signal;
    expect(firstSignal?.aborted).toBe(false);

    await user.click(screen.getByRole("button", { name: "New thread" }));
    await waitFor(() => expect(firstSignal?.aborted).toBe(true));
    expect(screen.queryByText("streaming…")).not.toBeInTheDocument();

    view.unmount();
  });

  it("aborts the in-flight stream on unmount", async () => {
    const user = userEvent.setup();
    const view = renderChat();
    expect(await screen.findByRole("option", { name: "qwen" })).toBeInTheDocument();
    await user.selectOptions(screen.getByRole("combobox", { name: "Chat backend" }), "model:qwen");
    await user.type(screen.getByRole("textbox", { name: "Message" }), "hello");
    await user.click(screen.getByRole("button", { name: "Send" }));
    await screen.findByText("streaming…");

    const signal = calls.find((call) => call.path === "/chat/stream")?.init?.signal;
    expect(signal?.aborted).toBe(false);
    view.unmount();
    await waitFor(() => expect(signal?.aborted).toBe(true));
  });
});
