"use client";

import { useEffect, useRef, useState, useTransition } from "react";
import { BulkAction, BulkResultRow } from "@/lib/types";
import { isTypedBulkDisableCountConfirmed, summarizeBulkResults } from "@/lib/knowledge-bulk";
import { runBulkSourceAction } from "./bulk-actions";

interface BulkActionBarProps {
  agentId: string;
  selectedIds: string[];
  onActionComplete: (results: BulkResultRow[]) => void;
  onClearSelection: () => void;
}

/**
 * The three bulk actions (train / disable / enable), the exact-count typed confirmation for
 * disable, and the per-row result summary (docs/specs/phase2-contracts.md §16.5, §16.6; plan
 * §8.2). Only rendered by `SourcesBoard` once at least one row is selected and the caller is
 * editor+ — the server's 403 remains the real gate (§4e): this component is a courtesy, not the
 * authority, and never renders at all for a viewer.
 *
 * Train and enable fire immediately (both are recoverable, non-destructive per §16.4/§16.5's
 * idempotence — brief §4: "do not add friction where the plan does not ask for it"). Disable
 * requires typing the exact selection count first; a mismatch disables nothing and the dialog
 * stays open.
 */
export function BulkActionBar({ agentId, selectedIds, onActionComplete, onClearSelection }: BulkActionBarProps) {
  const [isPending, startTransition] = useTransition();
  const [error, setError] = useState<string | null>(null);
  const [confirmingDisable, setConfirmingDisable] = useState(false);
  const [typedCount, setTypedCount] = useState("");
  const [lastResults, setLastResults] = useState<BulkResultRow[] | null>(null);
  const countInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (confirmingDisable) {
      countInputRef.current?.focus();
    }
  }, [confirmingDisable]);

  const count = selectedIds.length;

  function runAction(action: BulkAction) {
    setError(null);
    setLastResults(null);
    startTransition(async () => {
      try {
        const results = await runBulkSourceAction(agentId, selectedIds, action);
        setLastResults(results);
        onActionComplete(results);
      } catch (cause) {
        // Transport-failure case (M8 trio 2/3, risk.yaml): nothing here claims success, and no
        // per-id result is fabricated — the call never reached a response, so nothing on this
        // surface was disabled/enabled/queued. `ApiError`/network errors are rendered verbatim
        // (§4e: error text is authored in the backend), never re-worded here.
        setError(cause instanceof Error ? cause.message : "The bulk action failed. Nothing was changed.");
      }
    });
  }

  function openDisableConfirm() {
    setError(null);
    setLastResults(null);
    setTypedCount("");
    setConfirmingDisable(true);
  }

  function closeDisableConfirm() {
    setConfirmingDisable(false);
    setTypedCount("");
  }

  function confirmDisable() {
    if (!isTypedBulkDisableCountConfirmed(typedCount, count)) {
      // Wrong (or missing) count: gate the call itself, not merely a warning — nothing is
      // disabled and the dialog stays open (brief §4, reviewer adversarial case 5).
      return;
    }
    setConfirmingDisable(false);
    runAction("disable");
  }

  const summary = lastResults ? summarizeBulkResults(lastResults) : null;
  const noteworthyRows = summary?.rows.filter((row) => row.status === "skipped" || row.status === "not_found") ?? [];

  // Bug fix (found by .7's headed run): `onActionComplete` (below, via SourcesBoard) clears the
  // parent's selection in the SAME update as this component's own `setLastResults` — both are
  // React state updates queued from the same async callback, so they land in the same
  // re-render. An early `if (count === 0) return null` BEFORE the summary was computed made the
  // "N disabled"/"N enabled" summary structurally unreachable: the instant a bulk action
  // completed, `count` became 0 and the whole bar (summary included) vanished before anyone
  // could read it. The bar now stays mounted whenever there is something to show — a live
  // selection, a summary from the last action, or an error — and only the count/actions portion
  // (which needs an actual selection to mean anything) is gated on `count > 0`.
  if (count === 0 && !summary && !error) {
    return null;
  }

  return (
    <div className="bulk-action-bar" data-testid="bulk-action-bar">
      {count > 0 ? (
        <>
          <p className="bulk-action-bar__count" data-testid="bulk-selected-count">
            {count} selected
          </p>
          <div className="bulk-action-bar__actions">
            <button
              type="button"
              onClick={() => runAction("train")}
              disabled={isPending}
              data-testid="bulk-train-button"
            >
              Train
            </button>
            <button
              type="button"
              onClick={openDisableConfirm}
              disabled={isPending}
              data-testid="bulk-disable-button"
            >
              Disable
            </button>
            <button
              type="button"
              onClick={() => runAction("enable")}
              disabled={isPending}
              data-testid="bulk-enable-button"
            >
              Enable
            </button>
            <button
              type="button"
              onClick={onClearSelection}
              disabled={isPending}
              data-testid="bulk-clear-selection"
            >
              Clear selection
            </button>
          </div>
        </>
      ) : null}

      {error ? (
        <p className="bulk-action-bar__error" role="alert" data-testid="bulk-action-error">
          {error}
        </p>
      ) : null}

      {summary ? (
        <div className="bulk-action-bar__summary" role="status" data-testid="bulk-action-summary">
          <p>
            {summary.counts.queued} queued, {summary.counts.disabled} disabled, {summary.counts.enabled} enabled,{" "}
            {summary.counts.skipped} skipped, {summary.counts.not_found} no longer available.
          </p>
          {noteworthyRows.length > 0 ? (
            <ul className="bulk-action-bar__summary-rows">
              {noteworthyRows.map((row) => (
                <li key={row.id} data-testid="bulk-action-summary-row">
                  {row.message}
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}

      {confirmingDisable ? (
        <div
          className="bulk-disable-confirm__backdrop"
          role="presentation"
          onClick={(event) => {
            if (event.target === event.currentTarget) {
              closeDisableConfirm();
            }
          }}
        >
          <div
            className="bulk-disable-confirm"
            role="alertdialog"
            aria-modal="true"
            aria-labelledby="bulk-disable-confirm-title"
            data-testid="bulk-disable-confirm"
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                event.preventDefault();
                closeDisableConfirm();
              }
            }}
          >
            <p id="bulk-disable-confirm-title" className="bulk-disable-confirm__title">
              Type {count} to disable {count} source{count === 1 ? "" : "s"}
            </p>
            <input
              ref={countInputRef}
              type="text"
              inputMode="numeric"
              className="bulk-disable-confirm__input"
              value={typedCount}
              onChange={(event) => setTypedCount(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter") {
                  event.preventDefault();
                  confirmDisable();
                }
              }}
              // Accessible name states BOTH the action and the count (risk.yaml M8 trio 3/3) —
              // the count IS the safety mechanism, so the name has to carry it, not just the
              // visible label text.
              aria-label={`Type ${count} to disable ${count} source${count === 1 ? "" : "s"}`}
              data-testid="bulk-disable-confirm-input"
            />
            <div className="bulk-disable-confirm__actions">
              <button
                type="button"
                onClick={closeDisableConfirm}
                data-testid="bulk-disable-confirm-cancel"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={confirmDisable}
                disabled={!isTypedBulkDisableCountConfirmed(typedCount, count)}
                data-testid="bulk-disable-confirm-submit"
              >
                Disable
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
