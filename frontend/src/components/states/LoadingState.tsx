interface LoadingStateProps {
  label: string;
}

export function LoadingState({ label }: LoadingStateProps) {
  return (
    <div className="state-panel state-panel--loading" role="status" aria-live="polite">
      <span className="state-panel__spinner" aria-hidden="true" />
      <p className="state-panel__description">{label}</p>
    </div>
  );
}
