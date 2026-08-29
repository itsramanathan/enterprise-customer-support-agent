// Hand-off slot, created empty by TASK-0013.2 so SourcesBoard/page.tsx never need to be
// touched again once .2 merges (overview.md §4's "created-then-handed-off file has one writer
// at a time"). Owned by .3 from its merge onward. `SourcesBoard` already gates this behind
// `canMutate` (only rendered inside the `canMutate` branch of its header), so the `canMutate`
// prop here is accepted for signature stability but not re-checked — see props note below.
import { UploadControl } from "./UploadControl";

export function UploadSlot(props: { agentId: string; workspaceId: string; canMutate: boolean }) {
  // `workspaceId`/`canMutate` are not read here: the upload actions resolve the current
  // workspace server-side (getCurrentWorkspace() in actions.ts), and SourcesBoard.tsx only
  // renders this slot inside its own `canMutate` branch (INV-AUTHZ-0001: that client-side gate
  // is cosmetic anyway — the backend's editor+ check on the upload routes is the real one).
  void props.workspaceId;
  void props.canMutate;
  return <UploadControl agentId={props.agentId} />;
}
