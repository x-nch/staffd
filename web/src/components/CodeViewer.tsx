import type { ReactNode } from "react";

/** Scrollable mono code block used for JSON payloads and text dumps. */
export function CodeViewer({ code, label }: { code: string; label?: ReactNode }) {
  return (
    <div className="code-viewer-block">
      {label !== undefined && <div className="code-viewer__label">{label}</div>}
      <pre className="code-viewer">{code}</pre>
    </div>
  );
}
