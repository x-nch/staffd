import { useState, type FormEvent, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { ArrowLeft, Plus, RotateCw } from "lucide-react";
import {
  API_HOST,
  api,
  describeError,
  type CreateDealRequest,
  type Deal,
  type DealDetailResponse,
} from "../api";
import { useAuth } from "../auth/AuthContext";
import { Button } from "../components/Button";
import { PageHeader } from "../components/PageHeader";
import { EmptyState, ErrorPanel, Panel, SkeletonRows } from "../components/StateViews";
import { useResource } from "../lib/hooks";
import { absoluteTime, relativeTime } from "../lib/format";

const COLUMNS = ["Title", "Stage", "Status", "Value", "Company", "Contact", "Created"] as const;

interface DealForm {
  title: string;
  company_id: string;
  contact_id: string;
  stage: string;
  value_usd: string;
  notes: string;
}

const EMPTY_FORM: DealForm = {
  title: "",
  company_id: "",
  contact_id: "",
  stage: "new",
  value_usd: "0",
  notes: "",
};

function formatUsd(value: number): string {
  return `$${value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function DealsTable({ deals, onOpen }: { deals: Deal[]; onOpen: (id: string) => void }) {
  return (
    <div className="table-wrap">
      <table className="jobs-table jobs-table--static" aria-label="Deals">
        <thead>
          <tr>
            {COLUMNS.map((column) => (
              <th key={column}>{column}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {deals.map((deal) => (
            <tr
              key={deal.id}
              tabIndex={0}
              aria-label={`Open deal ${deal.title}`}
              onClick={() => onOpen(deal.id)}
              onKeyDown={(event) => {
                if (event.key === "Enter" || event.key === " ") {
                  event.preventDefault();
                  onOpen(deal.id);
                }
              }}
            >
              <td>
                <span className="mono">{deal.title}</span>
                <span className="jobs-table__thread mono">{deal.id}</span>
              </td>
              <td>
                <span className="chip chip--neutral">{deal.stage}</span>
              </td>
              <td>
                <span className="chip chip--neutral">{deal.status}</span>
              </td>
              <td className="mono">{formatUsd(deal.value_usd)}</td>
              <td className="mono muted">{deal.company_id ?? "–"}</td>
              <td className="mono muted">{deal.contact_id ?? "–"}</td>
              <td className="mono muted" title={absoluteTime(deal.created_at)}>
                {relativeTime(deal.created_at)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function DealsTableSkeleton() {
  return (
    <div className="table-wrap">
      <table className="jobs-table jobs-table--static" aria-label="Deals">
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

function DealDetailView({ detail }: { detail: DealDetailResponse }) {
  const { deal, activities } = detail;
  return (
    <div className="stack">
      <Panel
        title={deal.title}
        meta={
          <span className="mono" title={deal.id}>
            {deal.id}
          </span>
        }
      >
        <div className="stack-sm">
          <div className="chip-row">
            <span className="chip chip--neutral">stage: {deal.stage}</span>
            <span className="chip chip--neutral">status: {deal.status}</span>
            <span className="chip chip--neutral mono">{formatUsd(deal.value_usd)}</span>
          </div>
          <dl className="facts">
            <dt>company_id</dt>
            <dd className="mono">{deal.company_id ?? "–"}</dd>
            <dt>contact_id</dt>
            <dd className="mono">{deal.contact_id ?? "–"}</dd>
            <dt>created</dt>
            <dd className="mono" title={absoluteTime(deal.created_at)}>
              {absoluteTime(deal.created_at)}
            </dd>
            <dt>updated</dt>
            <dd className="mono" title={absoluteTime(deal.updated_at)}>
              {absoluteTime(deal.updated_at)}
            </dd>
          </dl>
          {deal.notes !== "" && <pre className="prose">{deal.notes}</pre>}
        </div>
      </Panel>

      <Panel
        title="Activities"
        meta={
          <span className="mono">
            GET /crm/deals/{deal.id} · {activities.length}
          </span>
        }
      >
        {activities.length === 0 ? (
          <p className="muted">No activities recorded for this deal.</p>
        ) : (
          <div className="table-wrap table-wrap--flush">
            <table className="jobs-table jobs-table--static" aria-label="Deal activities">
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Kind</th>
                  <th>Summary</th>
                </tr>
              </thead>
              <tbody>
                {activities.map((activity) => (
                  <tr key={activity.id}>
                    <td className="mono muted" title={absoluteTime(activity.created_at)}>
                      {absoluteTime(activity.created_at)}
                    </td>
                    <td className="mono">{activity.kind}</td>
                    <td>{activity.summary}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Panel>
    </div>
  );
}

function CreateDealForm({
  onCreated,
  onCancel,
}: {
  onCreated: (deal: Deal) => void;
  onCancel: () => void;
}) {
  const [form, setForm] = useState<DealForm>(EMPTY_FORM);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const update = <K extends keyof DealForm>(key: K, value: DealForm[K]): void => {
    setForm((prev) => ({ ...prev, [key]: value }));
  };

  const submit = async (event: FormEvent<HTMLFormElement>): Promise<void> => {
    event.preventDefault();
    const title = form.title.trim();
    if (title === "") {
      setError("Deal title must not be empty.");
      return;
    }
    const valueUsd = Number(form.value_usd);
    if (form.value_usd.trim() === "" || !Number.isFinite(valueUsd) || valueUsd < 0) {
      setError("Value must be a non-negative number.");
      return;
    }
    const body: CreateDealRequest = {
      title,
      stage: form.stage.trim() === "" ? "new" : form.stage.trim(),
      value_usd: valueUsd,
      notes: form.notes,
    };
    const companyId = form.company_id.trim();
    const contactId = form.contact_id.trim();
    if (companyId !== "") body.company_id = companyId;
    if (contactId !== "") body.contact_id = contactId;

    setBusy(true);
    setError(null);
    try {
      const response = await api.createDeal(body);
      setForm(EMPTY_FORM);
      onCreated(response.deal);
    } catch (err) {
      setError(describeError(err));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Panel title="New deal" meta={<span className="mono">POST /crm/deals</span>}>
      <form className="form-grid" onSubmit={(event) => void submit(event)}>
        <div className="field">
          <label className="field__label" htmlFor="deal-title">
            Title
          </label>
          <input
            id="deal-title"
            className="input"
            value={form.title}
            onChange={(event) => update("title", event.target.value)}
            placeholder="Acme platform rollout"
            required
          />
        </div>
        <div className="grid-2">
          <div className="field">
            <label className="field__label" htmlFor="deal-stage">
              Stage
            </label>
            <input
              id="deal-stage"
              className="input input--mono"
              value={form.stage}
              onChange={(event) => update("stage", event.target.value)}
              placeholder="new"
            />
          </div>
          <div className="field">
            <label className="field__label" htmlFor="deal-value">
              Value (USD)
            </label>
            <input
              id="deal-value"
              className="input input--mono"
              type="number"
              min="0"
              step="any"
              value={form.value_usd}
              onChange={(event) => update("value_usd", event.target.value)}
            />
          </div>
          <div className="field">
            <label className="field__label" htmlFor="deal-company">
              Company id (optional)
            </label>
            <input
              id="deal-company"
              className="input input--mono"
              value={form.company_id}
              onChange={(event) => update("company_id", event.target.value)}
              placeholder="company id"
            />
          </div>
          <div className="field">
            <label className="field__label" htmlFor="deal-contact">
              Contact id (optional)
            </label>
            <input
              id="deal-contact"
              className="input input--mono"
              value={form.contact_id}
              onChange={(event) => update("contact_id", event.target.value)}
              placeholder="contact id"
            />
          </div>
        </div>
        <div className="field">
          <label className="field__label" htmlFor="deal-notes">
            Notes
          </label>
          <textarea
            id="deal-notes"
            className="input form-textarea"
            rows={3}
            value={form.notes}
            onChange={(event) => update("notes", event.target.value)}
            placeholder="Context for this deal"
          />
        </div>
        {error !== null && <p className="form-error" role="alert">{error}</p>}
        <div className="form-actions">
          <Button variant="ghost" onClick={onCancel} disabled={busy}>
            Cancel
          </Button>
          <Button variant="primary" type="submit" disabled={busy}>
            {busy ? "Creating…" : "Create deal"}
          </Button>
        </div>
      </form>
    </Panel>
  );
}

/** CRM deals list, creation form and deal detail (all three /crm/deals routes). */
export function CrmPage() {
  const { token, openModal } = useAuth();
  const connected = token !== null;
  const [searchParams, setSearchParams] = useSearchParams();
  const status = searchParams.get("status") ?? "";
  const stage = searchParams.get("stage") ?? "";

  const selectedId = searchParams.get("deal");
  const [showCreate, setShowCreate] = useState(false);
  const [createdDeal, setCreatedDeal] = useState<Deal | null>(null);

  const deals = useResource(
    (signal) => api.listDeals({ status, stage }, signal),
    [status, stage, connected],
    { enabled: connected },
  );

  const detail = useResource((signal) => api.getDeal(selectedId ?? "", signal), [selectedId, connected], {
    enabled: connected && selectedId !== null,
  });

  const updateParams = (mutate: (next: URLSearchParams) => void): void => {
    setSearchParams(
      (prev) => {
        const next = new URLSearchParams(prev);
        mutate(next);
        return next;
      },
      { replace: true },
    );
  };

  const setFilter = (key: "status" | "stage", value: string): void => {
    updateParams((next) => {
      next.delete("deal");
      if (value === "") next.delete(key);
      else next.set(key, value);
    });
  };

  const openDeal = (id: string): void => {
    setShowCreate(false);
    setCreatedDeal(null);
    updateParams((next) => next.set("deal", id));
  };

  const closeDeal = (): void => {
    updateParams((next) => next.delete("deal"));
  };

  let body: ReactNode;
  if (!connected) {
    body = (
      <EmptyState
        title="Not connected"
        hint={`Enter your staffd API token to load CRM deals from ${API_HOST}.`}
        action={
          <Button variant="primary" onClick={openModal}>
            Connect
          </Button>
        }
      />
    );
  } else if (selectedId !== null) {
    body = (
      <>
        <div className="action-bar">
          <Button variant="ghost" onClick={closeDeal}>
            <ArrowLeft size={12} aria-hidden="true" />
            Back to deals
          </Button>
        </div>
        {detail.data === null ? (
          detail.error !== null ? (
            <ErrorPanel message={detail.error} onRetry={detail.reload} />
          ) : (
            <div className="stack" aria-hidden="true">
              <span className="skeleton skeleton--block skeleton--tall" />
              <span className="skeleton skeleton--block skeleton--tall" />
            </div>
          )
        ) : (
          <DealDetailView detail={detail.data} />
        )}
      </>
    );
  } else {
    let list: ReactNode;
    if (deals.data === null) {
      list =
        deals.error !== null ? (
          <ErrorPanel message={deals.error} onRetry={deals.reload} />
        ) : (
          <DealsTableSkeleton />
        );
    } else if (deals.data.deals.length === 0) {
      list = (
        <EmptyState
          title="No deals found"
          hint={
            status !== "" || stage !== ""
              ? "Adjust the status or stage filter, or create a deal."
              : "Create a deal to start tracking it here."
          }
        />
      );
    } else {
      list = <DealsTable deals={deals.data.deals} onOpen={openDeal} />;
    }

    body = (
      <div className="stack">
        {showCreate && (
          <CreateDealForm
            onCancel={() => setShowCreate(false)}
            onCreated={(deal) => {
              setCreatedDeal(deal);
              setShowCreate(false);
              deals.reload();
            }}
          />
        )}
        {createdDeal !== null && (
          <Panel title="Deal created" meta={<span className="mono">201 · {createdDeal.id}</span>}>
            <div className="kv-row">
              <span>{createdDeal.title}</span>
              <span className="chip chip--neutral mono">{formatUsd(createdDeal.value_usd)}</span>
              <span className="toolbar__spacer" />
              <Button variant="primary" onClick={() => openDeal(createdDeal.id)}>
                Open deal
              </Button>
              <Button variant="ghost" onClick={() => setCreatedDeal(null)}>
                Dismiss
              </Button>
            </div>
          </Panel>
        )}
        {deals.error !== null && deals.data !== null && (
          <ErrorPanel message={deals.error} onRetry={deals.reload} />
        )}
        {list}
      </div>
    );
  }

  return (
    <>
      <PageHeader
        title="CRM"
        actions={
          <>
            <Button variant="ghost" onClick={deals.reload} disabled={!connected || deals.loading}>
              <RotateCw
                size={12}
                className={deals.refreshing ? "spin" : undefined}
                aria-hidden="true"
              />
              Refresh
            </Button>
            <Button
              variant="primary"
              onClick={() => {
                closeDeal();
                setShowCreate((open) => !open);
              }}
              disabled={!connected}
            >
              <Plus size={13} aria-hidden="true" />
              New deal
            </Button>
          </>
        }
      />
      <div className="page">
        {connected && selectedId === null && (
          <div className="toolbar">
            <label className="field field--inline">
              <span className="field__label">Status</span>
              <input
                className="input input--mono search-input"
                aria-label="Filter by status"
                placeholder="e.g. open"
                value={status}
                onChange={(event) => setFilter("status", event.target.value)}
              />
            </label>
            <label className="field field--inline">
              <span className="field__label">Stage</span>
              <input
                className="input input--mono search-input"
                aria-label="Filter by stage"
                placeholder="e.g. new"
                value={stage}
                onChange={(event) => setFilter("stage", event.target.value)}
              />
            </label>
            <span className="toolbar__spacer" />
            <span className="muted small-note mono">
              GET /crm/deals
              {status !== "" || stage !== "" ? "?" : ""}
              {status !== "" ? `status=${encodeURIComponent(status)}` : ""}
              {status !== "" && stage !== "" ? "&" : ""}
              {stage !== "" ? `stage=${encodeURIComponent(stage)}` : ""}
            </span>
          </div>
        )}
        {body}
      </div>
    </>
  );
}
