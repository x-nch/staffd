import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MicPanel } from "./VoicePage";

interface CapturedCall {
  url: string;
  init: RequestInit | undefined;
}

let calls: CapturedCall[] = [];

function jsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

class FakeMediaRecorder {
  static instances: FakeMediaRecorder[] = [];
  state = "inactive";
  ondataavailable: ((event: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;

  constructor(_stream: unknown) {
    FakeMediaRecorder.instances.push(this);
  }

  start(): void {
    this.state = "recording";
  }

  stop(): void {
    this.state = "inactive";
    this.ondataavailable?.({ data: new Blob(["fake-audio"], { type: "audio/webm" }) });
    this.onstop?.();
  }
}

const stopTrack = vi.fn();

function stubMedia(denied = false): void {
  Object.defineProperty(navigator, "mediaDevices", {
    configurable: true,
    value: {
      getUserMedia: vi.fn(async () => {
        if (denied) throw new DOMException("Permission denied", "NotAllowedError");
        return { getTracks: () => [{ stop: stopTrack }] };
      }),
    },
  });
}

beforeEach(() => {
  calls = [];
  stopTrack.mockReset();
  FakeMediaRecorder.instances = [];
  vi.stubGlobal("MediaRecorder", FakeMediaRecorder);
  vi.stubGlobal("fetch", (url: string, init?: RequestInit) => {
    calls.push({ url, init });
    if (url.endsWith("/audio/transcribe")) {
      return Promise.resolve(jsonResponse({ text: "hello world", model: "whisper-large-v3" }));
    }
    if (url.endsWith("/chat")) {
      return Promise.resolve(jsonResponse({ thread_id: "voice-web-test", result: "hi there" }));
    }
    return Promise.resolve(jsonResponse({ detail: "unexpected" }, 404));
  });
  stubMedia();
});

describe("MicPanel", () => {
  it("records, transcribes, sends to qwen and offers a speak button", async () => {
    const user = userEvent.setup();
    render(<MicPanel loopState="stopped" />);

    await user.click(screen.getByRole("button", { name: "Record voice message" }));
    const stopButton = await screen.findByRole("button", { name: "Stop recording" });
    expect(stopButton).toHaveAttribute("aria-pressed", "true");
    await user.click(stopButton);

    const transcript = screen.getByLabelText("Transcript");
    await waitFor(() => expect(transcript).toHaveValue("hello world"));
    expect(stopTrack).toHaveBeenCalled();

    const transcribe = calls.find((call) => call.url.endsWith("/audio/transcribe"));
    expect(transcribe?.init?.body).toBeInstanceOf(FormData);

    await user.click(screen.getByRole("button", { name: "Send to qwen" }));
    expect(await screen.findByText("hi there")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Speak message" })).toBeInTheDocument();

    const chat = calls.find((call) => call.url.endsWith("/chat"));
    expect(JSON.parse(String(chat?.init?.body))).toMatchObject({ agent: "qwen", mode: "sync" });
  });

  it("shows the permission error when the mic is denied", async () => {
    stubMedia(true);
    const user = userEvent.setup();
    render(<MicPanel loopState="stopped" />);
    await user.click(screen.getByRole("button", { name: "Record voice message" }));
    expect(await screen.findByText("microphone permission denied")).toBeInTheDocument();
  });

  it("warns when the always-on loop is running", () => {
    render(<MicPanel loopState="listening" />);
    expect(screen.getByText("the always-on loop may also hold the mic")).toBeInTheDocument();
  });
});
