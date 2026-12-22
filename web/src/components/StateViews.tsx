import type { ReactNode } from "react";
import { RotateCw } from "lucide-react";
import { Button } from "./Button";

/** Skeleton table rows while the first page of data loads. */
export function SkeletonRows({ rows = 6, columns = 6 }: { rows?: number; columns?: number }) {
  return (
    <>
      {Array.from({ length: rows }, (_, row) => (
        <tr key={row} aria-hidden="true">
          {Array.from({ length: columns }, (_, col) => (
            <td key={col}>
              <span
                className="skeleton"
                style={{ width: `${45 + ((row * 7 + col * 13) % 45)}%` }}
              />
            </td>
          ))}
        </tr>
      ))}
    </>
  );
}

export function EmptyState({
  title,
  hint,
  action,
}: {
  title: string;
  hint?: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className="empty-state">
      <p className="empty-state__title">{title}</p>
      {hint !== undefined && <p className="empty-state__hint">{hint}</p>}
      {action}
    </div>
  );
}

export function ErrorPanel({ message, onRetry }: { message: string; onRetry?: () => void }) {
  return (
    <div className="error-panel" role="alert">
      <span className="error-panel__message">{message}</span>
      {onRetry !== undefined && (
        <Button variant="ghost" onClick={onRetry}>
          <RotateCw size={12} aria-hidden="true" />
          Retry
        </Button>
      )}
    </div>
  );
}

export function Panel({
  title,
  meta,
  children,
  className,
}: {
  title: string;
  meta?: ReactNode;
  children: ReactNode;
  className?: string;
}) {
  const classes = ["panel", className].filter((c): c is string => Boolean(c)).join(" ");
  return (
    <section className={classes}>
      <header className="panel__header">
        <h2 className="panel__title">{title}</h2>
        {meta !== undefined && <span className="panel__meta">{meta}</span>}
      </header>
      <div className="panel__body">{children}</div>
    </section>
  );
}
