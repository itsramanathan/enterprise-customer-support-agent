import { test } from "../fixtures";
import { OTHER_AGENT_ID } from "./helpers";
import {
  DESKTOP,
  NARROW,
  alreadyQueuedIsNormalOutcome,
  mustTrainAgainNoticeSurvivesReload,
  runCorpusJourney,
  transportFailureOnBulkReportsAndDisablesNothing,
  viewerCannotBulkAndNonMemberSeesTenancy404,
} from "./knowledge-url-journey-steps";

// TASK-0016.7 Part A — headed Playwright proofs at 1280/390 for the whole URL corpus journey
// (overview §4e). Every test body is imported from `knowledge-url-journey-steps.ts` (the
// `knowledge-file-journey-steps.ts` / `knowledge-file-journey.spec.ts` split precedent) — this
// file stays a thin list of `test(...)` declarations.
//
// The five titles below are FROZEN verbatim by the TASK-0016.risk.yaml orchestrator decision
// (2026-08-30, after `.1` landed at c37d1b5) — do not rename any of them; `risk.py verify` keys
// each `blocking` evidence row's `proof` to the exact string.
//
// This spec references OTHER_AGENT_ID (the cross-tenant probe inside the viewer/tenancy test),
// so it declares that dependence for the `requiresSeed` auto fixture
// (tests/invariants/test_e2e_fixture_disposal.py's
// `test_every_spec_that_imports_a_seed_constant_declares_requires_seed`), matching every other
// spec in this directory that reads OTHER_AGENT_ID.
test.use({ requiresSeed: [{ id: OTHER_AGENT_ID, name: "Other Agent" }] });

test("a viewer cannot bulk disable or enable and a non-member sees the tenancy 404", async ({
  page,
  agents,
}) => {
  await viewerCannotBulkAndNonMemberSeesTenancy404(page, agents);
});

test("a transport failure on the bulk call is reported and disables nothing", async ({ page, agents }) => {
  await transportFailureOnBulkReportsAndDisablesNothing(page, agents);
});

test("the must train again notice survives a reload and names its source row", async ({ page, agents }) => {
  await mustTrainAgainNoticeSurvivesReload(page, agents);
});

test("already queued sources are reported as a normal outcome and not as a failure", async ({
  page,
  agents,
}) => {
  await alreadyQueuedIsNormalOutcome(page, agents);
});

// The full seven-step narrative (brief "The journey to prove"), run TWICE — once at 1280 (this
// extra, non-frozen test: "driven end to end at 1280 and again at 390" per the brief's own
// wording, and the home of reviewer adversarial case 1's config-edit-active-unchanged
// assertion, the single most valuable assertion in this subtask) and once more at 390 under the
// frozen title below, with the 390-specific bar/no-cover and confirm-input-reachable checks
// folded in.
test("the corpus journey completes at 1280 with the config edit keeping the agent live", async ({
  page,
  agents,
}) => {
  await runCorpusJourney(page, agents, DESKTOP);
});

test("the corpus journey completes at 390 with no sideways scroll", async ({ page, agents }) => {
  await runCorpusJourney(page, agents, NARROW);
});
