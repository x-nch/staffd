import type { JobStatus } from "../api";

export const STATUS_LABELS: Record<JobStatus, string> = {
  queued: "queued",
  running: "running",
  awaiting_approval: "awaiting approval",
  done: "done",
  failed: "failed",
  cancelled: "cancelled",
};

interface StatusChipProps {
  status: JobStatus;
  /**
   * Announce status transitions politely. Use only where the chip reflects a
   * live job (chat job card) - not in tables that re-render on every poll.
   */
  live?: boolean;
}

export function StatusChip({ status, live = false }: StatusChipProps) {
  const chip = (
    <span className={`chip chip--${status}`}>
      <span className="chip__dot" aria-hidden="true" />
      {STATUS_LABELS[status]}
    </span>
  );
  if (!live) return chip;
  return (
    <span role="status" aria-label={`job status: ${STATUS_LABELS[status]}`}>
      {chip}
    </span>
  );
}
