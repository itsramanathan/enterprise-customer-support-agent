import { request } from "@playwright/test";
import { test, expect, checkRequiredSeeds } from "../fixtures";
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

// The `_seedCheck` auto fixture in fixtures.ts is a thin wrapper around
// `checkRequiredSeeds` — asserting the wrapped function's throw-and-message
// behavior directly is simpler and more deterministic than trying to
// observe "a fixture threw before the test body ran, on purpose" through
// Playwright's own pass/fail reporting (a throwing auto fixture just fails
// the test outright, which is not itself proof the RIGHT thing was
// checked). This is the "declares a seed with a deliberately wrong status"
// case the design calls for, exercised as a direct unit test of the
// function every `test.use({ requiresSeed })` declaration goes through.
//
// Deliberately does NOT assert against SEEDS.demoAgent's status: that row
// is mutable shared state (any other run, or a human clicking Publish,
// changes it with no code change — the exact non-reproducibility defect
// helpers.ts's own comment documents from INV-QA-0001's history). Instead
// creates a fresh, self-owned agent — "draft" by backend construction,
// per createAgentThroughUI's own doc comment — so the mismatch this test
// pins is guaranteed reproducible.
test("a declared requiresSeed mismatch throws, naming the seed and the mismatch, before any test body could run", async ({
  page,
  agents,
}) => {
  await signIn(page);
  const { id } = await agents.create("QA seed mismatch");

  await expect(
    checkRequiredSeeds([
      {
        id,
        // Deliberately wrong — a freshly created agent always starts
        // "draft", never "archived".
        status: "archived",
      },
    ]),
  ).rejects.toThrow(/status: expected "archived", found "draft"/);
});

test("a declared requiresSeed for a nonexistent id throws, naming the seed", async () => {
  await expect(
    checkRequiredSeeds([{ id: "00000000-0000-0000-0000-00000000dead" }]),
  ).rejects.toThrow(/00000000-0000-0000-0000-00000000dead.*does not exist/s);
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
