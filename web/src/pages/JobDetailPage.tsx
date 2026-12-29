import { useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { ArrowLeft, TriangleAlert } from "lucide-react";
import {
  api,
  describeError,
  isAbortError,
  isApiError,
  isJobStatusEventPayload,
  jobEvents,
  type ApprovalInfoResponse,
  type JobDetail,
  type JobStatus,
} from "../api";
import { useAuth } from "../auth/AuthContext";
import { Button } from "../components/Button";
import { PageHeader } from "../components/PageHeader";
import { StatusChip } from "../components/StatusChip";
import { EmptyState, ErrorPanel, Panel } from "../components/StateViews";
import { useResource } from "../lib/hooks";
import { absoluteTime } from "../lib/format";

type ActionKind = "cancel" | "delivered" | "resume";

const TERMINAL: ReadonlySet<JobStatus> = new Set<JobStatus>(["done", "failed", "cancelled"]);

const FALLBACK_POLL_MS = 3000;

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

  const [busy, setBusy] = useState<ActionKind | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [approval, setApproval] = useState<ApprovalInfoResponse | null>(null);
  const [draftContent, setDraftContent] = useState("");
  const [saveBusy, setSaveBusy] = useState(false);
  const [approvalError, setApprovalError] = useState<string | null>(null);
  const [live, setLive] = useState<{
    status?: JobStatus;
    draft_slug?: string | null;
    error?: string | null;
  }>({});
  const [sseFailed, setSseFailed] = useState(false);
  const lastSeq = useRef<number | null>(null);

  const job = useResource((signal) => api.getJob(id, signal), [id, connected], {
    enabled: connected && id !== "",
    pollMs: sseFailed ? FALLBACK_POLL_MS : undefined,
  });

  useEffect(() => {
    if (!connected || id === "") return;
    setSseFailed(false);
    lastSeq.current = null;
    const controller = new AbortController();
    let disposed = false;

    const run = async (after_seq?: number): Promise<void> => {
      try {
        for await (const event of jobEvents(id, { after_seq, signal: controller.signal })) {
          if (disposed) return;
          if ("event" in event) {
            job.reload();
            return;
          }
          if (isJobStatusEventPayload(event.payload)) {
            const payload = event.payload;
            setLive((prev) => ({
              ...prev,
              status: payload.status,
              draft_slug: payload.draft_slug,
              error: payload.error,
            }));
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
  }, [id, connected]);

  useEffect(() => {
    const shouldFetch = connected && id !== "" && job.data?.job?.status === "awaiting_approval";
    if (!shouldFetch) {
      setApproval(null);
      setDraftContent("");
      setApprovalError(null);
      return;
    }
    let cancelled = false;
    api.getApproval(id)
      .then((info) => {
        if (!cancelled) {
          setApproval(info);
          setDraftContent(info.content);
          setApprovalError(null);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setApproval(null);
          setApprovalError(describeError(err));
        }
      });
    return () => {
      cancelled = true;
    };
  }, [id, connected, job.data?.job?.status]);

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

  const baseJob = job.data?.job ?? null;
  const displayJob = useMemo(() => {
    if (baseJob === null) return null;
    return {
      ...baseJob,
      ...(live.status !== undefined ? { status: live.status } : {}),
      ...(live.draft_slug !== undefined ? { draft_slug: live.draft_slug } : {}),
      ...(live.error !== undefined ? { error: live.error } : {}),
    };
  }, [baseJob, live]);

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
            job={displayJob as JobDetail}
            busy={busy}
            notice={notice}
            actionError={actionError}
            approval={approval}
            draftContent={draftContent}
            onDraftChange={setDraftContent}
            saveBusy={saveBusy}
            approvalError={approvalError}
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
            onApprove={() => void act("resume", () => resumeWith(id, "yes"))}
            onReject={() => void act("resume", () => resumeWith(id, "no"))}
            onSaveDraft={async () => {
              if (approval === null) return;
              setSaveBusy(true);
              setApprovalError(null);
              try {
                await api.updateApprovalDraft(id, { content: draftContent });
                setNotice("Draft saved.");
              } catch (err) {
                setApprovalError(
                  isApiError(err) && err.status === 409 ? err.detail : describeError(err),
                );
              } finally {
                setSaveBusy(false);
              }
            }}
          />
        )}
      </div>
    </>
  );
}

interface JobDetailViewProps {
  job: JobDetail;
  busy: ActionKind | null;
  notice: string | null;
  actionError: string | null;
  approval: ApprovalInfoResponse | null;
  draftContent: string;
  onDraftChange: (value: string) => void;
  saveBusy: boolean;
  approvalError: string | null;
  onCancel: () => void;
  onDeliver: () => void;
  onApprove: () => void;
  onReject: () => void;
  onSaveDraft: () => void;
}

function JobDetailView({
  job,
  busy,
  notice,
  actionError,
  approval,
  draftContent,
  onDraftChange,
  saveBusy,
  approvalError,
  onCancel,
  onDeliver,
  onApprove,
  onReject,
  onSaveDraft,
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
          <ApprovalCard
            approval={approval}
            draftContent={draftContent}
            onDraftChange={onDraftChange}
            saveBusy={saveBusy}
            approvalError={approvalError}
            busy={busy}
            onApprove={onApprove}
            onReject={onReject}
            onSaveDraft={onSaveDraft}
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

function ApprovalCard({
  approval,
  draftContent,
  onDraftChange,
  saveBusy,
  approvalError,
  busy,
  onApprove,
  onReject,
  onSaveDraft,
}: {
  approval: ApprovalInfoResponse | null;
  draftContent: string;
  onDraftChange: (value: string) => void;
  saveBusy: boolean;
  approvalError: string | null;
  busy: ActionKind | null;
  onApprove: () => void;
  onReject: () => void;
  onSaveDraft: () => void;
}) {
  if (approval === null) {
    return (
      <section className="approval-card" aria-label="Approval review">
        <p className="muted">Loading approval details…</p>
      </section>
    );
  }
  const disabled = busy !== null || saveBusy;
  return (
    <section className="approval-card" aria-label="Approval review">
      <div className="approval-card__head">
        <TriangleAlert size={14} aria-hidden="true" />
        Approval required
      </div>
      <p className="approval-card__action">
        <strong>Action:</strong> <span className="mono">{approval.action}</span>
      </p>
      <p className="approval-card__draft">
        <strong>Draft:</strong> <span className="mono" title={approval.draft}>
          {approval.draft}
        </span>
      </p>
      {approvalError !== null && (
        <p className="action-feedback action-feedback--error" role="alert">
          {approvalError}
        </p>
      )}
      <Panel title="Draft content">
        <textarea
          className="input input--block"
          value={draftContent}
          onChange={(event) => onDraftChange(event.target.value)}
          aria-label="Draft content"
        />
      </Panel>
      <div className="approval-card__controls">
        <Button variant="secondary" onClick={onSaveDraft} disabled={disabled}>
          {saveBusy ? "Saving…" : "Save draft"}
        </Button>
        <Button variant="primary" onClick={onApprove} disabled={disabled}>
          {busy === "resume" ? "Resuming…" : "Approve"}
        </Button>
        <Button variant="danger" onClick={onReject} disabled={disabled}>
          Reject
        </Button>
      </div>
      <p className="approval-card__hint">Draft path is a server location — shown for reference only.</p>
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
