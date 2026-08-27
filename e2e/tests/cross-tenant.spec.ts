import { test, expect } from "../fixtures";
import { signIn, OTHER_AGENT_ID } from "./helpers";

// Spec §8 assertion 1 / INV-QA-0001: a member of workspace A requesting workspace B's agent
// gets the not-found surface — asserted as what the user SEES, not just a response status.
//
// The demo user (signed in via signIn) is `owner` of the DEMO workspace only. OTHER_AGENT_ID
// belongs to a second, seeded workspace the demo user is deliberately not a member of
// (src/enterprise_support_agent/api/seed.py). Every agent route resolves the caller's
// workspace from the verified session (src/lib/workspace.ts), then looks the agent up scoped
// to THAT workspace id (api/routes/v1.py `_require_agent`) — so requesting OTHER_AGENT_ID
// while signed in as the demo user exercises the real cross-tenant path: the agent exists,
// just not in a workspace this session can see, and the backend must 404 rather than leak
// that distinction (spec §3: non-membership/cross-tenant is always 404, never 403).
//
// Fix 11: this test's whole premise depends on OTHER_AGENT_ID still being named "Other Agent"
// (the final assertion checks that name never renders) — declare that dependence so a drifted
// seed (renamed/deleted) fails here, before the test body, with a message naming the seed,
// instead of failing confusingly at the last assertion below.
test.use({ requiresSeed: [{ id: OTHER_AGENT_ID, name: "Other Agent" }] });

test("a cross-tenant agent request renders the not-found surface, not the agent's data", async ({ page }) => {
  await signIn(page);

  const response = await page.goto(`/agents/${OTHER_AGENT_ID}/playground/overview`);
  expect(response?.ok()).toBeTruthy();

  // ErrorState (src/components/states/ErrorState.tsx) is what a real ApiError renders as —
  // assert its actual rendered content, not a network-layer status code.
  const panel = page.locator(".state-panel--error[role='alert']");
  await expect(panel).toBeVisible();
  await expect(panel.locator(".state-panel__title")).toHaveText("Something went wrong");
  await expect(panel.locator(".state-panel__description")).toContainText(
    `Agent ${OTHER_AGENT_ID} was not found.`,
  );

  // The agent's own data must never render alongside/instead of the error.
  await expect(page.getByText("Other Agent")).toHaveCount(0);
  await expect(page.getByText("No published configuration")).toHaveCount(0);
});
