import { test, expect } from "@playwright/test";
import { signIn, SEEDED_AGENT_ID } from "./helpers";

// The seeded agent has no published configuration ({"config": null} from GET
// /agents/{id}/config), so Playground Overview must render the real empty state rather than
// a blank page, a crash, or fabricated config values.
test("Playground Overview shows the no-published-configuration empty state", async ({ page }) => {
  await signIn(page);

  const response = await page.goto(`/agents/${SEEDED_AGENT_ID}/playground/overview`);
  expect(response?.ok()).toBeTruthy();

  await expect(page.getByText("No published configuration")).toBeVisible();
  await expect(
    page.getByText("This agent has no published version yet.", { exact: false }),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: "Go to Build > Instructions" })).toHaveAttribute(
    "href",
    `/agents/${SEEDED_AGENT_ID}/build/instructions`,
  );
});
