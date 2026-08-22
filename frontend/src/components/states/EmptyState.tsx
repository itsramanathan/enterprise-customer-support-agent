interface EmptyStateProps {
  title: string;
  description: string;
  action?: { label: string; href: string };
}

/** Tells the user honestly that a real, reachable area has no data yet, and how to get some. */
export function EmptyState({ title, description, action }: EmptyStateProps) {
  return (
    <div className="state-panel state-panel--empty">
      <p className="state-panel__title">{title}</p>
      <p className="state-panel__description">{description}</p>
      {action ? (
        <a className="state-panel__action" href={action.href}>
          {action.label}
        </a>
      ) : null}
    </div>
  );
}
