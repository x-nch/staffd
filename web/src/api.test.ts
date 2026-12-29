import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, api, chatStream, configureApi, runStream } from "./api";

interface CapturedCall {
  url: string;
  init: RequestInit | undefined;
}

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function sseResponse(chunks: string[], status = 200): Response {
  const encoder = new TextEncoder();
  const stream = new ReadableStream<Uint8Array>({
    start(controller) {
      for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
      controller.close();
    },
  });
  return new Response(stream, {
    status,
    headers: { "Content-Type": "text/event-stream" },
  });
}

async function collect<T>(stream: AsyncGenerator<T>): Promise<T[]> {
  const items: T[] = [];
  for await (const item of stream) items.push(item);
  return items;
}

describe("api.chat request body", () => {
  let captured: CapturedCall | null = null;

  beforeEach(() => {
    captured = null;
    vi.stubGlobal("fetch", (url: string, init?: RequestInit): Promise<Response> => {
      captured = { url, init };
      return Promise.resolve(jsonResponse({ thread_id: "t-1", result: "ok", ephemeral: true }));
    });
    configureApi({ getToken: () => "test-token" });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("sends ephemeral in the body and keeps the turn sync", async () => {
    await api.chat({
      thread_id: "t-1",
      message: "hi",
      agent: "qwen",
      mode: "sync",
      ephemeral: true,
    });
    expect(captured).not.toBeNull();
    const call = captured as CapturedCall | null;
    expect(call?.url).toMatch(/\/chat$/);
    expect(call?.init?.method).toBe("POST");
    expect(call?.init?.headers).toMatchObject({ Authorization: "Bearer test-token" });
    expect(JSON.parse(String(call?.init?.body))).toEqual({
      thread_id: "t-1",
      message: "hi",
      agent: "qwen",
      mode: "sync",
      ephemeral: true,
    });
  });

  it("omits ephemeral when the toggle is off", async () => {
    await api.chat({ thread_id: "t-2", message: "hi", agent: "qwen", mode: "sync" });
    const call = captured as CapturedCall | null;
    const body = JSON.parse(String(call?.init?.body)) as Record<string, unknown>;
    expect(body).not.toHaveProperty("ephemeral");
  });
});

describe("chatStream", () => {
  let captured: CapturedCall | null = null;
  let onUnauthorized = vi.fn();

  beforeEach(() => {
    captured = null;
    onUnauthorized = vi.fn();
    configureApi({ getToken: () => "test-token", onUnauthorized });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("POSTs ChatRequest without ephemeral and yields token then final events", async () => {
    vi.stubGlobal("fetch", (url: string, init?: RequestInit): Promise<Response> => {
      captured = { url, init };
      return Promise.resolve(
        sseResponse([
          'data: {"event":"token","text":"Hel"}\n\n',
          'data: not-json\n\ndata: {"event":"token","text":"lo"}\n\ndata: {"event":"final","result":"Hello","thread_id":"t-9"}\n\n',
        ]),
      );
    });

    const events = await collect(
      chatStream({ thread_id: "t-9", message: "hi", agent: "qwen", mode: "sync" }),
    );

    expect(events).toEqual([
      { event: "token", text: "Hel" },
      { event: "token", text: "lo" },
      { event: "final", result: "Hello", thread_id: "t-9" },
    ]);
    const call = captured as CapturedCall | null;
    expect(call?.url).toMatch(/\/chat\/stream$/);
    expect(call?.init?.method).toBe("POST");
    expect(call?.init?.headers).toMatchObject({ Authorization: "Bearer test-token" });
    expect(JSON.parse(String(call?.init?.body))).toEqual({
      thread_id: "t-9",
      message: "hi",
      agent: "qwen",
      mode: "sync",
    });
  });

  it("yields error frames", async () => {
    vi.stubGlobal("fetch", () =>
      Promise.resolve(
        sseResponse([
          'data: {"event":"token","text":"partial"}\n\n',
          'data: {"event":"error","detail":"model exploded"}\n\n',
        ]),
      ),
    );

    const events = await collect(
      chatStream({ thread_id: "t-9", message: "hi", agent: "qwen" }),
    );
    expect(events).toEqual([
      { event: "token", text: "partial" },
      { event: "error", detail: "model exploded" },
    ]);
  });

  it("throws ApiError on a non-2xx response and forwards the abort signal", async () => {
    const controller = new AbortController();
    vi.stubGlobal("fetch", (_url: string, init?: RequestInit) => {
      expect(init?.signal).toBe(controller.signal);
      return Promise.resolve(jsonResponse({ detail: "streaming chat is only for local chat models" }, 400));
    });

    await expect(
      collect(
        chatStream(
          { thread_id: "t-9", message: "hi", agent: "supervisor" },
          controller.signal,
        ),
      ),
    ).rejects.toBeInstanceOf(ApiError);
  });

  it("fires the 401 handler on unauthorized responses", async () => {
    vi.stubGlobal("fetch", () => Promise.resolve(jsonResponse({ detail: "bad token" }, 401)));

    await expect(
      collect(chatStream({ thread_id: "t-9", message: "hi", agent: "qwen" })),
    ).rejects.toBeInstanceOf(ApiError);
    expect(onUnauthorized).toHaveBeenCalledOnce();
  });
});

describe("runStream", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("still parses /run/stream events through the shared SSE parser", async () => {
    configureApi({ getToken: () => "test-token" });
    vi.stubGlobal("fetch", () =>
      Promise.resolve(
        sseResponse([
          'data: {"event":"agent_started","agent":"researcher"}\n\n',
          'data: {"event":"token","text":"not for runStream"}\n\n',
          'data: {"event":"final","result":"done","thread_id":"t-3"}\n\n',
        ]),
      ),
    );

    const events = await collect(
      runStream({ thread_id: "t-3", message: "hi", agent: "supervisor", origin: "web" }),
    );
    expect(events).toEqual([
      { event: "agent_started", agent: "researcher" },
      { event: "final", result: "done", thread_id: "t-3" },
    ]);
  });
});
