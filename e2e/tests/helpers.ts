import { Page, expect } from "@playwright/test";
import { SEEDS, DEMO_USER_EMAIL } from "../fixtures";

// Seeded fixture ids from src/enterprise_support_agent/api/seed.py, applied by the `migrate`
// service in docker-compose.yml. The demo user is `owner` of the demo workspace/agent below.
// Read-only uses ONLY (existence, tenancy boundary) — its own status/config is mutable shared
// state that any other test run, or a human clicking around the UI, can change (this is exactly
// what made INV-QA-0001's proof non-reproducible: agents-list.spec.ts asserted "draft" against
// this row and someone published it out from under the test with no code change). Specs that
// need a specific agent state must create their own agent via `createAgent` below, per
// config-versioning.spec.ts's original pattern.
//
// Fix 11: `../fixtures.ts` (`SEEDS`) is now the single owner of these three ids/names — this
// file used to define its own copy, which `fixtures.ts` ALSO privately duplicated for its
// PROTECTED_AGENT_IDS use. Re-exported here under their original names so
// config-versioning.spec.ts / cross-tenant.spec.ts don't need to change their imports.
// A spec that reads these directly (rather than via `test.use({ requiresSeed: [...] })`) is
// exactly the silent-seed-dependence gap fix 11 closes — see
// tests/invariants/test_e2e_fixture_disposal.py's
// `test_every_spec_that_imports_a_seed_constant_declares_requires_seed`.
export const SEEDED_AGENT_ID = SEEDS.demoAgent.id;
export const SEEDED_AGENT_NAME = SEEDS.demoAgent.name;

// A second workspace/agent the demo user is deliberately NOT a member of (seed.py's
// OTHER_WORKSPACE_ID / OTHER_AGENT_ID) — the cross-tenant fail-closed target (spec §8 / INV-QA-0001).
export const OTHER_AGENT_ID = SEEDS.otherAgent.id;

export { DEMO_USER_EMAIL };

// TASK-0004 group (f): a VIEWER member of the DEMO workspace (seed.py), distinct from the demo
// user who is `owner` everywhere. Used by knowledge-sources.spec.ts's role-variant journey —
// same workspace/agent as the demo (editor-equivalent, per phase2-contracts.md §5) user, so no
// second agent or seed change is needed to exercise "viewer sees the page read-only".
export const VIEWER_USER_EMAIL = "viewer@acme.com";

// Signs in through the real form — not a cookie shortcut — so this exercises the actual
// session-issuing path (LoginForm -> POST /api/session -> POST /api/v1/auth/login, which sets
// the backend-issued, backend-verified ecsa_session cookie; docs/specs/phase1-contracts.md §0/§1).
export async function signIn(page: Page) {
  await signInAs(page, DEMO_USER_EMAIL);
}

// TASK-0004 group (f): generalizes `signIn` to any seeded identity (currently DEMO_USER_EMAIL
// and VIEWER_USER_EMAIL) — same real login-form path, just parameterized on which seeded user.
export async function signInAs(page: Page, email: string) {
  await page.goto("/login");
  await page.locator("#email").fill(email);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page).toHaveURL(/\/agents$/);
}

// Agent creation lives in ../fixtures.ts now, not here: it is the only module allowed to drive
// the agent-creation UI, because it is also the only module that disposes of what it creates
// (tests/invariants/test_e2e_fixture_disposal.py). Specs that need an agent should import
// `test`/`expect` from "../fixtures" and use the `agents` fixture's `create(namePrefix)`.
