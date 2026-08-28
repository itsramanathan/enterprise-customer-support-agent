"use client";

import { useState, useTransition } from "react";
import { EmptyState } from "@/components/states/EmptyState";
import { buildCreateQaSourcePayload, buildCreateTextSourcePayload } from "@/lib/knowledge-form";
import { KnowledgeSource } from "@/lib/types";
import { createSourceAction } from "./actions";
import { RetrievalPreviewPanel } from "./RetrievalPreviewPanel";
import { SourceCard } from "./SourceCard";
import { SourceForm, SourceFormSubmitValue } from "./SourceForm";

interface SourcesBoardProps {
  agentId: string;
  workspaceId: string;
  initialSources: KnowledgeSource[];
  canMutate: boolean;
}

/**
 * Top-level client orchestrator for Build > Data sources. Holds no local copy of the sources
 * list — `initialSources` is re-passed by the server component on every
 * `revalidatePath(...)`-triggered refresh (every mutation below calls it), so this always
 * renders the backend's fresh, derived state rather than an optimistic guess that could drift
 * from it (§6: status is derived, never stored).
 */
export function SourcesBoard({ agentId, initialSources, canMutate }: SourcesBoardProps) {
  const [isAdding, setIsAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isPending, startTransition] = useTransition();

  function handleCreate(value: SourceFormSubmitValue) {
    setError(null);
    startTransition(async () => {
      try {
        const input =
          value.sourceType === "text"
            ? buildCreateTextSourcePayload(value.title, value.content)
            : buildCreateQaSourcePayload(value.title, value.qa);
        await createSourceAction(agentId, input);
        setIsAdding(false);
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : "Adding the source failed.");
      }
    });
  }

  return (
    <div className="sources-board">
      <div className="sources-board__header">
        <h1>Data sources</h1>
        {canMutate ? (
          <button
            type="button"
            onClick={() => setIsAdding((value) => !value)}
            data-testid="add-source-toggle"
          >
            {isAdding ? "Cancel" : "Add source"}
          </button>
        ) : null}
      </div>

      {error ? <p className="sources-board__error">{error}</p> : null}

      {isAdding ? (
        <SourceForm
          mode="create"
          submitLabel="Add source"
          busy={isPending}
          onSubmit={handleCreate}
          onCancel={() => setIsAdding(false)}
        />
      ) : null}

      {initialSources.length === 0 ? (
        <div data-testid="sources-empty-state">
          <EmptyState
            title="No knowledge sources yet"
            description={
              canMutate
                ? "Add a text or Q&A source, then train it so the agent's retrieval can cite it."
                : "This agent has no knowledge sources yet."
            }
          />
        </div>
      ) : (
        <ul className="sources-board__list" data-testid="sources-list">
          {initialSources.map((source) => (
            <SourceCard key={source.id} agentId={agentId} source={source} canMutate={canMutate} />
          ))}
        </ul>
      )}

      <RetrievalPreviewPanel agentId={agentId} />
    </div>
  );
}
