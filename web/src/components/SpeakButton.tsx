import { Square, Volume2 } from "lucide-react";

interface SpeakButtonProps {
  speaking: boolean;
  onClick: () => void;
  disabled?: boolean;
}

/** Small speaker/stop icon button for an assistant message. */
export function SpeakButton({ speaking, onClick, disabled = false }: SpeakButtonProps) {
  return (
    <button
      type="button"
      className={`speak-btn${speaking ? " speak-btn--active" : ""}`}
      onClick={onClick}
      disabled={disabled}
      aria-label={speaking ? "Stop speaking" : "Speak message"}
      title={speaking ? "Stop speaking" : "Speak message"}
    >
      {speaking ? (
        <Square size={9} fill="currentColor" aria-hidden="true" />
      ) : (
        <Volume2 size={11} aria-hidden="true" />
      )}
    </button>
  );
}
