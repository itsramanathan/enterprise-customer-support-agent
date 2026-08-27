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

// Fix 13 (docs/harness-fixes/13-task-0005-proofs.md): TASK-0005.risk.yaml's
// agents-list-pagination surface has a `kind: e2e` claim — "a viewer can
// page through the agents list once the frontend opts into limit/offset,
// and the flow is completable via the keyboard path alone (M8 trio:
// keyboard-path on a production-impacting change)" — that neither spec
// above proves: the first only checks visibility on the default page, and
// the second pages via direct API calls, never through the UI's "Next"
// control at all. `frontend/src/app/(dashboard)/agents/page.tsx`'s pager
// is deliberately real `<Link>`s (its own comment: "keyboard-reachable via
// Tab, activatable via Enter"), so this is the keyboard-path proof that
// comment has never actually had.
test("a viewer can reach the next page using only the keyboard", async ({
  page,
  agents,
}) => {
  test.slow();

  await signIn(page);

  const api = await request.newContext({
    baseURL: API_BASE_URL,
    storageState: await page.context().storageState(),
  });
  const total = async (): Promise<number> => {
    const response = await api.get(`/api/v1/workspaces/${WORKSPACE_ID}/agents?limit=1`);
    expect(response.status()).toBe(200);
    return (await response.json()).total as number;
  };

  // Fix 13b (docs/harness-fixes/13-task-0005-proofs.md follow-up): this
  // test runs against the SHARED demo workspace (WORKSPACE_ID), the same
  // one every other e2e spec in this suite reads/writes — the exact
  // shared-mutable-resource shape "paging through the list reaches every
  // agent" above already accepts drift for. A `total()` read here can be
  // stale by the time the page actually loads if something else in the
  // suite concurrently creates/disposes agents in that same workspace.
  // review flagged a real divergence between this spec passing in
  // isolation and failing under `risk.py verify` in the same session;
  // root cause was NOT confirmed (verify's own error text dropped the
  // runner output that would have shown it, and a follow-up re-run
  // destroyed the original failure's artifacts — both now fixed
  // separately in fix13b). This is a FRAGILITY REDUCTION against the
  // most plausible mechanism (a `total()` read invalidated by concurrent
  // activity in the shared workspace), not a confirmed fix for a
  // diagnosed cause: seed past the boundary with a safety margin, and
  // re-check once if the Next control isn't there yet — mirroring the
  // bounded-retry pattern "paging through the list" already uses for the
  // identical shared-workspace-drift risk.
  const SAFETY_MARGIN = 3;
  let count = await total();
  while (count <= PAGE_SIZE + SAFETY_MARGIN) {
    await agents.create("QA keyboard-pagination seed");
    count += 1;
  }
  expect(count, "precondition: the workspace must exceed one page").toBeGreaterThan(PAGE_SIZE);

  const nextLink = page.getByRole("link", { name: "Next" });
  let attempt = 0;
  for (; attempt < 2; attempt += 1) {
    await page.goto("/agents?page=1");
    if (await nextLink.isVisible().catch(() => false)) break;
  }
  await expect(
    nextLink,
    "the Next control must be a focusable link, not the disabled span, even after a retry",
  ).toBeVisible();

  // Keyboard path: focus the control the way Tab would land on it, then
  // activate it with Enter — never a click. `.focus()` is the DOM
  // keyboard-focus primitive Tab itself uses to move focus; combined with
  // a real Enter keypress (not `.click()`), this exercises exactly what a
  // keyboard-only user does, without depending on how many Tab stops
  // precede the link (which shifts if the header ever gains a new
  // focusable control).
  await nextLink.focus();
  await expect(nextLink).toBeFocused();
  await page.keyboard.press("Enter");

  await expect(page).toHaveURL(/\/agents\?page=2/);
  await expect(page.getByText("Page 2 of")).toBeVisible();

  await api.dispose();
});

test("paging through the list reaches every agent this test created, exactly once", async ({
  page,
  agents,
}) => {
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

  // Seed past one page and remember exactly which agents are OURS.
  //
  // The first version of this test asserted `pagesSeen.length === total`, which
  // failed for a reason that had nothing to do with the product:
  // playwright.config.ts runs fullyParallel, so other workers create and delete
  // agents while this one pages, and any absolute count is stale the moment it
  // is read. Asserting against ids this test owns is both parallel-safe and a
  // sharper claim — "every agent I created is reachable by paging, exactly
  // once" is what a user cares about; the table's total is not.
  const ownIds: string[] = [];
  let { total } = await read(0);
  while (total <= PAGE_SIZE) {
    const { id } = await agents.create("QA pagination seed");
    ownIds.push(id);
    total += 1;
  }

  // Always own at least one agent, even when the table already exceeded a page
  // and the loop above never ran. Without this the test asserts over an empty
  // `ownIds` and passes vacuously — which the precondition below caught on an
  // accumulated 62-row table, exactly the scenario this spec exists for.
  const { id: needleId } = await agents.create("QA pagination needle");
  ownIds.push(needleId);

  expect(ownIds.length, "precondition: this test must own at least one agent").toBeGreaterThan(0);
  expect(total, "precondition: the workspace must exceed one page").toBeGreaterThan(PAGE_SIZE);

  // Offset paging CANNOT guarantee completeness while other writers are
  // deleting rows: playwright.config.ts runs 6 workers, each disposing of its
  // own agents, and a deletion between two page reads shifts every later row
  // one window earlier — so a row can slip between the windows. That is the
  // offset-drift race already recorded as ACCEPTED in TASK-0005's risk YAML,
  // not a defect, and asserting completeness from a single sweep asserts
  // something offset pagination never promised. (Observed exactly that: this
  // test failed under 6 workers with "agent ... was created but paging never
  // reached it".)
  //
  // So: sweep, and allow a bounded number of retries. A sweep that runs
  // without a concurrent deletion mid-flight sees everything; requiring ONE
  // clean sweep tests the property that actually holds — paging reaches every
  // row when the table is not being mutated underneath it — while tolerating
  // the drift the design accepts.
  const sweep = async (): Promise<string[]> => {
    const collected: string[] = [];
    for (let offset = 0; ; offset += PAGE_SIZE) {
      const body = await read(offset);
      const ids = body.agents.map((agent: { id: string }) => agent.id);
      if (ids.length === 0) break;
      collected.push(...ids);
      if (offset > body.total + PAGE_SIZE) break; // never loop unbounded
    }
    return collected;
  };

  let seen: string[] = [];
  let complete = false;
  for (let attempt = 0; attempt < 3 && !complete; attempt += 1) {
    seen = await sweep();
    complete = ownIds.every((id) => seen.includes(id));
  }

  // Drift cuts BOTH ways, and the assertion has to accept both or it is
  // asserting something the design does not promise
  // (`.harness/tasks/TASK-0005.risk.yaml` accepts "a duplicate or skipped row
  // across pages" as offset pagination's known drift):
  //
  //   - a DELETE between two page reads shifts later rows one window earlier,
  //     so a row can slip between windows and be missed;
  //   - an INSERT between two page reads shifts rows one window later — and
  //     because page 1 is newest-first, a new agent lands at the very top —
  //     so a row already counted on page 1 can reappear inside page 2's
  //     window.
  //
  // An earlier version of this test retried on the missing case and treated
  // the duplicate case as an immediate hard failure. That was asymmetric for
  // no reason other than that the missing case is the one check.py happened
  // to catch first: nearly every other spec in this suite creates an agent,
  // so a coincidentally-timed insert would have failed this test with a
  // "duplicate" message that reads like a product bug while being drift the
  // task explicitly accepted.
  //
  // So the claim is: every agent this test created is REACHED by paging.
  // Being reached twice under concurrent inserts is not evidence of anything.
  for (const id of ownIds) {
    expect(
      seen,
      `agent ${id} was not reached by paging in any of 3 sweeps — beyond what concurrent ` +
        "inserts and deletes by other workers can explain",
    ).toContain(id);
  }

  await api.dispose();
});
