import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import {
  api,
  isAbortError,
  isJobStatusEventPayload,
  jobEvents,
  type JobDetail,
  type JobStatus,
} from "../../api";
import { StatusChip } from "../../components/StatusChip";
import { useAuth } from "../../auth/AuthContext";
import { useResource } from "../../lib/hooks";

interface JobCardProps {
  jobId: string;
  /** Called once when the job reaches a terminal state. Must be stable. */
  onFinished: (job: JobDetail) => void;
}

const FALLBACK_POLL_MS = 2000;
const TERMINAL_STATUSES: ReadonlySet<JobStatus> = new Set([
  "done",
  "failed",
  "cancelled",
]);

/** Live job card in the chat flow: subscribes to job SSE, falls back to polling. */
export function JobCard({ jobId, onFinished }: JobCardProps) {
  const { token } = useAuth();
  const connected = token !== null;
  const [detail, setDetail] = useState<JobDetail | null>(null);
  const notified = useRef(false);
  const lastSeq = useRef<number | null>(null);
  const [sseFailed, setSseFailed] = useState(false);
  const terminal =
    detail !== null && TERMINAL_STATUSES.has(detail.status);

  const job = useResource(
    (signal) => api.getJob(jobId, signal),
    [jobId],
    { enabled: connected && jobId !== "", pollMs: sseFailed ? FALLBACK_POLL_MS : undefined },
  );

  useEffect(() => {
    if (job.data?.job) setDetail(job.data.job);
  }, [job.data]);

  useEffect(() => {
    if (detail !== null && terminal && !notified.current) {
      notified.current = true;
      onFinished(detail);
    }
  }, [detail, terminal, onFinished]);

  useEffect(() => {
    if (!connected || jobId === "") return;
    setSseFailed(false);
    lastSeq.current = null;
    const controller = new AbortController();
    let disposed = false;

    const run = async (after_seq?: number): Promise<void> => {
      try {
        for await (const event of jobEvents(jobId, { after_seq, signal: controller.signal })) {
          if (disposed) return;
          if ("event" in event) {
            let final: JobDetail | null = null;
            try {
              final = (await api.getJob(jobId, controller.signal)).job;
              setDetail(final);
            } catch {
              // Best effort to surface the final result.
            }
            if (!notified.current) {
              notified.current = true;
              const finished = final ?? detail ?? job.data?.job ?? null;
              if (finished !== null) onFinished(finished);
            }
            return;
          }
          if (isJobStatusEventPayload(event.payload)) {
            const payload = event.payload;
            setDetail((d) =>
              d === null
                ? null
                : {
                    ...d,
                    status: payload.status,
                    draft_slug: payload.draft_slug,
                    error: payload.error,
                  },
            );
            lastSeq.current = event.seq;
          }
        }
        if (!disposed && lastSeq.current !== null) {
          const seq = lastSeq.current;
          setTimeout(() => void run(seq), 1000);
        } else if (!disposed) {
          setSseFailed(true);
        }
      } catch (err) {
        if (disposed || isAbortError(err)) return;
        setSseFailed(true);
      }
    };

    void run();

    return () => {
      disposed = true;
      controller.abort();
    };
  }, [jobId, connected, onFinished]);

  return (
    <div className="job-card">
      <div className="job-card__head">
        <span className="job-card__label">job</span>
        <Link to={`/jobs/${jobId}`} className="job-card__id mono">
          {jobId}
        </Link>
        {detail !== null ? (
          <StatusChip status={detail.status} live />
        ) : (
          <span className="job-card__pending">queued…</span>
        )}
        {terminal && <span className="job-card__note">result added to thread</span>}
      </div>
      {detail?.error != null && <p className="job-card__error">{detail.error}</p>}
      {job.error !== null && <p className="job-card__error">{job.error}</p>}
    </div>
  );
}
