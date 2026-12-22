import { useEffect, useRef, useState, type FormEvent } from "react";
import { API_HOST, api, describeError, isApiError } from "../api";
import { useAuth } from "./AuthContext";
import { Button } from "../components/Button";

type Busy = "connect" | "test" | null;

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * "Connect to staffd" modal - shown when no token is stored and reopened on
 * any 401. Connect validates the token against GET /agents before saving it.
 * Traps Tab focus, closes on Escape and restores focus to the opener.
 */
export function TokenModal() {
  const { modalOpen, authError, connected, closeModal, saveToken, disconnect } = useAuth();
  const [value, setValue] = useState("");
  const [remember, setRemember] = useState(true);
  const [busy, setBusy] = useState<Busy>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const dialogRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (modalOpen) {
      setValue("");
      setRemember(true);
      setBusy(null);
      setError(null);
      setNotice(null);
    }
  }, [modalOpen]);

  useEffect(() => {
    if (!modalOpen) return;
    const opener = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    dialogRef.current?.querySelector<HTMLInputElement>("input")?.focus();

    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.key === "Escape") {
        event.preventDefault();
        closeModal();
        return;
      }
      if (event.key !== "Tab") return;
      const root = dialogRef.current;
      if (root === null) return;
      const focusables = [...root.querySelectorAll<HTMLElement>(FOCUSABLE)].filter(
        (el) => el.getClientRects().length > 0,
      );
      if (focusables.length === 0) return;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (first === undefined || last === undefined) return;
      const active = document.activeElement;
      if (event.shiftKey && (active === first || !root.contains(active))) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && (active === last || !root.contains(active))) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", onKeyDown);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      opener?.focus();
    };
  }, [modalOpen, closeModal]);

  if (!modalOpen) return null;

  const validate = async (mode: "connect" | "test"): Promise<void> => {
    const candidate = value.trim();
    if (candidate === "") {
      setError("Enter the API token first.");
      return;
    }
    setBusy(mode);
    setError(null);
    setNotice(null);
    try {
      const agents = await api.probeToken(candidate);
      if (mode === "connect") {
        saveToken(candidate, remember);
      } else {
        setNotice(
          `Token OK - ${agents.staff.length} staff agents, ${agents.opencode.length} opencode agents.`,
        );
      }
    } catch (err) {
      if (isApiError(err) && err.status === 401) {
        setError("staffd rejected this token (401). Check it and try again.");
      } else {
        setError(describeError(err));
      }
    } finally {
      setBusy(null);
    }
  };

  const onSubmit = (event: FormEvent): void => {
    event.preventDefault();
    void validate("connect");
  };

  const shownError = error ?? authError;

  return (
    <div className="modal-overlay" role="presentation">
      <div
        ref={dialogRef}
        className="modal"
        role="dialog"
        aria-modal="true"
        aria-labelledby="token-modal-title"
        aria-describedby="token-modal-hint"
      >
        <form onSubmit={onSubmit}>
          <header className="modal__header">
            <h2 id="token-modal-title" className="modal__title">
              Connect to staffd
            </h2>
            <p className="modal__subtitle">{API_HOST}</p>
          </header>

          <div className="modal__body">
            {shownError !== null && (
              <p id="token-modal-error" className="form-error" role="alert">
                {shownError}
              </p>
            )}
            {notice !== null && (
              <p className="form-notice" role="status">
                {notice}
              </p>
            )}

            <label className="field">
              <span className="field__label">API token</span>
              <input
                className="input input--mono"
                type="password"
                autoComplete="current-password"
                placeholder="STAFFD_API_TOKEN"
                value={value}
                onChange={(event) => setValue(event.target.value)}
                aria-invalid={shownError !== null}
                aria-describedby={
                  shownError !== null ? "token-modal-error token-modal-hint" : "token-modal-hint"
                }
              />
            </label>

            <label className="checkbox">
              <input
                type="checkbox"
                checked={remember}
                onChange={(event) => setRemember(event.target.checked)}
              />
              Remember in this browser
            </label>

            <p className="modal__hint" id="token-modal-hint">
              Sent as <span className="mono">Authorization: Bearer …</span> on every request.
              Stored in localStorage only when remembered.
            </p>
          </div>

          <footer className="modal__footer">
            {connected && (
              <Button variant="ghost" onClick={disconnect}>
                Disconnect
              </Button>
            )}
            <span className="modal__footer-spacer" />
            <Button variant="ghost" onClick={closeModal}>
              Cancel
            </Button>
            <Button
              variant="secondary"
              onClick={() => void validate("test")}
              disabled={busy !== null}
            >
              {busy === "test" ? "Testing…" : "Test"}
            </Button>
            <Button variant="primary" type="submit" disabled={busy !== null}>
              {busy === "connect" ? "Connecting…" : "Connect"}
            </Button>
          </footer>
        </form>
      </div>
    </div>
  );
}
