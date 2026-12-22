import { useEffect, useRef } from "react";
import { Link } from "react-router-dom";
import { api, type JobDetail } from "../../api";
import { StatusChip } from "../../components/StatusChip";
import { useResource } from "../../lib/hooks";

interface JobCardProps {
  jobId: string;
  /** Called once when the job reaches a terminal state. Must be stable. */
  onFinished: (job: JobDetail) => void;
}

/** Live job card in the chat flow: polls GET /jobs/{id} until terminal. */
export function JobCard({ jobId, onFinished }: JobCardProps) {
  const job = useResource((signal) => api.getJob(jobId, signal), [jobId], { pollMs: 2000 });
  const detail = job.data?.job ?? null;
  const terminal =
    detail !== null &&
    (detail.status === "done" || detail.status === "failed" || detail.status === "cancelled");
  const notified = useRef(false);

  useEffect(() => {
    if (detail !== null && terminal && !notified.current) {
      notified.current = true;
      onFinished(detail);
    }
  }, [detail, terminal, onFinished]);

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
