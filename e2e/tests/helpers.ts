import { Page, expect } from "@playwright/test";

// Seeded fixture ids from src/enterprise_support_agent/api/seed.py, applied by the `migrate`
// service in docker-compose.yml. The demo user is `owner` of the demo workspace/agent below.
// Read-only uses ONLY (existence, tenancy boundary) — its own status/config is mutable shared
// state that any other test run, or a human clicking around the UI, can change (this is exactly
// what made INV-QA-0001's proof non-reproducible: agents-list.spec.ts asserted "draft" against
// this row and someone published it out from under the test with no code change). Specs that
// need a specific agent state must create their own agent via `createAgent` below, per
// config-versioning.spec.ts's original pattern.
export const SEEDED_AGENT_ID = "00000000-0000-0000-0000-000000000002";
export const SEEDED_AGENT_NAME = "Demo Agent";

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

// Creates a fresh agent via the real UI (POST /workspaces/{id}/agents under the hood) and
// returns its id and detail-page href. New agents always start in "draft" status with no
// published version (backend default; api/routes/v1.py's create_agent never accepts a target
// status) — this is what lets specs assert a specific agent lifecycle state without depending
// on any row another test, or a human, might have mutated. Caller must already be signed in.
// Assumes the current page can navigate; navigates to /agents itself.
export async function createAgent(page: Page, namePrefix: string): Promise<{ id: string; href: string }> {
  await page.goto("/agents");
  const agentName = `${namePrefix} ${Date.now()}`;
  await page.getByLabel("New agent name").fill(agentName);
  await page.getByRole("button", { name: "Create agent" }).click();

  const link = page
    .locator("li", { has: page.locator(".agent-card__name", { hasText: agentName }) })
    .locator("a.agent-card");
  await expect(link).toBeVisible();
  const href = await link.getAttribute("href");
  if (!href) throw new Error(`Newly created agent "${agentName}" had no href.`);
  const id = href.split("/").filter(Boolean).pop();
  if (!id) throw new Error(`Could not extract agent id from href "${href}".`);
  return { id, href };
}
