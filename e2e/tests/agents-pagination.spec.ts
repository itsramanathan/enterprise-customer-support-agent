import { expect, request } from "@playwright/test";
import { test } from "../fixtures";
import { signIn } from "./helpers";

// The spec that was listed in TASK-0005's predicted_files and never written —
// and its absence is exactly why the defect below shipped. Every other proof
// for the pagination work ran against a freshly pruned, small table, so
// nothing ever exercised the one scenario pagination exists for: a workspace
// with more agents than fit on a page.
//
// The defect: the list is ordered oldest-first, so once a workspace holds more
// than PAGE_SIZE agents, a newly created one sorts onto the last page and is
// invisible on the page the UI lands on by default. Before pagination every
// row rendered, so the newest agent was always on screen — this is a
// regression the pagination introduced, and it directly contradicts
// TASK-0005's user_outcome ("the newest agent is reachable no matter how many
// exist").
//
// It is also self-amplifying: specs that create an agent and then look for its
// card time out, and a spec that throws mid-creation never reaches the line
// that records the agent for disposal — so the failure LEAKS the row. Observed
// live: 8 of 12 specs failing and the table growing 50 -> 58 in one run.
//
// This spec SEEDS ITSELF past the page boundary rather than depending on
// whatever rows happen to be in the database. A test that only fails against
// an already-polluted table is a detector, not a reproducer.

const WORKSPACE_ID = "00000000-0000-0000-0000-000000000001";
const API_BASE_URL = process.env.E2E_API_BASE_URL ?? "http://localhost:8000";
const PAGE_SIZE = 25; // frontend/src/app/(dashboard)/agents/page.tsx

test("a newly created agent is visible on the default page even when the workspace holds more agents than fit on one page", async ({
  page,
  agents,
}) => {
  test.slow(); // seeds past the page boundary through the real UI

  await signIn(page);

  const api = await request.newContext({
    baseURL: API_BASE_URL,
    storageState: await page.context().storageState(),
  });
  const total = async (): Promise<number> => {
    const response = await api.get(
      `/api/v1/workspaces/${WORKSPACE_ID}/agents?limit=1`,
    );
    expect(response.status()).toBe(200);
    return (await response.json()).total as number;
  };

  // Seed up to one full page. Every seeded agent goes through the fixture, so
  // all of them are disposed of when this test ends — the spec cleans up the
  // conditions it manufactured.
  let count = await total();
  while (count <= PAGE_SIZE) {
    await agents.create("QA pagination seed");
    count += 1;
  }
  expect(count, "precondition: the workspace must exceed one page").toBeGreaterThan(PAGE_SIZE);

  // The needle: created last, so it is the newest agent in the workspace.
  const { href } = await agents.create("QA pagination needle");

  // Land on the list the way a person does — no page parameter.
  await page.goto("/agents");

  const card = page.locator(`a.agent-card[href="${href}"]`);
  await expect(
    card,
    `a builder who just created an agent in a workspace of ${count + 1} cannot see it on the ` +
      "page the dashboard lands on — it sorted onto the last page",
  ).toBeVisible();

  await api.dispose();
});

test("paging through the list reaches every agent exactly once", async ({ page, agents }) => {
  test.slow();

  await signIn(page);
  const api = await request.newContext({
    baseURL: API_BASE_URL,
    storageState: await page.context().storageState(),
  });

  const read = async (offset: number) => {
    const response = await api.get(
      `/api/v1/workspaces/${WORKSPACE_ID}/agents?limit=${PAGE_SIZE}&offset=${offset}`,
    );
    expect(response.status()).toBe(200);
    return response.json();
  };

  let { total } = await read(0);
  while (total <= PAGE_SIZE) {
    await agents.create("QA pagination seed");
    total += 1;
  }

  const seen: string[] = [];
  for (let offset = 0; offset < total; offset += PAGE_SIZE) {
    const body = await read(offset);
    seen.push(...body.agents.map((agent: { id: string }) => agent.id));
  }

  // No duplicates and nothing dropped: the two failure modes an unstable sort
  // produces when a window is taken twice.
  expect(new Set(seen).size, "an agent appeared on more than one page").toBe(seen.length);
  expect(seen.length, "paging did not reach every agent").toBe(total);

  await api.dispose();
});
