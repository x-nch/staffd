import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

// React Testing Library does not auto-clean when vitest globals are disabled,
// so unmount rendered trees between tests explicitly.
afterEach(() => {
  cleanup();
});
