import { Page, expect } from "@playwright/test";

// Seeded fixture ids from src/enterprise_support_agent/api/seed.py, applied by the `migrate`
// service in docker-compose.yml. The demo user is `owner` of the demo workspace/agent below.
export const SEEDED_AGENT_ID = "00000000-0000-0000-0000-000000000002";
export const SEEDED_AGENT_NAME = "Demo Agent";
// The API returns the raw status as "draft"; `.agent-card__status` applies
// text-transform: capitalize, which is what renders it as "Draft" on screen.
export const SEEDED_AGENT_STATUS = "draft";

// A second workspace/agent the demo user is deliberately NOT a member of (seed.py's
// OTHER_WORKSPACE_ID / OTHER_AGENT_ID) — the cross-tenant fail-closed target (spec §8 / INV-QA-0001).
export const OTHER_AGENT_ID = "00000000-0000-0000-0000-000000000004";

// Seeded identity: `SeededIdentityProvider` (adapters/platform/identity.py) matches by email
// only — `secret` is accepted but ignored — so no secret field is needed for this account.
export const DEMO_USER_EMAIL = "demo@acme.com";

// Signs in through the real form — not a cookie shortcut — so this exercises the actual
// session-issuing path (LoginForm -> POST /api/session -> POST /api/v1/auth/login, which sets
// the backend-issued, backend-verified ecsa_session cookie; docs/specs/phase1-contracts.md §0/§1).
export async function signIn(page: Page) {
  await page.goto("/login");
  await page.locator("#email").fill(DEMO_USER_EMAIL);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/agents$/);
}
