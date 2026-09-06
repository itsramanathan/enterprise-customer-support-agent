import { test } from "../fixtures";
import { poisonedTextNeverBecomesLiveMarkup } from "./knowledge-poisoned-render-steps";

// TASK-0016.7 Part B (formerly `.6`) — headed browser proof of plan §8.3 property (2), the UI
// half only: text extracted from a (seeded, not crawled — see knowledge-poisoned-render-steps.ts's
// header comment) hostile page reaches the DOM as a text node and never as markup, an executed
// script, or a live link. Title frozen verbatim by the TASK-0016.risk.yaml orchestrator decision
// (2026-08-30) — do not rename.
test("crawled page text reaches the DOM as a text node and never as markup", async ({ page, agents }) => {
  await poisonedTextNeverBecomesLiveMarkup(page, agents);
});
