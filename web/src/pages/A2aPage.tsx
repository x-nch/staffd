import { API_BASE, api } from "../api";
import { CodeViewer } from "../components/CodeViewer";
import { CopyButton } from "../components/CopyButton";
import { PageHeader } from "../components/PageHeader";
import { ErrorPanel, Panel } from "../components/StateViews";
import { useResource } from "../lib/hooks";

const ENDPOINTS = [
  { method: "GET", path: "/.well-known/agent-card.json", auth: "public" },
  { method: "POST", path: "/a2a", auth: "A2A token" },
  { method: "POST", path: "/a2a/stream", auth: "A2A token" },
] as const;

/** The public A2A agent card (no auth) plus the static A2A endpoint contract. */
export function A2aPage() {
  const card = useResource((signal) => api.agentCard(signal), []);
  const cardUrl = `${API_BASE}/.well-known/agent-card.json`;

  return (
    <>
      <PageHeader title="A2A" />
      <div className="page stack">
        <Panel
          title="Agent card"
          meta={
            <span className="row-actions">
              {card.data !== null && <span className="chip chip--done">200</span>}
              <CopyButton text={cardUrl} label="Copy URL" />
            </span>
          }
        >
          <p className="mono muted small-note">{cardUrl}</p>
          {card.data === null ? (
            card.error !== null ? (
              <ErrorPanel message={card.error} onRetry={card.reload} />
            ) : (
              <span className="skeleton skeleton--block" aria-hidden="true" />
            )
          ) : (
            <CodeViewer code={JSON.stringify(card.data, null, 2)} />
          )}
        </Panel>

        <Panel title="Endpoints">
          <div className="table-wrap table-wrap--flush">
            <table className="jobs-table jobs-table--static" aria-label="A2A endpoints">
              <thead>
                <tr>
                  <th>Method</th>
                  <th>Path</th>
                  <th>Auth</th>
                </tr>
              </thead>
              <tbody>
                {ENDPOINTS.map((endpoint) => (
                  <tr key={endpoint.path}>
                    <td className="mono">{endpoint.method}</td>
                    <td className="mono">{endpoint.path}</td>
                    <td className={endpoint.auth === "public" ? "muted" : undefined}>{endpoint.auth}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="muted small-note note-pad">The A2A token is never valid on operator routes.</p>
        </Panel>
      </div>
    </>
  );
}
