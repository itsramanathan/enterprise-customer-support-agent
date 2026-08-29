import { test } from "../fixtures";
import {
  everyFilterAndUploadInputHasAccessibleName,
  scanBadgeStatesItsStatusAsText,
  uploadFailureAnnouncedWithSupportCode,
  uploadLabelFocusRingViaTab,
  uploadReachableByTabActivatesWithEnter,
} from "./knowledge-file-journey-steps";

// TASK-0013.5 — keyboard path and accessible-labelling proofs for the file product journey
// (§17), companion to `knowledge-file-journey.spec.ts`. Same steps-module split.

test("the upload control is reachable by Tab, activates with Enter, and shows a visible focus ring", async ({
  page,
  agents,
}) => {
  await uploadReachableByTabActivatesWithEnter(page, agents);
});

test("every filter select and the upload input has an accessible name", async ({ page, agents }) => {
  await everyFilterAndUploadInputHasAccessibleName(page, agents);
});

test("the scan badge is not colour-only: its text states the scan status", async ({ page, agents }) => {
  await scanBadgeStatesItsStatusAsText(page, agents);
});

test("an upload failure is announced in a live region and shows the backend's support code verbatim", async ({
  page,
  agents,
}) => {
  await uploadFailureAnnouncedWithSupportCode(page, agents);
});

// Team-lead follow-up (post-focus-ring-fix, 61df9d9): the ring lives on `.upload-control` via
// `:has(:focus-visible)`, not on the individually-focused element — assert the computed
// outline on that ancestor directly.
test("Tab reaches the upload label and its computed outline shows a visible focus ring", async ({
  page,
  agents,
}) => {
  await uploadLabelFocusRingViaTab(page, agents);
});
