import { test, expect } from "@playwright/test";
import { signIn } from "./helpers";

// Guards the login wall itself: an unauthenticated visitor must never see /agents, and a real
// sign-in must actually land there. This is the boundary middleware.ts enforces.
test("unauthenticated /agents redirects to /login, and signing in reaches /agents", async ({ page }) => {
  await page.goto("/agents");
  await expect(page).toHaveURL(/\/login/);
  await expect(page.locator("#workspaceName")).toBeVisible();

  await signIn(page);
  await expect(page.getByRole("heading", { name: "Agents" })).toBeVisible();
});
