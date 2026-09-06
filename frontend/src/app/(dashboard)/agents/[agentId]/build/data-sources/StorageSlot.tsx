import { StorageBar } from "./StorageBar";

// Hand-off slot, created by TASK-0013.2 so SourcesBoard/page.tsx never need to be touched
// again once .2 merges (overview.md §4's "created-then-handed-off file has one writer at a
// time"). Owned by .4 from its merge onward. `canMutate` is unused here — the storage bar is
// read-only for viewer+ (§12.7) — kept in the signature so page.tsx needs no change.
export function StorageSlot(props: { agentId: string; workspaceId: string; canMutate: boolean }) {
  return <StorageBar workspaceId={props.workspaceId} agentId={props.agentId} />;
}
