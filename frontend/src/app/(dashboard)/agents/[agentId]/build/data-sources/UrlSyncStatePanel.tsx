import { describeSyncState } from "@/lib/knowledge-sync-display";
import { CrawlConfig, SyncState } from "@/lib/types";

interface UrlSyncStatePanelProps {
  crawlConfig: Pick<CrawlConfig, "schedule_enabled">;
  syncState: SyncState;
}

/**
 * Renders a url source's `sync_state` block (§16.2/§4c). Pure presentation over
 * `describeSyncState` (`lib/knowledge-sync-display.ts`) — this component holds no display
 * logic of its own, so every string here is already vitest-pinned there.
 *
 * `last_sync_error` is rendered VERBATIM — it is a backend-translated code, never rewritten
 * here (contracts §17.4: error copy is authored in the backend).
 *
 * Not yet mounted anywhere: TASK-0016.4 found no slot for this in `SourceCard.tsx` (the
 * existing TASK-0011/0013 component that mounts the analogous `FileSourceRow` on
 * `source.file`) — reported to the orchestrator. This component is complete and
 * self-contained so wiring it in is a small addition once that's ruled.
 */
export function UrlSyncStatePanel({ crawlConfig, syncState }: UrlSyncStatePanelProps) {
  const description = describeSyncState(syncState, new Date(), crawlConfig);

  return (
    <div className="url-sync-state" data-testid="url-sync-state">
      <p className="url-sync-state__last-synced" data-testid="url-sync-state-last-synced">
        {description.lastSyncedLabel}
      </p>
      <p className="url-sync-state__next-sync" data-testid="url-sync-state-next-sync">
        {description.nextSyncLabel}
      </p>
      <p className="url-sync-state__counts" data-testid="url-sync-state-counts">
        {description.pageCountLabel} · {description.tombstonedLabel}
      </p>
      {description.lastSyncErrorText ? (
        <p className="url-sync-state__error" data-testid="url-sync-state-error">
          {description.lastSyncErrorText}
        </p>
      ) : null}
    </div>
  );
}
