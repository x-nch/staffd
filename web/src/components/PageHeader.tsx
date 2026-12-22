import type { ReactNode } from "react";
import { API_HOST } from "../api";
import { TokenChip } from "./TokenChip";

interface PageHeaderProps {
  title: ReactNode;
  /** Mono subtitle; defaults to the API host. */
  subtitle?: ReactNode;
  actions?: ReactNode;
}

/** Sticky per-route header: title, mono subtitle, token chip, page actions. */
export function PageHeader({ title, subtitle = API_HOST, actions }: PageHeaderProps) {
  return (
    <header className="page-header">
      <div className="page-header__titles">
        <h1 className="page-header__title">{title}</h1>
        <span className="page-header__subtitle">{subtitle}</span>
      </div>
      <div className="page-header__actions">
        <TokenChip />
        {actions}
      </div>
    </header>
  );
}
