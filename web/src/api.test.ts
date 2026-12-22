import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { api, configureApi } from "./api";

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
