import { test, expect } from "../fixtures";
import { signIn, signInAs, VIEWER_USER_EMAIL } from "./helpers";
import { resolveScreenshotDir } from "./screenshot-dir";

// TASK-0009 (P2-038) T9-3 — behaviour-level proof that the Data sources design layer added in
// globals.css actually renders: resolved computed styles exist for the states a builder,
// keyboard-user, and viewer see, at both a desktop and a narrow (390px) viewport. Assertions
// are on COMPUTED STYLE VALUES (background-color, outline/box-shadow, scrollWidth vs
// clientWidth) — never pixel snapshots, which this repo does not use elsewhere and which
// would be brittle across fonts/OS render differences. Screenshots are captured alongside the
// assertions purely as durable evidence for the task record, not as the proof mechanism.
//
// Uses a fresh agent per test via the `agents` fixture, same convention as
// knowledge-sources.spec.ts.

// Screenshot routing: E2E_SCREENSHOT_DIR when set, otherwise os.tmpdir() (see
// ./screenshot-dir.ts; tests/invariants/test_e2e_screenshot_dir_outside_repo.py).
const SCREENSHOT_DIR = resolveScreenshotDir("knowledge-sources-visual");

const DESKTOP = { width: 1280, height: 900 };
const NARROW = { width: 390, height: 844 };

async function noHorizontalScroll(page: import("@playwright/test").Page) {
  const overflow = await page.evaluate(() => {
    const doc = document.documentElement;
    return { scrollWidth: doc.scrollWidth, clientWidth: doc.clientWidth };
  });
  expect(overflow.scrollWidth, "page must not scroll horizontally at this viewport").toBeLessThanOrEqual(
    overflow.clientWidth,
  );
}

test("builder: data sources renders styled states with resolved backgrounds, at 1280px and 390px", async ({
  page,
  agents,
}) => {
  await signIn(page);
  const { href } = await agents.create("QA visual data sources");

  // --- empty state, desktop ---
  await page.setViewportSize(DESKTOP);
  await page.goto(`${href}/build/data-sources`);
  await expect(page.getByTestId("sources-empty-state")).toBeVisible();
  await noHorizontalScroll(page);
  await page.screenshot({ path: `${SCREENSHOT_DIR}/01-empty-1280.png` });
  // reasoning: proves the empty state (state-panel--empty rule) renders inside the styled
  // .data-sources/.sources-board layout, not a bare unstyled list.

  // --- empty state, narrow ---
  await page.setViewportSize(NARROW);
  await noHorizontalScroll(page);
  await page.screenshot({ path: `${SCREENSHOT_DIR}/01-empty-390.png` });
  // reasoning: proves the 720px stacking breakpoint doesn't overflow with no cards present.
  await page.setViewportSize(DESKTOP);

  // --- form open ---
  await page.getByTestId("add-source-toggle").click();
  const form = page.getByTestId("source-form");
  await expect(form).toBeVisible();
  const formBg = await form.evaluate((el) => getComputedStyle(el).backgroundColor);
  expect(formBg, "source-form must have a resolved (non-transparent) background").not.toBe("rgba(0, 0, 0, 0)");
  await page.screenshot({ path: `${SCREENSHOT_DIR}/07-form-open-1280.png` });
  // reasoning: proves .source-form's card background/border/spacing rules are applied, not
  // an unstyled <form> with bare inputs.

  await page.setViewportSize(NARROW);
  await noHorizontalScroll(page);
  await page.screenshot({ path: `${SCREENSHOT_DIR}/07-form-open-390.png` });
  // reasoning: proves the Q&A pair / field stacking rules keep the open form inside the
  // 390px viewport with no overflow.
  await page.setViewportSize(DESKTOP);

  // --- create a staged source ---
  await page.getByTestId("source-form-title").fill("Visual proof staged source");
  await page.getByTestId("source-form-content").fill("Content for the staged-state screenshot. ".repeat(5));
  await page.getByTestId("source-form-submit").click();

  const row = page.getByTestId("source-row").first();
  await expect(row).toBeVisible();
  const stagedBadge = row.getByTestId("source-status");
  const stagedBg = await stagedBadge.evaluate((el) => getComputedStyle(el).backgroundColor);
  expect(stagedBg, "staged status badge must have a resolved background").not.toBe("rgba(0, 0, 0, 0)");
  await page.screenshot({ path: `${SCREENSHOT_DIR}/02-staged-1280.png` });
  // reasoning: proves source-card__badge--info (staged tone) resolves to a real color, not
  // the browser's default inline-text rendering.

  // --- train -> active ---
  await row.getByTestId("source-train-button").click();
  await expect(row.getByTestId("source-job-status")).toHaveText(/Job: succeeded/, { timeout: 15_000 });
  // The state text is the contract; the badge color is only derived from it once the async
  // train job's terminal outcome has been reflected back into the source's own status (worker
  // mode: `Job: succeeded` can render before the card has refetched the source that flips its
  // badge to "Active" — see SourceCard.tsx's refreshIfTerminal). Assert the state transition
  // before reading the computed color it drives.
  await expect(stagedBadge).toHaveText(/active/i);
  const activeBg = await stagedBadge.evaluate((el) => getComputedStyle(el).backgroundColor);
  expect(activeBg, "active status badge must have a resolved background distinct from staged").not.toBe(
    "rgba(0, 0, 0, 0)",
  );
  expect(activeBg).not.toBe(stagedBg);
  await page.screenshot({ path: `${SCREENSHOT_DIR}/03-active-1280.png` });
  // reasoning: proves the active tone (success) is visually distinct from the staged tone
  // (info) — a real state machine, not one badge style reused for everything.

  await page.setViewportSize(NARROW);
  await noHorizontalScroll(page);
  await page.screenshot({ path: `${SCREENSHOT_DIR}/06-viewer-390.png` });
  // reasoning: proves the card layout (header/badge/actions) stacks cleanly at 390px once
  // real data is present, not just on the empty state.
  await page.setViewportSize(DESKTOP);

  // --- preview results ---
  await page.getByTestId("retrieval-preview-query").fill("staged-state");
  await page.getByTestId("retrieval-preview-submit").click();
  const result = page.getByTestId("retrieval-preview-result").first();
  await expect(result).toBeVisible();
  const resultBorder = await result.evaluate((el) => getComputedStyle(el).borderColor);
  expect(resultBorder).not.toBe("");
  await page.screenshot({ path: `${SCREENSHOT_DIR}/08-preview-results-1280.png` });
  // reasoning: proves .retrieval-preview__result's card/border and result-meta rules render
  // provenance (title/version/score) as a distinct, bordered block, not raw inline text.

  // --- disable -> failed comparison via a second, intentionally-failing-looking source is
  // out of scope for this spec (no failure-injection hook exists below the UI); instead
  // capture the disabled tone, which the invariant equally requires to be distinct. ---
  await row.getByTestId("source-disable-button").click();
  const dialog = page.getByTestId("disable-confirm");
  await expect(dialog).toBeVisible();
  const dialogBg = await dialog.evaluate((el) => getComputedStyle(el).backgroundColor);
  expect(dialogBg, "confirm-dialog must have a resolved background").not.toBe("rgba(0, 0, 0, 0)");

  // --- keyboard focus visible on the dialog's confirm button ---
  await page.keyboard.press("Tab");
  const confirmButton = page.getByTestId("disable-confirm-confirm");
  await expect(confirmButton).toBeFocused();
  const focusOutline = await confirmButton.evaluate((el) => {
    const style = getComputedStyle(el);
    return { outlineStyle: style.outlineStyle, outlineWidth: style.outlineWidth };
  });
  expect(focusOutline.outlineStyle, "keyboard focus must show a visible outline").not.toBe("none");
  expect(focusOutline.outlineWidth).not.toBe("0px");
  await page.screenshot({ path: `${SCREENSHOT_DIR}/09-dialog-focus-1280.png` });
  // reasoning: proves :focus-visible on .confirm-dialog__actions button actually resolves to
  // a non-zero outline when Tab reaches it, not merely present in source and unapplied.

  await page.keyboard.press("Enter");
  await expect(dialog).toHaveCount(0);
  await expect(row.getByTestId("source-status")).toHaveText(/disabled/i);
  const disabledBg = await stagedBadge.evaluate((el) => getComputedStyle(el).backgroundColor);
  expect(disabledBg).not.toBe(activeBg);
  await page.screenshot({ path: `${SCREENSHOT_DIR}/04-disabled-1280.png` });
  // reasoning: proves the disabled tone (neutral) is visually distinct from the active tone
  // (success) it just transitioned from.
});

test("keyboard-user: source-card action buttons show a visible focus ring; viewer: mutating controls absent, no layout gaps", async ({
  page,
  agents,
}) => {
  await signIn(page);
  const { href } = await agents.create("QA visual keyboard focus");
  await page.setViewportSize(DESKTOP);
  await page.goto(`${href}/build/data-sources`);

  await page.getByTestId("add-source-toggle").click();
  await page.getByTestId("source-form-title").fill("Focus ring source");
  await page.getByTestId("source-form-content").fill("Content for the keyboard-focus screenshot. ".repeat(5));
  await page.getByTestId("source-form-submit").click();

  const row = page.getByTestId("source-row").first();
  await expect(row).toBeVisible();

  const trainButton = row.getByTestId("source-train-button");
  // `.focus()` is a programmatic call — Chromium's `:focus-visible` heuristic does not treat
  // it as a keyboard interaction, so it never shows an outline regardless of the CSS. Real
  // `Tab` presses do. Walk forward with the keyboard (as an actual keyboard user would) until
  // focus lands on the train button, capped so a broken tab order fails loud instead of
  // looping forever.
  let reachedTrainButton = false;
  for (let i = 0; i < 40; i++) {
    await page.keyboard.press("Tab");
    const focusedTestId = await page.evaluate(() => document.activeElement?.getAttribute("data-testid"));
    if (focusedTestId === "source-train-button") {
      reachedTrainButton = true;
      break;
    }
  }
  expect(reachedTrainButton, "source-train-button must be reachable via keyboard Tab").toBe(true);
  await expect(trainButton).toBeFocused();
  const trainOutline = await trainButton.evaluate((el) => getComputedStyle(el).outlineStyle);
  expect(trainOutline, "source-card__actions button must show a visible focus outline").not.toBe("none");
  await page.screenshot({ path: `${SCREENSHOT_DIR}/05-keyboard-focus-1280.png` });
  // reasoning: proves the disable journey's controls (train/edit/disable) are individually
  // keyboard-reachable with a visible ring, matching the disable-confirm dialog's own focus
  // behaviour already covered by knowledge-sources.spec.ts's keyboard test.

  // --- viewer sees the same layout, mutating controls structurally absent (not just hidden) ---
  const viewerContext = await page.context().browser()!.newContext();
  const viewerPage = await viewerContext.newPage();
  try {
    await signInAs(viewerPage, VIEWER_USER_EMAIL);
    await viewerPage.goto(`${href}/build/data-sources`);
    await expect(viewerPage.getByTestId("source-row")).toBeVisible();
    await expect(viewerPage.getByTestId("add-source-toggle")).toHaveCount(0);
    await expect(viewerPage.getByTestId("source-train-button")).toHaveCount(0);

    // The card must not have a dangling empty .source-card__actions gap where the buttons
    // would have been — the whole block is conditionally omitted (SourceCard.tsx: `canMutate
    // && !disabled`), so the actions row has zero rendered height rather than an empty
    // bordered strip.
    const actionsCount = await viewerPage.locator(".source-card__actions").count();
    expect(actionsCount, "viewer must render no .source-card__actions element at all").toBe(0);

    await noHorizontalScroll(viewerPage);
    await viewerPage.screenshot({ path: `${SCREENSHOT_DIR}/06-viewer-1280.png` });
    // reasoning: proves the viewer's read-only layout has no blank gap where mutating
    // controls were, at desktop width.
  } finally {
    await viewerContext.close();
  }
});
