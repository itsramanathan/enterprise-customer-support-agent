import { test } from "../fixtures";
import { OTHER_AGENT_ID } from "./helpers";
import {
  dataSourcesAndSettingsStorageNoOverflow,
  downloadReturnsIdenticalBytes,
  filtersNarrowTheList,
  latestVsActivePreviewNeverSwapped,
  nonUuidDownloadSourceReturns400,
  storageBarAndSettingsStorageReachable,
  uploadViaDragAndDropShowsRow,
  viewerSeesRowsAndPreviewButNoMutatingControls,
} from "./knowledge-file-journey-steps";

// TASK-0013.5 — headed Playwright proofs at 1280/390 for the file product journey (§17):
// upload -> file row with scan badge -> latest-vs-active preview -> download -> storage bar and
// Settings > Storage. Every test body is imported from `knowledge-file-journey-steps.ts`
// (the `knowledge-files-steps.ts`/`knowledge-files-proofs.spec.ts` split precedent) — this file
// stays a thin list of `test(...)` declarations plus the seed declaration below.
//
// This spec references OTHER_AGENT_ID directly (the cross-tenant probe folded into the
// no-overflow test), so it declares that dependence for the `requiresSeed` auto fixture
// (tests/invariants/test_e2e_fixture_disposal.py's
// `test_every_spec_that_imports_a_seed_constant_declares_requires_seed`), matching every other
// spec in this directory that reads OTHER_AGENT_ID.
test.use({ requiresSeed: [{ id: OTHER_AGENT_ID, name: "Other Agent" }] });

test("editor uploads a file through the drag-and-drop control and the row shows name, size, type and a scan badge", async ({
  page,
  agents,
}) => {
  await uploadViaDragAndDropShowsRow(page, agents);
});

test("the preview panel labels the two versions 'Latest (not yet live)' and 'Active (what the agent uses)' and never swaps them", async ({
  page,
  agents,
}) => {
  await latestVsActivePreviewNeverSwapped(page, agents);
});

test("type and status filters narrow the source list to file sources and to a chosen scan status", async ({
  page,
  agents,
}) => {
  await filtersNarrowTheList(page, agents);
});

test("an editor downloads a version through the same-origin link and gets the stored filename back", async ({
  page,
  agents,
}) => {
  await downloadReturnsIdenticalBytes(page, agents);
});

// Team-lead follow-up (post-0013.3 traversal fix, fe0c3d5): the download relay validates every
// id with isValidUuid before ever calling fetch — a non-UUID `source` must be refused 400
// invalid_request, never reach the backend.
test("a non-UUID source id on /api/knowledge/download is refused 400 before the backend is ever reached", async ({
  page,
  agents,
}) => {
  await nonUuidDownloadSourceReturns400(page, agents);
});

test("the storage bar on data sources and the Settings > Storage card both render, and Settings > Storage is reachable from the tab strip", async ({
  page,
  agents,
}) => {
  await storageBarAndSettingsStorageReachable(page, agents);
});

test("data sources and Settings > Storage render without horizontal overflow at 1280 and at 390", async ({
  page,
  agents,
}) => {
  await dataSourcesAndSettingsStorageNoOverflow(page, agents);
});

test("a viewer sees file rows and the preview but no upload control and no download link", async ({
  page,
  agents,
}) => {
  await viewerSeesRowsAndPreviewButNoMutatingControls(page, agents);
});
