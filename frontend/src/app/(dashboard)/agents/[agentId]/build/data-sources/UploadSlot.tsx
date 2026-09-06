// Hand-off slot, created empty by TASK-0013.2 so SourcesBoard/page.tsx never need to be
// touched again once .2 merges (overview.md §4's "created-then-handed-off file has one writer
// at a time"). Owned by .3 from its merge onward. `SourcesBoard` already gates this behind
// `canMutate` (only rendered inside the `canMutate` branch of its header), so the `canMutate`
// prop here is accepted for signature stability but not re-checked — see props note below.
import { UploadControl } from "./UploadControl";

export function UploadSlot(props: { agentId: string; workspaceId: string; canMutate: boolean }) {
  // `canMutate` is not read here: SourcesBoard.tsx only renders this slot inside its own
  // `canMutate` branch (INV-AUTHZ-0001: that client-side gate is cosmetic anyway — the
  // backend's editor+ check on the upload relay is the real one). `workspaceId` IS needed —
  // UploadControl posts to the same-origin upload relay (app/api/knowledge/upload/route.ts),
  // which is workspace-scoped by query param.
  void props.canMutate;
  return <UploadControl workspaceId={props.workspaceId} agentId={props.agentId} />;
}
