import { useMemo } from "react";
import { RotateCw } from "lucide-react";
import { api } from "../api";
import { useAuth } from "../auth/AuthContext";
import { Button } from "../components/Button";
import { PageHeader } from "../components/PageHeader";
import { EmptyState, ErrorPanel, Panel } from "../components/StateViews";
import { useResource } from "../lib/hooks";
import { absoluteTime, relativeTime } from "../lib/format";

function PanelSkeleton() {
  return (
    <div className="stack-sm" aria-hidden="true">
      <span className="skeleton" style={{ width: "40%" }} />
      <span className="skeleton" style={{ width: "70%" }} />
      <span className="skeleton" style={{ width: "55%" }} />
    </div>
  );
}

function formatUsd(value: number): string {
  return `$${value.toFixed(4)}`;
}

function formatCap(value: number): string {
  return value > 0 ? formatUsd(value) : "off";
}

/** Read-only system overview: health, schedule, MCP registry, spend, metrics. */
export function SystemPage() {
  const { token, openModal } = useAuth();
  const connected = token !== null;

  const health = useResource((signal) => api.health(signal), [connected], { enabled: connected });
  const schedule = useResource((signal) => api.schedule(signal), [connected], { enabled: connected });
  const mcp = useResource((signal) => api.mcp(signal), [connected], { enabled: connected });
  const spend = useResource((signal) => api.spend(signal), [connected], { enabled: connected });
  const metrics = useResource((signal) => api.metrics(signal), [connected], { enabled: connected });

  const groupedTools = useMemo(() => {
    const groups = new Map<string, string[]>();
    for (const tool of mcp.data?.tools ?? []) {
      const [server = "other", ...rest] = tool.split("__");
      const list = groups.get(server) ?? [];
      list.push(rest.length > 0 ? rest.join("__") : tool);
      groups.set(server, list);
    }
    return [...groups.entries()].sort(([a], [b]) => a.localeCompare(b));
  }, [mcp.data]);

  const roleSpendToday = useMemo(
    () => Object.entries(spend.data?.by_role_today ?? {}).sort(([a], [b]) => a.localeCompare(b)),
    [spend.data],
  );

  const metricSamples = useMemo(() => {
    const lines = (metrics.data ?? "")
      .split("\n")
      .map((line) => line.trim())
      .filter((line) => line !== "" && !line.startsWith("#"));
    return { shown: lines.slice(0, 24), total: lines.length };
  }, [metrics.data]);

  const refreshAll = (): void => {
    health.reload();
    schedule.reload();
    mcp.reload();
    spend.reload();
    metrics.reload();
  };

  return (
    <>
      <PageHeader
        title="System"
        actions={
          <Button variant="ghost" onClick={refreshAll} disabled={!connected}>
            <RotateCw
              size={12}
              className={
                health.refreshing || schedule.refreshing || mcp.refreshing || spend.refreshing
                  ? "spin"
                  : undefined
              }
              aria-hidden="true"
            />
            Refresh
          </Button>
        }
      />
      <div className="page">
        {!connected ? (
          <EmptyState
            title="Not connected"
            hint="Connect with your staffd API token to inspect the system."
            action={
              <Button variant="primary" onClick={openModal}>
                Connect
              </Button>
            }
          />
        ) : (
          <div className="grid-2">
            <Panel title="Health" meta={<span className="mono">GET /health</span>}>
              {health.data === null ? (
                health.error !== null ? (
                  <ErrorPanel message={health.error} onRetry={health.reload} />
                ) : (
                  <PanelSkeleton />
                )
              ) : (
                <div className="stack-sm">
                  <div className="kv-row">
                    <span className={`state state--${health.data.status === "ok" ? "on" : "off"}`}>
                      <span className="state__dot" />
                      {health.data.status}
                    </span>
                    <span className="muted small-note">{health.data.staff.length} staff agents</span>
                  </div>
                  <div className="chip-row">
                    {health.data.staff.map((name) => (
                      <span key={name} className="chip chip--neutral">
                        {name}
                      </span>
                    ))}
                  </div>
                </div>
              )}
            </Panel>

            <Panel title="MCP" meta={<span className="mono">GET /mcp</span>}>
              {mcp.data === null ? (
                mcp.error !== null ? (
                  <ErrorPanel message={mcp.error} onRetry={mcp.reload} />
                ) : (
                  <PanelSkeleton />
                )
              ) : (
                <div className="stack-sm">
                  <div className="kv-row">
                    <span className="muted small-note">
                      {mcp.data.servers.length} servers · {mcp.data.tools.length} tools
                    </span>
                  </div>
                  <div className="chip-row">
                    {mcp.data.servers.map((server) => (
                      <span key={server} className="chip chip--neutral">
                        {server}
                      </span>
                    ))}
                  </div>
                  <details className="details">
                    <summary>show tools</summary>
                    <div className="details__body">
                      {groupedTools.map(([server, tools]) => (
                        <div key={server} className="tool-group">
                          <span className="tool-group__server mono">{server}</span>
                          <ul className="tool-group__list">
                            {tools.map((tool) => (
                              <li key={tool} className="mono">
                                {tool}
                              </li>
                            ))}
                          </ul>
                        </div>
                      ))}
                    </div>
                  </details>
                </div>
              )}
            </Panel>

            <Panel
              title="Schedule"
              meta={<span className="mono">GET /schedule</span>}
              className="panel--wide"
            >
              {schedule.data === null ? (
                schedule.error !== null ? (
                  <ErrorPanel message={schedule.error} onRetry={schedule.reload} />
                ) : (
                  <PanelSkeleton />
                )
              ) : schedule.data.entries.length === 0 ? (
                <p className="muted">No schedule entries.</p>
              ) : (
                <div className="table-wrap table-wrap--flush">
                  <table className="jobs-table jobs-table--static" aria-label="Schedule entries">
                    <thead>
                      <tr>
                        <th>Name</th>
                        <th>Cron</th>
                        <th>Enabled</th>
                        <th>Last run</th>
                      </tr>
                    </thead>
                    <tbody>
                      {schedule.data.entries.map((entry) => (
                        <tr key={entry.name}>
                          <td>{entry.name}</td>
                          <td className="mono">{entry.cron}</td>
                          <td>
                            <span className={`state state--${entry.enabled ? "on" : "off"}`}>
                              <span className="state__dot" />
                              {entry.enabled ? "enabled" : "disabled"}
                            </span>
                          </td>
                          <td
                            className="mono muted"
                            title={entry.last_run === null ? undefined : absoluteTime(entry.last_run)}
                          >
                            {entry.last_run === null ? "–" : relativeTime(entry.last_run)}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Panel>

            <Panel
              title="Spend"
              meta={<span className="mono">GET /spend</span>}
              className="panel--wide"
            >
              {spend.data === null ? (
                spend.error !== null ? (
                  <ErrorPanel message={spend.error} onRetry={spend.reload} />
                ) : (
                  <PanelSkeleton />
                )
              ) : (
                <div className="stack-sm">
                  <div className="kv-row">
                    <span className="muted small-note">
                      Today {formatUsd(spend.data.today_usd)} / cap{" "}
                      {formatCap(spend.data.budget.daily_usd)}
                    </span>
                    <span className="muted small-note">
                      Month {formatUsd(spend.data.month_usd)} / cap{" "}
                      {formatCap(spend.data.budget.monthly_usd)}
                    </span>
                    <span className="muted small-note">
                      Job cap {formatCap(spend.data.budget.job_usd)}
                    </span>
                  </div>
                  {roleSpendToday.length > 0 && (
                    <div className="chip-row">
                      {roleSpendToday.map(([role, cost]) => (
                        <span key={role} className="chip chip--neutral mono">
                          {role} {formatUsd(cost)}
                        </span>
                      ))}
                    </div>
                  )}
                  {spend.data.recent.length === 0 ? (
                    <p className="muted">No spend records yet.</p>
                  ) : (
                    <div className="table-wrap table-wrap--flush">
                      <table className="jobs-table jobs-table--static" aria-label="Recent spend">
                        <thead>
                          <tr>
                            <th>Time</th>
                            <th>Scope</th>
                            <th>Role</th>
                            <th>Model</th>
                            <th>Tokens</th>
                            <th>Cost</th>
                          </tr>
                        </thead>
                        <tbody>
                          {spend.data.recent.map((record, index) => (
                            <tr key={`${record.ts}-${record.scope}-${index}`}>
                              <td className="mono muted" title={absoluteTime(record.ts)}>
                                {relativeTime(record.ts)}
                              </td>
                              <td className="mono">{record.scope}</td>
                              <td>{record.role}</td>
                              <td className="mono" title={record.provider}>
                                {record.model}
                              </td>
                              <td className="mono muted">
                                {record.input_tokens} / {record.output_tokens}
                              </td>
                              <td className="mono">{formatUsd(record.cost_usd)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </div>
              )}
            </Panel>

            <Panel
              title="Metrics"
              meta={<span className="mono">GET /metrics · Prometheus text</span>}
              className="panel--wide"
            >
              {metrics.data === null ? (
                metrics.error !== null ? (
                  <ErrorPanel message={metrics.error} onRetry={metrics.reload} />
                ) : (
                  <PanelSkeleton />
                )
              ) : (
                <div className="stack-sm">
                  <p className="muted small-note">
                    Prometheus text · first {metricSamples.shown.length} of {metricSamples.total}{" "}
                    non-comment samples
                  </p>
                  <pre className="code-viewer">{metricSamples.shown.join("\n")}</pre>
                </div>
              )}
            </Panel>
          </div>
        )}
      </div>
    </>
  );
}
