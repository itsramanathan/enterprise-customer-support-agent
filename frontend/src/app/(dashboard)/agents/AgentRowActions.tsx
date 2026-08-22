"use client";

import { useState, useTransition } from "react";
import { archiveAgentAction, duplicateAgentAction, renameAgentAction } from "./actions";

interface AgentRowActionsProps {
  agentId: string;
  agentName: string;
  status: string;
}

/** Rename / duplicate / archive controls for one agent card. Role gating (viewer can't
 * mutate, per §3) is enforced server-side by the backend; a viewer who clicks these still
 * gets a clean error surfaced from the rejected action rather than a broken UI. */
export function AgentRowActions({ agentId, agentName, status }: AgentRowActionsProps) {
  const [isPending, startTransition] = useTransition();
  const [isRenaming, setIsRenaming] = useState(false);
  const [name, setName] = useState(agentName);
  const [error, setError] = useState<string | null>(null);

  function run(action: () => Promise<void>) {
    setError(null);
    startTransition(() => {
      action().catch((cause: unknown) => {
        setError(cause instanceof Error ? cause.message : "That action failed.");
      });
    });
  }

  if (status === "archived") {
    return error ? <p className="agent-card__error">{error}</p> : null;
  }

  return (
    <div className="agent-card__actions" onClick={(event) => event.preventDefault()}>
      {isRenaming ? (
        <form
          className="agent-card__rename-form"
          onSubmit={(event) => {
            event.preventDefault();
            setIsRenaming(false);
            run(() => renameAgentAction(agentId, name));
          }}
        >
          <input
            value={name}
            onChange={(event) => setName(event.target.value)}
            aria-label={`Rename ${agentName}`}
            autoFocus
          />
          <button type="submit" disabled={isPending}>
            Save
          </button>
        </form>
      ) : (
        <button type="button" onClick={() => setIsRenaming(true)} disabled={isPending}>
          Rename
        </button>
      )}
      <button type="button" onClick={() => run(() => duplicateAgentAction(agentId))} disabled={isPending}>
        Duplicate
      </button>
      <button type="button" onClick={() => run(() => archiveAgentAction(agentId))} disabled={isPending}>
        Archive
      </button>
      {error ? <p className="agent-card__error">{error}</p> : null}
    </div>
  );
}
