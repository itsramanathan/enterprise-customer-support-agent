"use client";

import { ReactNode, useMemo, useState, useTransition } from "react";
import { EmptyState } from "@/components/states/EmptyState";
import { buildCreateQaSourcePayload, buildCreateTextSourcePayload } from "@/lib/knowledge-form";
import { filterSources, SourceFilterValue } from "@/lib/knowledge-file-filters";
import { KnowledgeSource } from "@/lib/types";
import { createSourceAction } from "./actions";
import { FileActionsSlotContext } from "./FileSourceRow";
import { RetrievalPreviewPanel } from "./RetrievalPreviewPanel";
import { SourceCard } from "./SourceCard";
import { SourceFilters } from "./SourceFilters";
import { SourceForm, SourceFormSubmitValue } from "./SourceForm";

interface SourcesBoardProps {
  agentId: string;
  workspaceId: string;
  initialSources: KnowledgeSource[];
  canMutate: boolean;
  // TASK-0013.3/.4 mount points: created empty by .2, filled in by .3 (UploadControl) and .4
  // (StorageBar) once each merges. Typed as plain React.ReactNode so this board never imports
  // .3/.4's components directly (that ownership boundary lives in page.tsx, which composes
  // UploadSlot/StorageSlot and passes the result down here).
  uploadSlot?: ReactNode;
  storageSlot?: ReactNode;
  // TASK-0013.3 mount point, same pattern as uploadSlot/storageSlot but a render-prop rather
  // than a plain node — .3 needs the per-version {sourceId, versionId, version, file} to build
  // its download link, which only exists once SourceCard has resolved a given source's
  // latest/active version rows (see FileSourceRow.tsx). Threaded straight through to
  // SourceCard -> FileSourceRow; this board never calls it itself. Default (undefined) renders
  // nothing.
  fileActionsSlot?: (ctx: FileActionsSlotContext) => ReactNode;
}

const DEFAULT_FILTERS: SourceFilterValue = { type: "all", status: "all", scanStatus: "all" };

/**
 * Top-level client orchestrator for Build > Data sources. Holds no local copy of the sources
 * list — `initialSources` is re-passed by the server component on every
 * `revalidatePath(...)`-triggered refresh (every mutation below calls it), so this always
 * renders the backend's fresh, derived state rather than an optimistic guess that could drift
 * from it (§6: status is derived, never stored). Filters (TASK-0013) are pure view state layered
 * on top via `filterSources` — never a second copy of the list, and never persisted.
 */
export function SourcesBoard({
  agentId,
  initialSources,
  canMutate,
  uploadSlot,
  storageSlot,
  fileActionsSlot,
}: SourcesBoardProps) {
  const [isAdding, setIsAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isPending, startTransition] = useTransition();
  const [filters, setFilters] = useState<SourceFilterValue>(DEFAULT_FILTERS);

  const filteredSources = useMemo(() => filterSources(initialSources, filters), [initialSources, filters]);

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
          <div className="sources-board__header-actions">
            <button
              type="button"
              onClick={() => setIsAdding((value) => !value)}
              data-testid="add-source-toggle"
            >
              {isAdding ? "Cancel" : "Add source"}
            </button>
            {uploadSlot}
          </div>
        ) : null}
      </div>

      {storageSlot ? <div className="sources-board__storage">{storageSlot}</div> : null}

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

      {initialSources.length > 0 ? (
        <SourceFilters value={filters} onChange={setFilters} />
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
      ) : filteredSources.length === 0 ? (
        <div data-testid="sources-filtered-empty-state">
          <EmptyState
            title="No sources match these filters"
            description="Try a different type, status, or scan filter."
          />
        </div>
      ) : (
        <ul className="sources-board__list" data-testid="sources-list">
          {filteredSources.map((source) => (
            <SourceCard
              key={source.id}
              agentId={agentId}
              source={source}
              canMutate={canMutate}
              fileActionsSlot={fileActionsSlot}
            />
          ))}
        </ul>
      )}

      <RetrievalPreviewPanel agentId={agentId} />
    </div>
  );
}
