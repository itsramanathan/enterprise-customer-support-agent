import { test, expect } from "@playwright/test";
import { signIn, SEEDED_AGENT_ID } from "./helpers";

// A Build sub-route with no backend contract yet must render its honest, phase-labelled
// coming-next card — not a blank page or a thrown error.
test("Build > Suggestions renders its phase-labelled coming-next card", async ({ page }) => {
  await signIn(page);

  const response = await page.goto(`/agents/${SEEDED_AGENT_ID}/build/suggestions`);
  expect(response?.ok()).toBeTruthy();

  await expect(page.getByText(/Coming in Phase \d+/)).toBeVisible();
  // The sidebar also has a "Suggestions" nav link, so scope to the coming-next card itself.
  await expect(page.locator(".state-panel--coming-next .state-panel__title")).toHaveText("Suggestions");
});
