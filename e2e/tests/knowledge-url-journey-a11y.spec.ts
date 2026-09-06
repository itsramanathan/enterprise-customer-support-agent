import { test } from "../fixtures";
import {
  headerCheckboxAccessibleNameSaysOnThisPage,
  typedCountConfirmationKeyboardReachableWithAccessibleName,
} from "./knowledge-url-journey-steps";

// TASK-0016.7 Part A — accessibility proofs for the URL corpus journey's new surfaces, trimmed
// by owner decision (2026-08-30) to match the EXISTING `knowledge-file-journey-a11y.spec.ts`
// precedent's tooling and approach: accessible names via getByRole/getByLabel, one keyboard-
// reachability check, one announced-state check. No axe-core or equivalent — there is none
// anywhere in this repo's package.json files today, and this subtask does not add one.
//
// Both titles below are FROZEN verbatim by the TASK-0016.risk.yaml orchestrator decision
// (2026-08-30) — do not rename either.

test("the typed count confirmation is reachable by keyboard and its accessible name states the action and the count", async ({
  page,
  agents,
}) => {
  await typedCountConfirmationKeyboardReachableWithAccessibleName(page, agents);
});

test("the bulk header checkbox accessible name says on this page", async ({ page, agents }) => {
  await headerCheckboxAccessibleNameSaysOnThisPage(page, agents);
});
