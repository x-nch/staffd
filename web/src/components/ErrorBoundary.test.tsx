import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ErrorBoundary } from "./ErrorBoundary";

function Boom(): never {
  throw new Error("kaboom");
}

describe("ErrorBoundary", () => {
  beforeEach(() => {
    vi.spyOn(console, "error").mockImplementation(() => {});
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders children normally when nothing throws", () => {
    render(
      <ErrorBoundary>
        <p>ok</p>
      </ErrorBoundary>,
    );

    expect(screen.getByText("ok")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows an error panel with a retry button when a child crashes during render", async () => {
    render(
      <ErrorBoundary>
        <Boom />
      </ErrorBoundary>,
    );

    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Render error: Error: kaboom");
    expect(within(alert).getByRole("button", { name: "Retry" })).toBeInTheDocument();
  });

  it("clears the error and re-renders the children when the retry button is clicked", async () => {
    const user = userEvent.setup();
    let crash = true;
    function CrashGate() {
      if (crash) throw new Error("kaboom");
      return <span data-testid="count">recovered</span>;
    }

    render(<ErrorBoundary><CrashGate /></ErrorBoundary>);

    await screen.findByRole("alert");

    crash = false;
    await user.click(
      within(screen.getByRole("alert")).getByRole("button", { name: "Retry" }),
    );

    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(await screen.findByTestId("count")).toHaveTextContent("recovered");
  });
});
