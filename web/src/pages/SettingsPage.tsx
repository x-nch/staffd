import { useState } from "react";
import { API_BASE, api, describeError, isApiError, type ReloadResponse } from "../api";
import { useAuth } from "../auth/AuthContext";
import { Button } from "../components/Button";
import { CodeViewer } from "../components/CodeViewer";
import { PageHeader } from "../components/PageHeader";
import { Panel } from "../components/StateViews";
import { useResource } from "../lib/hooks";
import { maskToken } from "../lib/format";

/** Token management and admin actions. */
export function SettingsPage() {
  const { token, connected, openModal, disconnect } = useAuth();
  const health = useResource((signal) => api.health(signal), []);

  const [confirmArmed, setConfirmArmed] = useState(false);
  const [reloadBusy, setReloadBusy] = useState(false);
  const [reloadResult, setReloadResult] = useState<ReloadResponse | null>(null);
  const [reloadError, setReloadError] = useState<string | null>(null);

  const runReload = async (): Promise<void> => {
    setConfirmArmed(false);
    setReloadBusy(true);
    setReloadResult(null);
    setReloadError(null);
    try {
      setReloadResult(await api.adminReload());
    } catch (err) {
      setReloadError(isApiError(err) ? err.detail : describeError(err));
    } finally {
      setReloadBusy(false);
    }
  };

  return (
    <>
      <PageHeader title="Settings" />
      <div className="page grid-2">
        <Panel title="Connection">
          <div className="settings-rows">
            <div className="settings-row">
              <span className="settings-row__label">API base</span>
              <span className="settings-row__value">{API_BASE}</span>
            </div>
            <div className="settings-row">
              <span className="settings-row__label">Token</span>
              <span className="settings-row__value">
                {token !== null ? maskToken(token) : "not connected"}
              </span>
            </div>
            <div className="settings-row settings-row--actions">
              <Button onClick={openModal}>Replace token</Button>
              <Button variant="danger" onClick={disconnect} disabled={!connected}>
                Clear token
              </Button>
            </div>
          </div>
        </Panel>

        <Panel title="About">
          <div className="settings-rows">
            <div className="settings-row">
              <span className="settings-row__label">API base</span>
              <span className="settings-row__value">{API_BASE}</span>
            </div>
            <div className="settings-row">
              <span className="settings-row__label">Health</span>
              <span className="settings-row__value">
                {health.data === null ? (
                  <span className="muted">{health.error ?? "checking…"}</span>
                ) : (
                  <span className={`state state--${health.data.status === "ok" ? "on" : "off"}`}>
                    <span className="state__dot" />
                    {health.data.status} · {health.data.staff.length} staff agents
                  </span>
                )}
              </span>
            </div>
            <div className="settings-row">
              <span className="settings-row__label">Shortcuts</span>
              <span className="settings-row__value muted">
                Enter send · Shift+Enter newline · Esc close modal
              </span>
            </div>
          </div>
        </Panel>

        <Panel
          title="Admin"
          meta={<span className="mono">POST /admin/reload</span>}
          className="panel--wide"
        >
          <div className="stack-sm">
            {!confirmArmed ? (
              <Button
                onClick={() => setConfirmArmed(true)}
                disabled={!connected || reloadBusy}
                title={connected ? undefined : "Connect first"}
              >
                Reload toolsets
              </Button>
            ) : (
              <div className="confirm-row">
                <span className="muted">Re-read toolsets.yaml for new runs?</span>
                <Button variant="primary" onClick={() => void runReload()} disabled={reloadBusy}>
                  {reloadBusy ? "Reloading…" : "Confirm"}
                </Button>
                <Button variant="ghost" onClick={() => setConfirmArmed(false)} disabled={reloadBusy}>
                  Cancel
                </Button>
              </div>
            )}
            {reloadBusy && <span className="skeleton" style={{ width: "30%" }} aria-hidden="true" />}
            {reloadError !== null && <p className="form-error">{reloadError}</p>}
            {reloadResult !== null && (
              <CodeViewer code={JSON.stringify(reloadResult, null, 2)} label="reload response" />
            )}
          </div>
        </Panel>
      </div>
    </>
  );
}
