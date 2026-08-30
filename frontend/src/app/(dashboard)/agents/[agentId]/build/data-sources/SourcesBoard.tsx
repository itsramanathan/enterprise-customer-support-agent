"use client";

import { ReactNode, useMemo, useState, useTransition } from "react";
import { usePathname, useRouter } from "next/navigation";
import { EmptyState } from "@/components/states/EmptyState";
import { buildCreateQaSourcePayload, buildCreateTextSourcePayload } from "@/lib/knowledge-form";
import { filterSources, ScanStatusFilterValue } from "@/lib/knowledge-file-filters";
import { needsTraining } from "@/lib/knowledge-source-display";
import {
  hasActiveSourceListFilters,
  sourceListFiltersToSearchParams,
} from "@/lib/knowledge-source-filters";
import { BulkResultRow, KnowledgeSource, SourceListFilters } from "@/lib/types";
import { createSourceAction } from "./actions";
import { BulkActionBar } from "./BulkActionBar";
import { FileActionsSlotContext } from "./FileSourceRow";
import { RetrievalPreviewPanel } from "./RetrievalPreviewPanel";
import { SourceCard } from "./SourceCard";
import { SourceFilters } from "./SourceFilters";
import { SourceForm, SourceFormSubmitValue } from "./SourceForm";

interface SourcesBoardProps {
  agentId: string;
  workspaceId: string;
  initialSources: KnowledgeSource[];
  // TASK-0016 §16.3: the server-applied q/source_type/status filter, parsed from the URL by
  // page.tsx and re-passed on every navigation — this board never fetches unfiltered and
  // narrows client-side for these three fields (brief §2: "the server does the filtering").
  initialFilters: SourceListFilters;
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

/**
 * True for a source that has SOME version history but no active one, and is not disabled — the
 * "must be trained again" case (§16.4, EXP-0010's serving-pointer class). The wire carries no
 * dedicated "was just re-enabled" flag, so this is deliberately the SAME predicate SourceCard
 * itself already renders staged-state text for (`needsTraining`, imported rather than
 * re-derived — SourceCard.tsx is reuse-only for this subtask, so its own "version staged, train
 * to activate" line and this board's durable notice below both read off the identical
 * source-of-truth fields and can never disagree). A source with NO version at all
 * (`needsTraining` false) is a brand-new, never-trained source — SourceCard's own "No active
 * version yet" text already covers that case honestly; it does not get the "again" wording here.
 */
function needsRetrainAfterReenable(source: KnowledgeSource): boolean {
  return source.disabled_at === null && needsTraining(source);
}

/**
 * Top-level client orchestrator for Build > Data sources. Holds no local copy of the sources
 * list — `initialSources` is re-passed by the server component on every
 * `revalidatePath(...)`-triggered refresh or filter navigation, so this always renders the
 * backend's fresh, derived state rather than an optimistic guess that could drift from it (§6:
 * status is derived, never stored).
 *
 * Two filter layers, kept deliberately distinct: `initialFilters` (q/source_type/status, §16.3)
 * lives in the URL and is applied by the SERVER; `scanStatus` (TASK-0013, file-only) has no
 * server equivalent and stays client-side view state, applied here via the existing
 * `filterSources` helper over the already-server-filtered page.
 */
export function SourcesBoard({
  agentId,
  initialSources,
  initialFilters,
  canMutate,
  uploadSlot,
  storageSlot,
  fileActionsSlot,
}: SourcesBoardProps) {
  const router = useRouter();
  const pathname = usePathname();
  const [isAdding, setIsAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [isPending, startTransition] = useTransition();
  const [scanStatus, setScanStatus] = useState<ScanStatusFilterValue>("all");
  const [selectedIds, setSelectedIds] = useState<Set<string>>(new Set());

  // Type is already narrowed server-side by `initialFilters.source_type`; passing it through
  // `filterSources` again is a harmless, defensive no-op reinforcement — the only REAL narrowing
  // this call performs is `scanStatus`, which the server has no concept of.
  const viewFilteredSources = useMemo(
    () =>
      filterSources(initialSources, {
        type: initialFilters.source_type ?? "all",
        status: "all",
        scanStatus,
      }),
    [initialSources, initialFilters.source_type, scanStatus],
  );

  function navigateWithFilters(next: SourceListFilters) {
    // Changing the filter clears the selection (brief §3) — a selection made under one filter
    // must never be silently applied under another.
    setSelectedIds(new Set());
    const query = sourceListFiltersToSearchParams(next).toString();
    router.push(query ? `${pathname}?${query}` : pathname);
  }

  function handleScanStatusChange(value: ScanStatusFilterValue) {
    setSelectedIds(new Set());
    setScanStatus(value);
  }

  function toggleSelected(id: string) {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) {
        next.delete(id);
      } else {
        next.add(id);
      }
      return next;
    });
  }

  function toggleSelectAllOnPage() {
    setSelectedIds((prev) => {
      const allSelected = viewFilteredSources.length > 0 && viewFilteredSources.every((s) => prev.has(s.id));
      // Explicit ids on the CURRENT PAGE only (brief §3) — never "every source matching the
      // filter" across pages that are not rendered here.
      return allSelected ? new Set() : new Set(viewFilteredSources.map((s) => s.id));
    });
  }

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

  function handleBulkActionComplete(results: BulkResultRow[]) {
    // The list itself refreshes via the server action's revalidatePath (bulk-actions.ts); a
    // completed bulk action is no longer "in progress", so the selection clears regardless of
    // per-row outcome (skipped/not_found rows stay visible in BulkActionBar's own summary).
    void results;
    setSelectedIds(new Set());
  }

  const filtersActive = hasActiveSourceListFilters(initialFilters);
  const allOnPageSelected =
    viewFilteredSources.length > 0 && viewFilteredSources.every((source) => selectedIds.has(source.id));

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

      {initialSources.length > 0 || filtersActive ? (
        <SourceFilters
          filters={initialFilters}
          onFiltersChange={navigateWithFilters}
          scanStatus={scanStatus}
          onScanStatusChange={handleScanStatusChange}
        />
      ) : null}

      {initialSources.length === 0 && !filtersActive ? (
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
      ) : initialSources.length === 0 && filtersActive ? (
        // A person with 200 sources who searched for one is never told they have none (brief
        // §2 / reviewer adversarial case 11) — distinct copy AND a way out of the filter.
        <div data-testid="sources-filtered-empty-state">
          <EmptyState
            title="No sources match this search"
            description="Try a different search term, type, or availability filter."
            action={{ label: "Clear filters", href: pathname }}
          />
        </div>
      ) : viewFilteredSources.length === 0 ? (
        <div data-testid="sources-filtered-empty-state">
          <EmptyState title="No sources match these filters" description="Try a different scan filter." />
        </div>
      ) : (
        <>
          {canMutate ? (
            <label className="sources-board__select-all">
              <input
                type="checkbox"
                checked={allOnPageSelected}
                onChange={toggleSelectAllOnPage}
                data-testid="sources-select-all"
                // Accessible name says "on this page" (§16.6, risk.yaml M8 trio) — "select all
                // matching filter" is deferred and never implied by this control.
                aria-label={`Select all ${viewFilteredSources.length} on this page`}
              />
              {`Select all ${viewFilteredSources.length} on this page`}
            </label>
          ) : null}

          <ul className="sources-board__list" data-testid="sources-list">
            {viewFilteredSources.map((source) => (
              // Note for .7 (reuse-only boundary, SourceCard.tsx is not ours to edit): SourceCard
              // renders its own root <li data-testid="source-row">, so this wrapper <li> nests a
              // second <li> inside it. Functionally inert (no test/selector depends on strict
              // list-item nesting) but not markup-clean; flagged here rather than silently
              // accepted, since the per-row checkbox and the durable retrain notice have nowhere
              // else to attach without editing a file this subtask does not own.
              <li key={source.id} className="sources-board__row" data-testid="sources-board-row">
                {canMutate ? (
                  <input
                    type="checkbox"
                    className="sources-board__row-select"
                    checked={selectedIds.has(source.id)}
                    onChange={() => toggleSelected(source.id)}
                    data-testid="source-select-checkbox"
                    aria-label={`Select ${source.title}`}
                  />
                ) : null}
                <div className="sources-board__row-body">
                  <SourceCard
                    agentId={agentId}
                    source={source}
                    canMutate={canMutate}
                    fileActionsSlot={fileActionsSlot}
                  />
                  {needsRetrainAfterReenable(source) ? (
                    // Durable — derived from `source` on every render, never local/transient
                    // component state, so it survives a reload exactly as the row's own data
                    // does (brief §5: "not a toast that disappears").
                    <p
                      className="sources-board__retrain-notice"
                      role="status"
                      data-testid="source-retrain-notice"
                    >
                      {`"${source.title}" was re-enabled and has no active version. It will not serve results until it is trained again.`}
                    </p>
                  ) : null}
                </div>
              </li>
            ))}
          </ul>
        </>
      )}

      {canMutate ? (
        <BulkActionBar
          agentId={agentId}
          selectedIds={Array.from(selectedIds)}
          onActionComplete={handleBulkActionComplete}
          onClearSelection={() => setSelectedIds(new Set())}
        />
      ) : null}

      <RetrievalPreviewPanel agentId={agentId} />
    </div>
  );
}
