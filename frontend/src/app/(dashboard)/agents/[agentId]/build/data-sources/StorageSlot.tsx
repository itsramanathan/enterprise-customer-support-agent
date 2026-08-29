// Empty hand-off slot, created by TASK-0013.2 so SourcesBoard/page.tsx never need to be
// touched again once .2 merges (overview.md §4's "created-then-handed-off file has one writer
// at a time"). TASK-0013.4 replaces this body with <StorageBar>. Owned by .4 from its merge
// onward.
export function StorageSlot(props: { agentId: string; workspaceId: string; canMutate: boolean }) {
  void props;
  return null;
}
