import { test, expect } from "@playwright/test";
import { signIn } from "./helpers";

// Spec §8 assertions 2 & 3 / INV-QA-0001, exercised together against the real Build >
// Instructions flow (InstructionsForm.tsx): saving a draft must NOT move the "Active
// published" banner, and publishing MUST move it — asserted by reading the banner's actual
// rendered text before and after each action, not by inspecting network responses.
//
// Runs the full lifecycle so both directions are proven on the same agent:
//   no active version -> publish (banner moves) -> edit + save draft (banner must NOT move)
//   -> publish again (banner moves again, proving the earlier "no move" wasn't just it being
//   permanently stuck).
//
// Creates its own agent rather than reusing SEEDED_AGENT_ID: this test permanently mutates
// whatever agent it runs against (publishes real versions), and other specs
// (agents-list.spec.ts, playground-empty-state.spec.ts) depend on the seeded agent staying in
// its unpublished "draft" seed state. Sharing it would make suite order/parallelism-dependent.
test("saving a draft never moves the active published version; publishing does", async ({ page }) => {
  await signIn(page);

  await page.goto("/agents");
  const agentName = `QA versioning ${Date.now()}`;
  await page.getByLabel("New agent name").fill(agentName);
  await page.getByRole("button", { name: "Create agent" }).click();

  const newAgentLink = page.locator("li", { has: page.locator(".agent-card__name", { hasText: agentName }) }).locator("a.agent-card");
  await expect(newAgentLink).toBeVisible();
  const href = await newAgentLink.getAttribute("href");
  if (!href) throw new Error("Newly created agent card had no href.");

  await page.goto(`${href}/build/instructions`);
  const activeBadge = page.locator(".instructions-form__badge--active");
  const instructions = page.getByLabel("Instructions");
  const saveButton = page.getByRole("button", { name: "Save draft" });
  const publishButton = page.getByRole("button", { name: "Publish" });

  // Seeded agent starts with no published version (seed.py deliberately publishes nothing).
  await expect(activeBadge).toHaveText("Active published: none yet");

  // --- First publish: none yet -> v1 ---
  await instructions.fill(`Draft v1 instructions ${Date.now()}`);
  await expect(saveButton).toBeEnabled();
  await saveButton.click();
  await expect(page.locator(".instructions-form__notice")).toHaveText(
    "Draft saved. This has not changed what is live.",
  );
  // The save above must not have moved the banner off "none yet".
  await expect(activeBadge).toHaveText("Active published: none yet");

  await expect(publishButton).toBeEnabled();
  await publishButton.click();
  await expect(page.locator(".instructions-form__notice")).toHaveText("Published. This is now live.");
  await expect(activeBadge).toHaveText("Active published: v1");

  // --- Assertion 2: editing + saving a new draft must NOT move v1 ---
  await instructions.fill(`Draft v2 instructions ${Date.now()}`);
  await expect(saveButton).toBeEnabled();
  await saveButton.click();
  await expect(page.locator(".instructions-form__notice")).toHaveText(
    "Draft saved. This has not changed what is live.",
  );
  await expect(activeBadge).toHaveText("Active published: v1");

  // --- Assertion 3: publishing again does move it, to v2 ---
  await expect(publishButton).toBeEnabled();
  await publishButton.click();
  await expect(page.locator(".instructions-form__notice")).toHaveText("Published. This is now live.");
  await expect(activeBadge).toHaveText("Active published: v2");
});
