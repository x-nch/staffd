import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { STATUS_LABELS, StatusChip } from "./StatusChip";
import type { JobStatus } from "../api";

const cases: [JobStatus, string][] = [
  ["queued", "queued"],
  ["running", "running"],
  ["awaiting_approval", "awaiting approval"],
  ["done", "done"],
  ["failed", "failed"],
  ["cancelled", "cancelled"],
];

describe("StatusChip", () => {
  it.each(cases)("renders the %s status as %j", (status, label) => {
    render(<StatusChip status={status} />);

    const chip = screen.getByText(label);
    expect(chip).toBeInTheDocument();
    expect(chip).toHaveClass(`chip--${status}`);
    expect(STATUS_LABELS[status]).toBe(label);
  });
});
