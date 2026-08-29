// Empty hand-off slot, created by TASK-0013.2 so SourcesBoard/page.tsx never need to be
// touched again once .2 merges (overview.md §4's "created-then-handed-off file has one writer
// at a time"). TASK-0013.3 replaces this body with <UploadControl>. Owned by .3 from its merge
// onward.
export function UploadSlot(props: { agentId: string; workspaceId: string; canMutate: boolean }) {
  void props;
  return null;
}
