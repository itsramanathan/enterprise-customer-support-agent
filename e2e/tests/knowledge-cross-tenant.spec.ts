import { request as pwRequest } from "@playwright/test";
import { test, expect } from "../fixtures";
import { OTHER_AGENT_ID, signIn } from "./helpers";

// TASK-0004 group (f), F2 — cross-tenant isolation on the knowledge routes
// (docs/specs/phase2-contracts.md §10 "cross-tenant not-found"), same direction and house
// style as e2e/tests/cross-tenant.spec.ts: the signed-in demo user is a member of the DEMO
// workspace only (seed.py) and OTHER_AGENT_ID belongs to a second, seeded workspace the demo
// user is deliberately NOT a member of. Every verb here must 404 identically to a genuinely
// nonexistent agent — never 403, which would leak that the agent exists (spec §3/§5).
//
// SCOPE NOTE (reported to the task owner): the brief additionally asked for "preview from
// workspace B for an identical corpus returns nothing from A" — proving isolation from the
// OTHER side, with a real member of the OTHER workspace training an identically-seeded
// corpus there. No such member exists in seed.py (OTHER_WORKSPACE_ID deliberately has zero
// members — that absence IS the fixture this spec's own direction depends on), and adding one
// is outside this file's scope fence (a seed change beyond the single viewer-member addition
// already made for F1). This file proves the DEMO-user-probing-OTHER_AGENT direction only —
// the same direction the existing e2e/tests/cross-tenant.spec.ts uses for the agent detail
// routes — and the query-side isolation already has a dedicated, real cross-workspace API/DB
// proof at tests/api/test_retrieval_preview.py::test_another_workspaces_chunks_are_never_returned_for_an_identical_query.
test.use({ requiresSeed: [{ id: OTHER_AGENT_ID, name: "Other Agent" }] });

const API_BASE_URL = process.env.E2E_API_BASE_URL ?? "http://localhost:8000";
const WORKSPACE_ID = "00000000-0000-0000-0000-000000000001"; // demo user's OWN workspace
const OTHER_WORKSPACE_ID = "00000000-0000-0000-0000-000000000003";

test("API: every knowledge verb on another workspace's agent 404s identically to a nonexistent agent", async ({
  page,
}) => {
  await signIn(page);

  const api = await pwRequest.newContext({
    baseURL: API_BASE_URL,
    storageState: await page.context().storageState(),
  });
  try {
    const base = `/api/v1/workspaces/${OTHER_WORKSPACE_ID}/agents/${OTHER_AGENT_ID}/knowledge`;

    const list = await api.get(`${base}/sources`);
    expect(list.status()).toBe(404);
    expect((await list.json()).code).toBe("not_found");

    const nonexistentSourceId = "00000000-0000-0000-0000-0000000000ff";
    const get = await api.get(`${base}/sources/${nonexistentSourceId}`);
    expect(get.status()).toBe(404);

    const train = await api.post(`${base}/sources/${nonexistentSourceId}/train`);
    expect(train.status()).toBe(404);

    const preview = await api.post(`${base}/retrieval-preview`, { data: { query: "anything" } });
    expect(preview.status()).toBe(404);
    expect((await preview.json()).code).toBe("not_found");

    // Sanity: the SAME calls against the demo user's own workspace/agent do not 404, so the
    // above is proven to be about tenancy, not a broken route.
    const ownBase = `/api/v1/workspaces/${WORKSPACE_ID}/agents/00000000-0000-0000-0000-000000000002/knowledge`;
    const ownList = await api.get(`${ownBase}/sources`);
    expect(ownList.status()).toBe(200);
  } finally {
    await api.dispose();
  }
});

test("browser: navigating to another workspace's data-sources page renders the not-found surface, never its data", async ({
  page,
}) => {
  await signIn(page);

  const response = await page.goto(`/agents/${OTHER_AGENT_ID}/build/data-sources`);
  expect(response?.ok()).toBeTruthy();

  const panel = page.locator(".state-panel--error[role='alert']");
  await expect(panel).toBeVisible();
  await expect(panel.locator(".state-panel__title")).toHaveText("Something went wrong");
  await expect(panel.locator(".state-panel__description")).toContainText(
    `Agent ${OTHER_AGENT_ID} was not found.`,
  );

  await expect(page.getByTestId("sources-list")).toHaveCount(0);
  await expect(page.getByTestId("sources-empty-state")).toHaveCount(0);
  await expect(page.getByText("Other Agent")).toHaveCount(0);
});
