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

// Agent creation lives in ../fixtures.ts now, not here: it is the only module allowed to drive
// the agent-creation UI, because it is also the only module that disposes of what it creates
// (tests/invariants/test_e2e_fixture_disposal.py). Specs that need an agent should import
// `test`/`expect` from "../fixtures" and use the `agents` fixture's `create(namePrefix)`.
