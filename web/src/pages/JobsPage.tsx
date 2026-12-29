import { useEffect, useMemo, useState, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";
import { Plus, RotateCw } from "lucide-react";
import { API_HOST, api, JOB_STATUSES, type JobStatus, type JobSummary } from "../api";
import { useAuth } from "../auth/AuthContext";
import { Button } from "../components/Button";
import { PageHeader } from "../components/PageHeader";
import { STATUS_LABELS, StatusChip } from "../components/StatusChip";
import { EmptyState, ErrorPanel, SkeletonRows } from "../components/StateViews";
import { useResource } from "../lib/hooks";
import { absoluteTime, relativeTime, truncate } from "../lib/format";

type StatusFilter = JobStatus | "all";

const COLUMNS = ["Status", "Job", "Agent", "Origin", "Prompt", "Created"] as const;

function JobsTable({ jobs, onOpen }: { jobs: JobSummary[]; onOpen: (id: string) => void }) {
  return (
    <div className="table-wrap">
      <table className="jobs-table" aria-label="Jobs">
        <thead>
          <tr>
            {COLUMNS.map((column) => (
              <th key={column}>{column}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {jobs.map((job) => (
            <tr
              key={job.id}
              tabIndex={0}
              aria-label={`Open job ${job.id}`}
              onClick={() => onOpen(job.id)}
              onKeyDown={(event) => {
                if (event.key === "Enter" || event.key === " ") {
                  event.preventDefault();
                  onOpen(job.id);
                }
              }}
            >
              <td className="jobs-table__status">
                <StatusChip status={job.status} />
                {!job.delivered && (
                  <span
                    className="undelivered-dot"
                    role="img"
                    title="Not delivered"
                    aria-label="not delivered"
                  />
                )}
              </td>
              <td className="jobs-table__id">
                <span className="mono jobs-table__job-id">{job.id}</span>
                <span className="jobs-table__thread" title={job.thread_id}>
                  {job.thread_id}
                </span>
              </td>
              <td>{job.agent}</td>
              <td className="muted">{job.origin === "" ? "–" : job.origin}</td>
              <td className="jobs-table__prompt">
                <span title={job.prompt}>{truncate(job.prompt, 80) || "–"}</span>
              </td>
              <td className="mono muted" title={absoluteTime(job.created_at)}>
                {relativeTime(job.created_at)}
              </td>
            </tr>
          ))}
        </tbody>
        <tfoot>
          <tr>
            <td colSpan={COLUMNS.length} className="jobs-table__note">
              Prompt preview is not exposed by the jobs list API yet - open a job to read its
              prompt.
            </td>
          </tr>
        </tfoot>
      </table>
    </div>
  );
}

function JobsTableSkeleton() {
  return (
    <div className="table-wrap">
      <table className="jobs-table">
        <thead>
          <tr>
            {COLUMNS.map((column) => (
              <th key={column}>{column}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          <SkeletonRows columns={COLUMNS.length} />
        </tbody>
      </table>
    </div>
  );
}

export function JobsPage() {
  const { token, openModal } = useAuth();
  const navigate = useNavigate();
  const connected = token !== null;

  const [undeliveredOnly, setUndeliveredOnly] = useState(false);
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [threadQuery, setThreadQuery] = useState("");
  const [limit] = useState(25);
  const [offset, setOffset] = useState(0);

  const jobs = useResource(
    (signal) =>
      api.listJobs({ undelivered: undeliveredOnly, limit, offset }, signal),
    [undeliveredOnly, limit, offset, connected],
    { enabled: connected, pollMs: 5000 },
  );

  const all = useMemo<JobSummary[]>(() => jobs.data?.jobs ?? [], [jobs.data]);
  const total = jobs.data?.total ?? 0;

  useEffect(() => {
    setOffset(0);
  }, [undeliveredOnly]);

  const counts = useMemo<Record<JobStatus, number>>(() => {
    const next: Record<JobStatus, number> = {
      queued: 0,
      running: 0,
      awaiting_approval: 0,
      done: 0,
      failed: 0,
      cancelled: 0,
    };
    for (const job of all) next[job.status] += 1;
    return next;
  }, [all]);

  const query = threadQuery.trim().toLowerCase();
  const visible = all.filter(
    (job) =>
      (statusFilter === "all" || job.status === statusFilter) &&
      (query === "" || job.thread_id.toLowerCase().includes(query)),
  );

  const openJob = (id: string): void => {
    navigate(`/jobs/${id}`);
  };

  const page = Math.floor(offset / limit) + 1;
  const pageCount = Math.max(1, Math.ceil(total / limit));
  const hasPrev = offset > 0;
  const hasNext = offset + limit < total;
  const showingFrom = Math.min(offset + 1, total);
  const showingTo = Math.min(offset + limit, total);

  let body: ReactNode;
  if (!connected) {
    body = (
      <EmptyState
        title="Not connected"
        hint={`Enter your staffd API token to load jobs from ${API_HOST}.`}
        action={
          <Button variant="primary" onClick={openModal}>
            Connect
          </Button>
        }
      />
    );
  } else if (jobs.data === null) {
    body =
      jobs.error !== null ? (
        <ErrorPanel message={jobs.error} onRetry={jobs.reload} />
      ) : (
        <JobsTableSkeleton />
      );
  } else if (all.length === 0) {
    body = (
      <EmptyState
        title="No jobs yet"
        hint="Runs started from the API, A2A peers or schedules will appear here."
      />
    );
  } else if (visible.length === 0) {
    body = <EmptyState title="No jobs match" hint="Adjust the status filter or thread search." />;
  } else {
    body = <JobsTable jobs={visible} onOpen={openJob} />;
  }

  return (
    <>
      <PageHeader
        title="Jobs"
        actions={
          <Button variant="primary" onClick={() => navigate("/run")}>
            <Plus size={13} aria-hidden="true" />
            New run
          </Button>
        }
      />
      <div className="page">
        {connected && (
          <div className="toolbar">
            <div className="status-filters" role="group" aria-label="Filter by status">
              <button
                type="button"
                className={`status-pill${statusFilter === "all" ? " status-pill--active" : ""}`}
                aria-pressed={statusFilter === "all"}
                onClick={() => setStatusFilter("all")}
              >
                all
                <span className="status-pill__count">{all.length}</span>
              </button>
              {JOB_STATUSES.map((status) => (
                <button
                  key={status}
                  type="button"
                  className={`status-pill${statusFilter === status ? " status-pill--active" : ""}`}
                  aria-pressed={statusFilter === status}
                  onClick={() => setStatusFilter(status)}
                >
                  <span className={`status-pill__dot status-pill__dot--${status}`} aria-hidden="true" />
                  {STATUS_LABELS[status]}
                  <span className="status-pill__count">{counts[status]}</span>
                </button>
              ))}
            </div>
            <span className="toolbar__spacer" />
            <input
              className="input input--mono search-input"
              placeholder="search thread id…"
              aria-label="Search by thread id"
              value={threadQuery}
              onChange={(event) => setThreadQuery(event.target.value)}
            />
            <label className="toggle">
              <input
                type="checkbox"
                checked={undeliveredOnly}
                onChange={(event) => setUndeliveredOnly(event.target.checked)}
              />
              Undelivered only
            </label>
            <Button variant="ghost" onClick={jobs.reload} disabled={jobs.loading}>
              <RotateCw size={12} className={jobs.refreshing ? "spin" : undefined} aria-hidden="true" />
              Refresh
            </Button>
            <div className="pagination">
              <button
                type="button"
                disabled={!hasPrev}
                onClick={() => setOffset((prev) => Math.max(0, prev - limit))}
              >
                Prev
              </button>
              <span className="pagination__page">
                {page} of {pageCount}
              </span>
              <button
                type="button"
                disabled={!hasNext}
                onClick={() => setOffset((prev) => prev + limit)}
              >
                Next
              </button>
              <span className="pagination__count">{showingFrom}–{showingTo} of {total}</span>
            </div>
          </div>
        )}
        {connected && jobs.error !== null && jobs.data !== null && (
          <div className="stack-sm">
            <ErrorPanel message={jobs.error} onRetry={jobs.reload} />
          </div>
        )}
        {body}
      </div>
    </>
  );
}
