import { Page, expect } from "@playwright/test";

// Seeded fixture ids from docker/postgres seed data (see docker-compose.yml `migrate` service).
export const SEEDED_AGENT_ID = "00000000-0000-0000-0000-000000000002";
export const SEEDED_AGENT_NAME = "Demo Agent";
// The API returns the raw status as "draft"; `.agent-card__status` applies
// text-transform: capitalize, which is what renders it as "Draft" on screen.
export const SEEDED_AGENT_STATUS = "draft";

// Signs in through the real form — not a cookie shortcut — so this exercises the actual
// session-issuing path (POST /api/session -> HMAC-signed cookie) that the other tests assume.
export async function signIn(page: Page) {
  await page.goto("/login");
  await page.locator("#workspaceName").fill("Acme Support");
  await page.locator("#email").fill("qa@acme.example");
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/agents$/);
}
