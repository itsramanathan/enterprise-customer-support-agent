import { request } from "@playwright/test";
import { test, expect } from "../fixtures";
import { signIn } from "./helpers";

// The seeded demo workspace the demo user owns (src/enterprise_support_agent/api/seed.py).
// Declared here rather than exported from helpers.ts so this RED commit adds a test and
// touches nothing else.
const WORKSPACE_ID = "00000000-0000-0000-0000-000000000001";

const API_BASE_URL = process.env.E2E_API_BASE_URL ?? "http://localhost:8000";

// RED first: specs create agents and nothing ever deletes them, so the dev
// database grows monotonically with every run (122 leaked agents at HEAD
// 8e864c5; 2002 during the Phase 2 handoff, at which point six of ten specs
// failed — docs/phase2-plan.md, addendum A).
//
// Disposal is observable only from OUTSIDE the test that owns the agent,
// since teardown runs when that test ends and a test cannot watch its own
// cleanup. Hence two ordered tests sharing one id. `serial` is deliberate
// and local: the second assertion is meaningless unless the first actually
// ran to completion. Everywhere else `fullyParallel` still holds, which is
// exactly why teardown must delete the ids it OWNS and never a before/after
// diff of the table — a diff would sweep up another worker's in-flight
// agent.
//
// This spec deliberately imports nothing that does not exist yet. An import
// of a not-yet-written module fails at module-resolution time, which makes
// `npx playwright test --list` report 0 tests in 0 files for the WHOLE
// suite — that is not a red test, that is a broken suite, and it takes
// INV-QA-0002's proof-liveness check down with it.
test.describe.serial("an agent created by a spec does not outlive the test that created it", () => {
  let createdAgentId = "";

  test("creates an agent, which exists while its owning test runs", async ({ page, agents }) => {
    await signIn(page);
    const { id } = await agents.create("QA disposal");
    createdAgentId = id;

    // Assert it is really there first, so the next test cannot pass for the
    // wrong reason: an agent that was never created is also an agent that is
    // gone.
    const api = await request.newContext({
      baseURL: API_BASE_URL,
      storageState: await page.context().storageState(),
    });
    const response = await api.get(`/api/v1/workspaces/${WORKSPACE_ID}/agents/${id}`);
    expect(response.status()).toBe(200);
    await api.dispose();
  });

  test("and is gone from the API once that test has ended", async ({ page }) => {
    expect(createdAgentId, "the previous test did not record an agent id").not.toBe("");

    await signIn(page);
    const api = await request.newContext({
      baseURL: API_BASE_URL,
      storageState: await page.context().storageState(),
    });
    const response = await api.get(`/api/v1/workspaces/${WORKSPACE_ID}/agents/${createdAgentId}`);

    // 404 is the not-found surface a member gets for an agent that is not
    // there (docs/specs/phase1-contracts.md §3/§6) — the same shape a
    // never-created agent produces, which is what "disposed of" looks like
    // from outside.
    expect(
      response.status(),
      `agent ${createdAgentId} still exists after the test that created it ended — nothing ` +
        "disposed of it, so it will accumulate in the database on every future run",
    ).toBe(404);
    await api.dispose();
  });
});
