import { test, expect } from "@playwright/test";
import { signIn, createAgent } from "./helpers";

// A freshly created agent has no published configuration ({"config": null} from GET
// /agents/{id}/config), so Playground Overview must render the real empty state rather than
// a blank page, a crash, or fabricated config values.
//
// Creates its own agent rather than reading the seeded Demo Agent: "no published
// configuration" is mutable shared state (any other test run, or a human publishing through
// the UI, changes it with no code change — the exact drift that made INV-QA-0001's proof
// non-reproducible). A freshly created agent always starts with nothing published, so this
// spec owns the fact it asserts.
test("Playground Overview shows the no-published-configuration empty state", async ({ page }) => {
  await signIn(page);
  const { id, href } = await createAgent(page, "QA playground empty");

  const response = await page.goto(`${href}/playground/overview`);
  expect(response?.ok()).toBeTruthy();

  await expect(page.getByText("No published configuration")).toBeVisible();
  await expect(
    page.getByText("This agent has no published version yet.", { exact: false }),
  ).toBeVisible();
  await expect(page.getByRole("link", { name: "Go to Build > Instructions" })).toHaveAttribute(
    "href",
    `/agents/${id}/build/instructions`,
  );
});
