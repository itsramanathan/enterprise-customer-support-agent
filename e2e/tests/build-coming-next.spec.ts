import { test, expect } from "@playwright/test";
import { signIn, createAgent } from "./helpers";

// A Build sub-route with no backend contract yet must render its honest, phase-labelled
// coming-next card — not a blank page or a thrown error.
//
// Creates its own agent rather than reading the seeded Demo Agent: this route's rendering
// doesn't depend on the agent's lifecycle status, but self-owning the fixture is cheap and
// means this spec never depends on the seeded row's shape at all — including whatever status
// the same drift that broke INV-QA-0001's proof might leave it in (e.g. archived).
test("Build > Suggestions renders its phase-labelled coming-next card", async ({ page }) => {
  await signIn(page);
  const { href } = await createAgent(page, "QA coming-next");

  const response = await page.goto(`${href}/build/suggestions`);
  expect(response?.ok()).toBeTruthy();

  await expect(page.getByText(/Coming in Phase \d+/)).toBeVisible();
  // The sidebar also has a "Suggestions" nav link, so scope to the coming-next card itself.
  await expect(page.locator(".state-panel--coming-next .state-panel__title")).toHaveText("Suggestions");
});
