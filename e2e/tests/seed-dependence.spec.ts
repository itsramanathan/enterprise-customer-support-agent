import { request } from "@playwright/test";
import { test, expect } from "../fixtures";
import { signIn } from "./helpers";
import { sweepRunNamespace } from "../global-teardown";

// Fix 11 (docs/harness-fixes/11-browser-state-ownership.md) — per-run
// namespace, declared seed dependence, interrupted-run sweep. Serial: the
// sweep test creates an unregistered agent and must not race another
// worker's own namespace sweep.
test.describe.configure({ mode: "serial" });

const API_BASE_URL = process.env.E2E_API_BASE_URL ?? "http://localhost:8000";
const WORKSPACE_ID = "00000000-0000-0000-0000-000000000001";

test("an agent the fixture creates is named within this run's namespace", async ({ page, agents }) => {
  await signIn(page);
  const { id } = await agents.create("QA namespace");

  const api = await request.newContext({ baseURL: API_BASE_URL, storageState: await page.context().storageState() });
  try {
    const response = await api.get(`/api/v1/workspaces/${WORKSPACE_ID}/agents/${id}`);
    expect(response.ok()).toBeTruthy();
    const body = (await response.json()) as { agent: { name: string } };
    expect(body.agent.name.startsWith(`e2e-${agents.runId}-`)).toBeTruthy();
  } finally {
    await api.dispose();
  }
});

test.describe("a spec that declares a mismatched requiresSeed", () => {
  test.use({
    requiresSeed: [
      {
        id: "00000000-0000-0000-0000-000000000002",
        name: "Demo Agent",
        // Deliberately wrong — the seeded Demo Agent is never archived by
        // any fixture in this suite.
        status: "archived",
      },
    ],
  });

  test("fails before the test body runs, naming the seed and the mismatch", async ({ page }) => {
    // If we get here, the requiresSeed check did not fire.
    await signIn(page);
    expect(true, "requiresSeed check did not fail on a deliberately wrong declared status").toBe(false);
  });
});

test("an interrupted run's leaked agent is recovered by the sweep", async ({ page }) => {
  await signIn(page);

  // A dedicated, fixed run id for this one test — isolates it from whatever
  // real E2E_RUN_ID this suite invocation is using, so the sweep below
  // cannot accidentally recover another test's still-owned agent.
  const sweepTestRunId = `sweep-test-${Date.now()}`;
  const orphanName = `e2e-${sweepTestRunId}-orphan`;

  // Simulate an interrupted run: create an agent through the real API
  // directly, in this run's namespace, WITHOUT registering it with the
  // `agents` fixture — nothing disposes of it at the end of this test,
  // exactly what a killed Playwright process leaves behind.
  const api = await request.newContext({ baseURL: API_BASE_URL, storageState: await page.context().storageState() });
  let orphanId: string;
  try {
    const response = await api.post(`/api/v1/workspaces/${WORKSPACE_ID}/agents`, {
      data: { name: orphanName },
    });
    expect(response.ok()).toBeTruthy();
    const body = (await response.json()) as { agent: { id: string; name: string } };
    orphanId = body.agent.id;
  } finally {
    await api.dispose();
  }

  const result = await sweepRunNamespace(sweepTestRunId);
  expect(result.leaked).toBe(1);

  const verify = await request.newContext({ baseURL: API_BASE_URL, storageState: await page.context().storageState() });
  try {
    const check = await verify.get(`/api/v1/workspaces/${WORKSPACE_ID}/agents/${orphanId}`);
    expect(check.status()).toBe(404);
  } finally {
    await verify.dispose();
  }
});
