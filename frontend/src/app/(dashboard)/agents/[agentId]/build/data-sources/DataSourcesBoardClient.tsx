"use client";

import { ReactNode } from "react";
import { KnowledgeSource, SourceListFilters } from "@/lib/types";
import { VersionDownloadLink } from "./UploadControl";
import { SourcesBoard } from "./SourcesBoard";

interface DataSourcesBoardClientProps {
  agentId: string;
  workspaceId: string;
  mutable: boolean;
  initialSources: KnowledgeSource[];
  // TASK-0016 §16.3: parsed from the URL by page.tsx (a plain, serializable object — safe to
  // pass across the server/client boundary, unlike a function; see this component's own reason
  // for existing, below).
  initialFilters: SourceListFilters;
  // Already-rendered by the server component (page.tsx) — passing a rendered ReactNode across
  // the server/client boundary is fine; only passing a *function* is not (see this component's
  // own reason for existing, below).
  uploadSlot: ReactNode;
  storageSlot: ReactNode;
}

/**
 * Bug fix (found by 0013.5's headed run): page.tsx is a server component and previously built
 * `fileActionsSlot={(ctx) => <VersionDownloadLink .../>}` — a *function* — directly in its JSX,
 * then passed it into `<SourcesBoard>` ("use client"). Next 16 refuses to serialize a function
 * across the server/client boundary ("Functions cannot be passed directly to Client
 * Components", digest 2749476798), so `/agents/{id}/build/data-sources` 500'd. `uploadSlot`/
 * `storageSlot` never hit this because they are already-rendered ReactNodes (data), not
 * functions.
 *
 * This component is the fix: a small "use client" wrapper that receives only serializable
 * props from the server (ids, a boolean, the sources array, and the two already-rendered slot
 * nodes) and builds the `fileActionsSlot` closure itself, entirely on the client side — a
 * client component may freely construct and pass a function to another client component; the
 * boundary only forbids a function crossing from server to client.
 */
export function DataSourcesBoardClient({
  agentId,
  workspaceId,
  mutable,
  initialSources,
  initialFilters,
  uploadSlot,
  storageSlot,
}: DataSourcesBoardClientProps) {
  return (
    <SourcesBoard
      agentId={agentId}
      workspaceId={workspaceId}
      initialSources={initialSources}
      initialFilters={initialFilters}
      canMutate={mutable}
      uploadSlot={uploadSlot}
      storageSlot={storageSlot}
      fileActionsSlot={(ctx) => (
        <VersionDownloadLink ctx={ctx} workspaceId={workspaceId} agentId={agentId} canMutate={mutable} />
      )}
    />
  );
}
