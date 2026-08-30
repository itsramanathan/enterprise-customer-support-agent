import { test } from "../fixtures";
import {
  previewApiCarriesPageProvenanceNotYetRenderedInUi,
  syncEnqueuesClaimsAndNeverClobbersTheActiveSnapshot,
} from "./knowledge-url-sync-steps";

// TASK-0015.8 — headed Playwright proof of the URL sync journey (overview §1,
// `.harness/briefs/TASK-0015.8.md`). No new UI ships here (TASK-0016 owns the
// corpus-management interface); this spec drives the API for the sync path
// TASK-0015 built and the EXISTING retrieval-preview UI for the part that
// already has a screen. Every assertion lives in
// `knowledge-url-sync-steps.ts` (the `knowledge-file-journey-steps.ts` split
// precedent); this file stays a thin list of `test(...)` declarations.
//
// Claim 1 (the existing 58-spec suite still passes with TASK-0015's schema,
// worker dispatch and route in place) is proved by running the WHOLE e2e
// suite, not by a test in this file — see the acceptance-criteria command in
// the brief. Claims 2 and 3 are the two tests below; the module header of
// `knowledge-url-sync-steps.ts` explains, in detail, why both are proved
// against a seeded snapshot and a policy-refused seed url rather than a real
// crawl, and what that narrows the claim to.
//
// Each test creates its OWN fresh agent via the `agents` fixture (never the
// seeded demo agent) — EXP-0009 and the brief's explicit instruction — so
// disposal is automatic: deleting the agent cascades through
// `knowledge_sources` to every page/page_version/membership/chunk/job row
// this spec seeds. No hand-rolled cleanup path to leak.

test("POST .../knowledge/sync enqueues a queued job, dedupes a concurrent re-POST, and a policy-refused run never clobbers the pre-existing active snapshot", async ({
  page,
  agents,
}) => {
  await syncEnqueuesClaimsAndNeverClobbersTheActiveSnapshot(page, agents);
});

test("the retrieval-preview API carries page provenance for a URL chunk; the existing preview UI shows the chunk text and source, and does not yet render the canonical URL", async ({
  page,
  agents,
}) => {
  await previewApiCarriesPageProvenanceNotYetRenderedInUi(page, agents);
});
