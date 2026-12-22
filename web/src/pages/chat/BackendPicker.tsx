import type { AgentsResponse } from "../../api";

export type BackendKind = "staff" | "model" | "opencode";
export type BackendGroup = "Staff" | "Local models" | "opencode";

export interface BackendOption {
  /** Unique select value, e.g. "staff:supervisor" or "opencode:chief-of-staff". */
  key: string;
  kind: BackendKind;
  name: string;
  group: BackendGroup;
}

const GROUPS: readonly BackendGroup[] = ["Staff", "Local models", "opencode"];

export function backendOptions(agents: AgentsResponse): BackendOption[] {
  return [
    ...agents.staff.map((name) => ({
      key: `staff:${name}`,
      kind: "staff" as const,
      name,
      group: "Staff" as const,
    })),
    ...agents.chat_models.map((name) => ({
      key: `model:${name}`,
      kind: "model" as const,
      name,
      group: "Local models" as const,
    })),
    ...agents.opencode.map((name) => ({
      key: `opencode:${name}`,
      kind: "opencode" as const,
      name,
      group: "opencode" as const,
    })),
  ];
}

interface BackendPickerProps {
  options: BackendOption[];
  value: string;
  onChange: (key: string) => void;
  disabled?: boolean;
}

/** Grouped backend select: staff roles, local models, opencode agents. */
export function BackendPicker({ options, value, onChange, disabled }: BackendPickerProps) {
  return (
    <label className="field field--inline">
      <span className="field__label">Backend</span>
      <select
        className="input select backend-select"
        aria-label="Chat backend"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        disabled={disabled}
      >
        {GROUPS.map((group) => {
          const items = options.filter((option) => option.group === group);
          if (items.length === 0) return null;
          return (
            <optgroup key={group} label={group}>
              {items.map((option) => (
                <option key={option.key} value={option.key}>
                  {option.name}
                </option>
              ))}
            </optgroup>
          );
        })}
      </select>
    </label>
  );
}
