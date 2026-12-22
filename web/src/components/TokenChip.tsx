import { KeyRound } from "lucide-react";
import { useAuth } from "../auth/AuthContext";
import { maskToken } from "../lib/format";

/** Header chip showing the token state; click to open the connect modal. */
export function TokenChip() {
  const { token, openModal } = useAuth();
  const connected = token !== null;
  return (
    <button
      type="button"
      className={`token-chip${connected ? "" : " token-chip--off"}`}
      onClick={openModal}
      aria-haspopup="dialog"
      aria-label={
        connected
          ? `API token set (${maskToken(token)}) - manage connection`
          : "No API token - connect to staffd"
      }
      title={connected ? "API token set - click to manage" : "No API token - click to connect"}
    >
      <span className="token-chip__dot" aria-hidden="true" />
      <KeyRound size={12} aria-hidden="true" />
      {connected ? maskToken(token) : "no token"}
    </button>
  );
}
