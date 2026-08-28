import { request as pwRequest } from "@playwright/test";
import { test, expect } from "../fixtures";
import { signIn, signInAs, VIEWER_USER_EMAIL } from "./helpers";

// TASK-0004 group (f), F1 — Build > Data sources (docs/specs/phase2-contracts.md §10):
// "train-and-preview, edit-then-preview-unchanged-until-retrain, ... role-variant journey
// (editor passes, viewer denied)". Binds .harness/tasks/TASK-0004.risk.yaml surface 1's e2e
// claim ("the full sources journey passes as builder and is denied as viewer; the disable
// confirmation is completable and cancelable via the keyboard path alone").
//
// Uses a FRESH agent from the `agents` fixture (never the seeded demo agent) so the
// empty-state assertion is real — the seeded agent may have accumulated sources from other
// runs/specs by the time this runs.

const API_BASE_URL = process.env.E2E_API_BASE_URL ?? "http://localhost:8000";

test("builder: add, train, preview with provenance, edit-then-preview-unchanged-until-retrain, and Q&A variant", async ({
  page,
  agents,
}) => {
  await signIn(page);
  const { id: agentId, href } = await agents.create("QA knowledge sources");

  await page.goto(`${href}/build/data-sources`);
  await expect(page.getByTestId("sources-empty-state")).toBeVisible();
  await expect(page.getByTestId("sources-list")).toHaveCount(0);

  // --- add a text source ---
  await page.getByTestId("add-source-toggle").click();
  await page.getByTestId("source-form-title").fill("Refund policy");
  await page.getByTestId("source-form-content").fill("Refunds are issued within 30 days of purchase. ".repeat(5));
  await page.getByTestId("source-form-submit").click();

  const row = page.getByTestId("source-row").first();
  await expect(row).toBeVisible();
  await expect(row.getByTestId("source-title")).toHaveText("Refund policy");
  await expect(row.getByTestId("source-status")).toHaveText(/staged|no active version/i);

  // --- train, see job succeeded + active v1 ---
  await row.getByTestId("source-train-button").click();
  await expect(row.getByTestId("source-job-status")).toHaveText(/Job: succeeded/, { timeout: 15_000 });
  await expect(row.getByTestId("source-active-version")).toContainText("v1");

  // --- retrieval preview returns the chunk with provenance (title, version 1) ---
  await page.getByTestId("retrieval-preview-query").fill("refund");
  await page.getByTestId("retrieval-preview-submit").click();
  const result = page.getByTestId("retrieval-preview-result").first();
  await expect(result).toBeVisible();
  await expect(result).toContainText("Refund policy");
  await expect(result).toContainText("v1");

  // --- edit-then-preview-unchanged-until-retrain ---
  await row.getByTestId("source-edit-button").click();
  await page.getByTestId("source-form-content").fill("Refunds are now issued within 14 days of purchase. ".repeat(5));
  await page.getByTestId("source-form-submit").click();
  await expect(row.getByTestId("source-active-version")).toContainText("v1"); // still v1, staged v2 not yet active

  await page.getByTestId("retrieval-preview-submit").click();
  const stillV1 = page.getByTestId("retrieval-preview-result").first();
  await expect(stillV1).toContainText("v1"); // preview is UNCHANGED until retrain

  await row.getByTestId("source-train-button").click();
  await expect(row.getByTestId("source-job-status")).toHaveText(/Job: succeeded/, { timeout: 15_000 });
  await expect(row.getByTestId("source-active-version")).toContainText("v2");

  await page.getByTestId("retrieval-preview-submit").click();
  const nowV2 = page.getByTestId("retrieval-preview-result").first();
  await expect(nowV2).toContainText("v2");

  // --- Q&A source variant ---
  await page.getByTestId("add-source-toggle").click();
  await page.getByTestId("source-form-title").fill("Shipping FAQ");
  await page.getByTestId("source-form-type-qa").click();
  await page.getByTestId("source-form-qa-question").first().fill("How long does shipping take?");
  await page.getByTestId("source-form-qa-answer").first().fill("Shipping takes 3 to 5 business days.");
  await page.getByTestId("source-form-submit").click();

  const qaRow = page.getByTestId("source-row").filter({ hasText: "Shipping FAQ" });
  await expect(qaRow).toBeVisible();
  await qaRow.getByTestId("source-train-button").click();
  await expect(qaRow.getByTestId("source-job-status")).toHaveText(/Job: succeeded/, { timeout: 15_000 });

  await page.getByTestId("retrieval-preview-query").fill("shipping");
  await page.getByTestId("retrieval-preview-submit").click();
  await expect(page.getByTestId("retrieval-preview-results")).toContainText("Shipping FAQ");
});

test("viewer: data-sources renders read-only (no mutating controls), and a direct API POST is refused 403", async ({
  page,
  agents,
}) => {
  await signIn(page);
  const { id: agentId, href } = await agents.create("QA knowledge sources viewer");

  // As builder: add one source so the viewer view below has something real to look at (an
  // empty state would trivially have "no controls" and prove nothing about role gating).
  await page.goto(`${href}/build/data-sources`);
  await page.getByTestId("add-source-toggle").click();
  await page.getByTestId("source-form-title").fill("Return policy");
  await page.getByTestId("source-form-content").fill("Returns accepted within 14 days. ".repeat(5));
  await page.getByTestId("source-form-submit").click();
  await expect(page.getByTestId("source-row")).toBeVisible();

  // Sign in as the seeded viewer (same demo workspace, §5: viewer < editor) in a fresh
  // context so the builder's cookie is not reused.
  const viewerContext = await page.context().browser()!.newContext();
  const viewerPage = await viewerContext.newPage();
  try {
    await signInAs(viewerPage, VIEWER_USER_EMAIL);
    await viewerPage.goto(`${href}/build/data-sources`);

    // List and preview ARE visible to a viewer (§5: read-only surfaces are viewer+).
    await expect(viewerPage.getByTestId("sources-list")).toBeVisible();
    await expect(viewerPage.getByTestId("source-row")).toContainText("Return policy");
    await expect(viewerPage.locator("section.retrieval-preview")).toBeVisible();

    // Mutating controls are structurally ABSENT, not merely disabled.
    await expect(viewerPage.getByTestId("add-source-toggle")).toHaveCount(0);
    await expect(viewerPage.getByTestId("source-train-button")).toHaveCount(0);
    await expect(viewerPage.getByTestId("source-edit-button")).toHaveCount(0);
    await expect(viewerPage.getByTestId("source-disable-button")).toHaveCount(0);

    // Below-UI shape: a raw API POST with the viewer's own session cookie is refused 403,
    // not merely hidden in the UI.
    const api = await pwRequest.newContext({
      baseURL: API_BASE_URL,
      storageState: await viewerContext.storageState(),
    });
    try {
      const resp = await api.post(
        `/api/v1/workspaces/00000000-0000-0000-0000-000000000001/agents/${agentId}/knowledge/sources`,
        { data: { source_type: "text", title: "should be refused", content: "x ".repeat(20) } },
      );
      expect(resp.status()).toBe(403);
    } finally {
      await api.dispose();
    }
  } finally {
    await viewerContext.close();
  }
});

test("disable confirmation: keyboard-only cancel path leaves the source active, keyboard-only confirm path disables it", async ({
  page,
  agents,
}) => {
  await signIn(page);
  const { href } = await agents.create("QA knowledge disable keyboard");

  await page.goto(`${href}/build/data-sources`);
  await page.getByTestId("add-source-toggle").click();
  await page.getByTestId("source-form-title").fill("Warranty terms");
  await page.getByTestId("source-form-content").fill("Warranty covers manufacturing defects for one year. ".repeat(5));
  await page.getByTestId("source-form-submit").click();

  const row = page.getByTestId("source-row").first();
  await row.getByTestId("source-train-button").click();
  await expect(row.getByTestId("source-job-status")).toHaveText(/Job: succeeded/, { timeout: 15_000 });

  await page.getByTestId("retrieval-preview-query").fill("warranty");
  await page.getByTestId("retrieval-preview-submit").click();
  await expect(page.getByTestId("retrieval-preview-result")).toContainText("Warranty terms");

  // --- Escape cancels: focus the disable button, Enter opens the dialog, Escape cancels ---
  await row.getByTestId("source-disable-button").focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByTestId("disable-confirm");
  await expect(dialog).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);

  await expect(row.getByTestId("source-status")).not.toHaveText(/disabled/i);
  await page.getByTestId("retrieval-preview-submit").click();
  await expect(page.getByTestId("retrieval-preview-result")).toContainText("Warranty terms");

  // --- reopen, Tab to Confirm, Enter -> disabled ---
  await row.getByTestId("source-disable-button").focus();
  await page.keyboard.press("Enter");
  await expect(dialog).toBeVisible();
  await expect(page.getByTestId("disable-confirm-cancel")).toBeFocused(); // opens focused on Cancel (safer default)
  await page.keyboard.press("Tab");
  await expect(page.getByTestId("disable-confirm-confirm")).toBeFocused();
  await page.keyboard.press("Enter");
  await expect(dialog).toHaveCount(0);

  await expect(row.getByTestId("source-status")).toHaveText(/disabled/i);
  await page.getByTestId("retrieval-preview-submit").click();
  await expect(page.getByTestId("retrieval-preview-results")).not.toContainText("Warranty terms");
});
