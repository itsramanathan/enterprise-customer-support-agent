import { ApiError, ApiUnreachableError } from "@/lib/types";

interface ErrorStateProps {
  error: unknown;
  onRetry?: () => void;
}

/**
 * Renders a safe, actionable message for any failure. When the failure came from the
 * Application API error envelope (§5), the request_id is surfaced so a user can report it.
 */
export function ErrorState({ error, onRetry }: ErrorStateProps) {
  const { message, requestId } = describe(error);

  return (
    <div className="state-panel state-panel--error" role="alert">
      <p className="state-panel__title">Something went wrong</p>
      <p className="state-panel__description">{message}</p>
      {requestId ? (
        <p className="state-panel__meta">
          Reference ID: <code>{requestId}</code>
        </p>
      ) : null}
      {onRetry ? (
        <button type="button" className="state-panel__action" onClick={onRetry}>
          Try again
        </button>
      ) : null}
    </div>
  );
}

function describe(error: unknown): { message: string; requestId?: string } {
  if (error instanceof ApiError) {
    return { message: error.message, requestId: error.requestId };
  }
  if (error instanceof ApiUnreachableError) {
    return { message: error.message };
  }
  if (error instanceof Error) {
    return { message: error.message };
  }
  return { message: "An unexpected error occurred." };
}
