import { useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, TriangleAlert } from "lucide-react";
import { api, describeError, isApiError, type JobDetail, type JobStatus } from "../api";
import { useAuth } from "../auth/AuthContext";
import { Button } from "../components/Button";
import { PageHeader } from "../components/PageHeader";
import { StatusChip } from "../components/StatusChip";
import { EmptyState, ErrorPanel, Panel } from "../components/StateViews";
import { useResource } from "../lib/hooks";
import { absoluteTime } from "../lib/format";

type ActionKind = "cancel" | "delivered" | "resume";

const TERMINAL: ReadonlySet<JobStatus> = new Set<JobStatus>(["done", "failed", "cancelled"]);

async function resumeWith(id: string, decision: string): Promise<string> {
  const res = await api.resumeJob(id, decision);
  return res.status === "awaiting_approval"
    ? "Still awaiting approval - the agent needs another decision."
    : `Resumed - job is now ${res.status}.`;
}

export function JobDetailPage() {
  const { id = "" } = useParams<{ id: string }>();
  const { token, openModal } = useAuth();
  const connected = token !== null;

  const job = useResource((signal) => api.getJob(id, signal), [id, connected], {
    enabled: connected && id !== "",
  });

  const [decision, setDecision] = useState("yes");
  const [busy, setBusy] = useState<ActionKind | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);

  const act = async (kind: ActionKind, action: () => Promise<string>): Promise<void> => {
    setBusy(kind);
    setNotice(null);
    setActionError(null);
    try {
      setNotice(await action());
      job.reload();
    } catch (err) {
      setActionError(isApiError(err) && err.status === 409 ? err.detail : describeError(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <>
      <PageHeader
        title={
          <>
            Job <span className="page-header__id">{id}</span>
          </>
        }
      />
      <div className="page">
        <Link to="/" className="back-link">
          <ArrowLeft size={12} aria-hidden="true" />
          Back to jobs
        </Link>

        {!connected ? (
          <EmptyState
            title="Not connected"
            hint="Connect with your staffd API token to inspect this job."
            action={
              <Button variant="primary" onClick={openModal}>
                Connect
              </Button>
            }
          />
        ) : job.data === null ? (
          job.error !== null ? (
            <ErrorPanel message={job.error} onRetry={job.reload} />
          ) : (
            <DetailSkeleton />
          )
        ) : (
          <JobDetailView
            job={job.data.job}
            decision={decision}
            onDecisionChange={setDecision}
            busy={busy}
            notice={notice}
            actionError={actionError}
            onCancel={() =>
              void act("cancel", async () => {
                const res = await api.cancelJob(id);
                return res.cancelled
                  ? "Job cancelled."
                  : "Job was not running - nothing to cancel.";
              })
            }
            onDeliver={() =>
              void act("delivered", async () => {
                await api.markDelivered(id);
                return "Marked as delivered.";
              })
            }
            onApprove={() =>
              void act("resume", () => resumeWith(id, decision.trim() === "" ? "yes" : decision.trim()))
            }
            onReject={() => void act("resume", () => resumeWith(id, "no"))}
          />
        )}
      </div>
    </>
  );
}

interface JobDetailViewProps {
  job: JobDetail;
  decision: string;
  onDecisionChange: (value: string) => void;
  busy: ActionKind | null;
  notice: string | null;
  actionError: string | null;
  onCancel: () => void;
  onDeliver: () => void;
  onApprove: () => void;
  onReject: () => void;
}

function JobDetailView({
  job,
  decision,
  onDecisionChange,
  busy,
  notice,
  actionError,
  onCancel,
  onDeliver,
  onApprove,
  onReject,
}: JobDetailViewProps) {
  const terminal = TERMINAL.has(job.status);
  return (
    <div className="job-layout">
      <div className="job-main">
        <div className="job-title-row">
          <StatusChip status={job.status} />
          {!job.delivered && (
            <span className="undelivered-dot" role="img" title="Not delivered" aria-label="not delivered" />
          )}
        </div>

        {job.status === "awaiting_approval" && (
          <ApprovalBanner
            decision={decision}
            onDecisionChange={onDecisionChange}
            busy={busy}
            onApprove={onApprove}
            onReject={onReject}
          />
        )}

        <div className="action-bar">
          <Button variant="danger" onClick={onCancel} disabled={busy !== null || terminal}>
            {busy === "cancel" ? "Cancelling…" : "Cancel"}
          </Button>
          <Button onClick={onDeliver} disabled={busy !== null || job.delivered}>
            {busy === "delivered" ? "Marking…" : "Mark delivered"}
          </Button>
        </div>

        {(notice !== null || actionError !== null) && (
          <p
            className={`action-feedback${actionError !== null ? " action-feedback--error" : ""}`}
            role={actionError !== null ? "alert" : "status"}
          >
            {actionError ?? notice}
          </p>
        )}

        <div className="stack">
          <Panel title="Prompt">
            <pre className="prose">{job.prompt}</pre>
          </Panel>
          <Panel
            title="Result"
            meta={
              job.result_path !== null ? (
                <span className="mono" title={job.result_path}>
                  {job.result_path}
                </span>
              ) : undefined
            }
          >
            {job.result !== null ? (
              <pre className="prose">{job.result}</pre>
            ) : (
              <p className="muted">No result yet.</p>
            )}
          </Panel>
          {job.error !== null && (
            <Panel title="Error">
              <pre className="prose prose--error">{job.error}</pre>
            </Panel>
          )}
        </div>
      </div>

      <aside className="job-sidebar">
        <Panel title="Facts">
          <dl className="facts">
            <dt>thread</dt>
            <dd className="mono">{job.thread_id}</dd>
            <dt>agent</dt>
            <dd className="mono">{job.agent}</dd>
            <dt>origin</dt>
            <dd className="mono">{job.origin === "" ? "–" : job.origin}</dd>
            <dt>created</dt>
            <dd className="mono" title={job.created_at}>
              {absoluteTime(job.created_at)}
            </dd>
            <dt>updated</dt>
            <dd className="mono" title={job.updated_at}>
              {absoluteTime(job.updated_at)}
            </dd>
            <dt>delivered</dt>
            <dd className="mono">{job.delivered ? "yes" : "no"}</dd>
            <dt>draft slug</dt>
            <dd className="mono">{job.draft_slug ?? "–"}</dd>
          </dl>
        </Panel>
      </aside>
    </div>
  );
}

function ApprovalBanner({
  decision,
  onDecisionChange,
  busy,
  onApprove,
  onReject,
}: {
  decision: string;
  onDecisionChange: (value: string) => void;
  busy: ActionKind | null;
  onApprove: () => void;
  onReject: () => void;
}) {
  return (
    <section className="approval-banner" aria-label="Approval required">
      <div className="approval-banner__head">
        <TriangleAlert size={14} aria-hidden="true" />
        Approval required
      </div>
      <p className="approval-banner__text">
        This job is parked on a human-in-the-loop interrupt. Approving resumes it with your
        decision; rejecting resumes it with <span className="mono">no</span>.
      </p>
      <div className="approval-banner__controls">
        <label className="field field--inline">
          <span className="field__label">Decision</span>
          <input
            className="input input--mono decision-input"
            aria-label="Decision to resume with"
            value={decision}
            onChange={(event) => onDecisionChange(event.target.value)}
          />
        </label>
        <Button variant="primary" onClick={onApprove} disabled={busy !== null}>
          {busy === "resume" ? "Resuming…" : "Approve & resume"}
        </Button>
        <Button variant="danger" onClick={onReject} disabled={busy !== null}>
          Reject
        </Button>
      </div>
    </section>
  );
}

function DetailSkeleton() {
  return (
    <div className="job-layout" aria-hidden="true">
      <div className="job-main stack">
        <span className="skeleton skeleton--block" />
        <span className="skeleton skeleton--block skeleton--tall" />
        <span className="skeleton skeleton--block skeleton--tall" />
      </div>
      <div className="job-sidebar stack">
        <span className="skeleton skeleton--block skeleton--tall" />
      </div>
    </div>
  );
}
