import { beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { TokenModal } from "./TokenModal";
import { ApiError, api } from "../api";

// vi.mock is hoisted above the module body, so the auth stub must be hoisted too.
const auth = vi.hoisted(() => ({
  token: null as string | null,
  connected: false,
  modalOpen: true,
  authError: null as string | null,
  openModal: vi.fn(),
  closeModal: vi.fn(),
  saveToken: vi.fn(),
  disconnect: vi.fn(),
}));

vi.mock("./AuthContext", () => ({ useAuth: () => auth }));

const agents = { staff: [], opencode: [], chat_models: [] };

beforeEach(() => {
  vi.clearAllMocks();
  Object.assign(auth, {
    token: null,
    connected: false,
    modalOpen: true,
    authError: null,
  });
});

describe("TokenModal", () => {
  it("renders the masked token field and the connect controls", () => {
    render(<TokenModal />);

    expect(screen.getByPlaceholderText("STAFFD_API_TOKEN")).toHaveAttribute("type", "password");
    expect(screen.getByRole("button", { name: "Connect" })).toBeInTheDocument();
    expect(screen.getByRole("checkbox", { name: /remember in this browser/i })).toBeChecked();
  });

  it("shows the inline auth error it was given", () => {
    auth.authError = "The stored token was rejected (401). Connect with a valid token.";
    render(<TokenModal />);

    expect(screen.getByRole("alert")).toHaveTextContent(/stored token was rejected \(401\)/i);
  });

  it("toggles the remember checkbox", async () => {
    const user = userEvent.setup();
    render(<TokenModal />);

    const checkbox = screen.getByRole("checkbox", { name: /remember in this browser/i });
    await user.click(checkbox);
    expect(checkbox).not.toBeChecked();
    await user.click(checkbox);
    expect(checkbox).toBeChecked();
  });

  it("submits the entered token through the auth handler", async () => {
    const probe = vi.spyOn(api, "probeToken").mockResolvedValue(agents);
    const user = userEvent.setup();
    render(<TokenModal />);

    await user.type(screen.getByPlaceholderText("STAFFD_API_TOKEN"), "tok-123");
    await user.click(screen.getByRole("button", { name: "Connect" }));

    expect(probe).toHaveBeenCalledWith("tok-123");
    expect(auth.saveToken).toHaveBeenCalledWith("tok-123", true);
  });

  it("passes remember=false when the checkbox was unchecked", async () => {
    vi.spyOn(api, "probeToken").mockResolvedValue(agents);
    const user = userEvent.setup();
    render(<TokenModal />);

    await user.type(screen.getByPlaceholderText("STAFFD_API_TOKEN"), "tok-456");
    await user.click(screen.getByRole("checkbox", { name: /remember in this browser/i }));
    await user.click(screen.getByRole("button", { name: "Connect" }));

    expect(auth.saveToken).toHaveBeenCalledWith("tok-456", false);
  });

  it("surfaces a rejected token inline instead of saving it", async () => {
    vi.spyOn(api, "probeToken").mockRejectedValue(new ApiError(401, "unauthorized", null));
    const user = userEvent.setup();
    render(<TokenModal />);

    await user.type(screen.getByPlaceholderText("STAFFD_API_TOKEN"), "bad-token");
    await user.click(screen.getByRole("button", { name: "Connect" }));

    expect(screen.getByRole("alert")).toHaveTextContent(/rejected this token \(401\)/i);
    expect(auth.saveToken).not.toHaveBeenCalled();
  });

  it("refuses to submit an empty token", async () => {
    const probe = vi.spyOn(api, "probeToken");
    const user = userEvent.setup();
    render(<TokenModal />);

    await user.click(screen.getByRole("button", { name: "Connect" }));

    expect(screen.getByRole("alert")).toHaveTextContent(/enter the api token first/i);
    expect(probe).not.toHaveBeenCalled();
    expect(auth.saveToken).not.toHaveBeenCalled();
  });
});
